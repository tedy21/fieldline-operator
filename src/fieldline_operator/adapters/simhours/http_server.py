"""The five tools over MCP Streamable HTTP. Every request must be a valid Standard Webhook.

TLS ends in front of this process, at a tunnel or proxy, so it listens on this machine by default.
Sessions are not kept and answers are plain JSON: any request can be answered after a restart.
"""

import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import uvicorn
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from standardwebhooks import Webhook, WebhookVerificationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.mcp_server import build_server
from fieldline_operator.adapters.wire import load_webhook
from fieldline_operator.common import sha256_json
from fieldline_operator.persistence import runs
from fieldline_operator.persistence.db import Database

log = logging.getLogger("fieldline")

PATH = "/mcp"
MAX_BODY = 1_000_000
KEEP_IDS_S = 3600  # far longer than the five minutes for which a signature is valid


class WebhookGuard:
    """Signature, age and webhook-id, before anything is parsed.

    The library checks the signature and the five minutes. A webhook-id is claimed for one tool
    call. The same call with the same id goes through, because the tool itself then returns its
    first answer. Another call with that id is refused. So no id can ever act twice, and a retry
    still gets an answer. The opening messages of MCP act on nothing and claim no id.
    """

    def __init__(self, app: ASGIApp, webhook: Webhook, db: Database) -> None:
        self._app = app
        self._webhook = webhook
        self._db = db

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = await _read_body(receive)
        if body is None:
            await self._refuse(scope, receive, send, 413, "the request is too large")
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        try:
            self._webhook.verify(body, headers, json_parse=False)
        except WebhookVerificationError as exc:
            await self._refuse(scope, receive, send, 401, str(exc))
            return
        call = _tool_call(body)
        if call is not None:
            fresh = await anyio.to_thread.run_sync(self._claim, headers["webhook-id"], call)
            if not fresh:
                await self._refuse(scope, receive, send, 409, "webhook-id used for another call")
                return
        await self._app(scope, _replay(body, receive), send)

    def _claim(self, webhook_id: str, call: str) -> bool:
        with self._db.transaction() as conn:
            return runs.claim_webhook(conn, webhook_id, call, int(time.time()), KEEP_IDS_S)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, status: int, reason: str) -> None:
        log.warning("http.refused", extra={"fields": {"status": status, "reason": reason}})
        # The caller is not told why: it may be someone who is trying signatures.
        answer = {401: "unauthorized", 409: "conflict", 413: "too large"}[status]
        await JSONResponse({"error": answer}, status_code=status)(scope, receive, send)


async def _read_body(receive: Receive) -> bytes | None:
    body = b""
    while True:
        message = await receive()
        body += bytes(message.get("body", b""))
        if len(body) > MAX_BODY:
            return None
        if message["type"] == "http.disconnect" or not message.get("more_body", False):
            return body


def _replay(body: bytes, receive: Receive) -> Receive:
    """Hand the bytes that were verified to the application, exactly as they came."""
    given = False

    async def again() -> Message:
        nonlocal given
        if given:
            return await receive()
        given = True
        return {"type": "http.request", "body": body, "more_body": False}

    return again


def _tool_call(body: bytes) -> str | None:
    """A hash of the tool and its arguments. The JSON-RPC id is not part of it: a retry may have
    a new one."""
    try:
        message: Any = json.loads(body)
    except ValueError:
        return None  # the MCP layer refuses it
    if isinstance(message, dict) and message.get("method") != "tools/call":
        return None
    params = message.get("params") if isinstance(message, dict) else message
    if isinstance(params, dict):
        params = [params.get("name"), params.get("arguments")]
    return sha256_json(params)


def build_app(endpoint: OperatorEndpoint, secret: str, db: Database) -> Starlette:
    manager = StreamableHTTPSessionManager(
        build_server(endpoint), json_response=True, stateless=True
    )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with manager.run():
            yield

    guard = WebhookGuard(manager.handle_request, load_webhook(secret), db)
    return Starlette(routes=[Route(PATH, endpoint=guard)], lifespan=lifespan)


def serve_http(endpoint: OperatorEndpoint, secret: str, db: Database, host: str, port: int) -> None:
    uvicorn.run(
        build_app(endpoint, secret, db),
        host=host,
        port=port,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=5,
    )
