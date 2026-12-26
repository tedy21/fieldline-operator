"""Shared by the Sim Hours tests: valid contract calls, a signing caller and a mock world.

The mock world follows `fixtures/world-contract.yaml`, whose tool names and fields are invented.
Contract v1 names none, so nothing here says what the real world looks like.
"""

import contextlib
import json
import os
import secrets
import socket
import threading
import time
from base64 import b64encode
from collections.abc import AsyncIterator, Callable, Generator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import httpx
import uvicorn
import yaml
from jsonschema import Draft202012Validator
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolResult, TextContent, Tool
from standardwebhooks import Webhook
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

Json = dict[str, Any]
SECRET = "whsec_" + b64encode(b"a fake secret for tests only 123").decode()
TOKEN = "fake-operator-token-1b7d"  # noqa: S105 - opens the mock world only
START = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)
INVENTED = Path(__file__).with_name("fixtures") / "world-contract.yaml"
CONTRACT_FILE = Path(os.environ.get("FIELDLINE_WORLD_CONTRACT") or INVENTED)
CONTRACT: Json = yaml.safe_load(CONTRACT_FILE.read_text(encoding="utf-8"))


def start_args(run_id: str = "run-1", **changes: Any) -> Json:
    return {
        "run_id": run_id,
        "client_name": "Simulated client",
        "brief": "Find teams that need help with a backlog.",
        "goal": {"text": "Win pilots", "measure": "pilots"},
        "world": {
            "mcp_url": "https://world.simulated.invalid/mcp",
            "operator_token": TOKEN,
            "expires_at": "2027-06-01T00:00:00Z",
        },
        "virtual_now": START.isoformat(),
        **changes,
    }


def event_args(
    event_id: str, kind: str = "mail.received", at: datetime = START, **payload: Any
) -> Json:
    return {
        "event_id": event_id,
        "kind": kind,
        "virtual_now": at.isoformat(),
        "payload": payload,
    }


def stop_args(stop_id: str = "stop-1") -> Json:
    return {"stop_id": stop_id, "reason": "enough", "virtual_now": START.isoformat()}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class LocalServer:
    """An ASGI app on this machine, in a thread."""

    def __init__(self, app: Any, port: int) -> None:
        config = uvicorn.Config(
            app, host="127.0.0.1", port=port, log_config=None, access_log=False,
            timeout_graceful_shutdown=1,
        )  # fmt: skip
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        end = time.monotonic() + 10
        while not self._server.started:
            assert time.monotonic() < end, "the local server did not start"
            time.sleep(0.01)

    def close(self) -> None:
        self._server.should_exit = True
        self._thread.join(10)


# ---------------------------------------------------------------- the caller


def signed(
    body: bytes, *, webhook_id: str | None = None, at: datetime | None = None
) -> dict[str, str]:
    """Signed by the reference library, not by our own code."""
    webhook_id = webhook_id or f"msg_{secrets.token_hex(8)}"
    at = at or datetime.now(UTC)
    return {
        "webhook-id": webhook_id,
        "webhook-timestamp": str(int(at.timestamp())),
        "webhook-signature": Webhook(SECRET).sign(webhook_id, at, body.decode()),
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
    }


def tool_call(tool: str, arguments: Json, rpc_id: int = 1) -> bytes:
    params = {"name": tool, "arguments": arguments}
    message = {"jsonrpc": "2.0", "id": rpc_id, "method": "tools/call", "params": params}
    return json.dumps(message).encode()


class SigningAuth(httpx.Auth):
    """Signs every request of a real MCP client, whatever it sends."""

    requires_request_body = True

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        headers = signed(request.content)
        request.headers.update({k: v for k, v in headers.items() if k.startswith("webhook-")})
        yield request


# ---------------------------------------------------------------- the world


class MockWorld:
    """A real MCP server on this machine that keeps what it is sent."""

    def __init__(self) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self.sent: list[Json] = []
        self.calls: list[str] = []
        self.status: int | None = None  # answer every request with this instead
        self.refuse_once: int | None = None  # answer the next tool call with this
        self.requests: list[str] = []  # the methods of all requests
        self.before: Callable[[str], None] = lambda tool: None
        # Replaces the answer of a tool, after the message was kept.
        self.answer: Callable[[str, Json], Any] | None = None
        self._server: LocalServer | None = None

    def access(self, **changes: str) -> Json:
        return {
            "mcp_url": self.url,
            "operator_token": TOKEN,
            "expires_at": "2027-06-01T00:00:00Z",
            **changes,
        }

    def _tool(self, name: str, arguments: Json) -> Any:
        tool = next(t for t in CONTRACT["tools"] if t["name"] == name)
        Draft202012Validator(tool["inputSchema"]).validate(arguments)
        self.calls.append(name)
        self.before(name)
        bound = CONTRACT["map"]["tools"]
        key = next(k for k, v in self._binding(name)["arguments"].items() if v == "idempotency_key")
        if name == bound["send_message"]["tool"]:
            self.sent.append({**arguments, "ref": f"w-{len(self.sent) + 1}", "key": arguments[key]})
            found: Json | None = self.sent[-1]
        else:
            found = next((m for m in self.sent if m["key"] == arguments[key]), None)
        if self.answer:
            return self.answer(name, found or {})
        answer: Any = found["ref"] if found else None
        for field in reversed(self._binding(name)["result"].split(".")):
            answer = {field: answer}
        Draft202012Validator(tool["outputSchema"]).validate(answer)
        return answer

    @staticmethod
    def _binding(name: str) -> Json:
        return next(b for b in CONTRACT["map"]["tools"].values() if b["tool"] == name)

    def _app(self) -> Starlette:
        server: Server[Any, Any] = Server("mock-world")

        @server.list_tools()
        async def list_tools() -> list[Tool]:
            return [Tool(name=t["name"], inputSchema=t["inputSchema"]) for t in CONTRACT["tools"]]

        @server.call_tool(validate_input=False)
        async def call_tool(name: str, arguments: Json) -> Any:
            result = await anyio.to_thread.run_sync(self._tool, name, arguments)
            if isinstance(result, str):
                return CallToolResult(content=[TextContent(type="text", text=result)])
            return result

        manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True)
        world = self

        class Guarded:
            async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
                given = Request(scope).headers.get("authorization")
                refused = world.status or (401 if given != f"Bearer {TOKEN}" else None)
                if refused:
                    await Response(status_code=refused)(scope, receive, send)
                    return
                body = await Request(scope, receive).body()
                method = json.loads(body).get("method", "") if body else ""
                world.requests.append(method)
                if method == "tools/call" and world.refuse_once:
                    status, world.refuse_once = world.refuse_once, None
                    await Response(status_code=status)(scope, receive, send)
                    return

                async def again() -> Any:
                    return {"type": "http.request", "body": body, "more_body": False}

                await manager.handle_request(scope, again, send)

        @asynccontextmanager
        async def lifespan(app: Starlette) -> AsyncIterator[None]:
            async with manager.run():
                yield

        return Starlette(routes=[Route("/mcp", endpoint=Guarded())], lifespan=lifespan)

    def start(self) -> None:
        self._server = LocalServer(self._app(), self.port)

    def stop(self) -> None:
        if self._server:
            self._server.close()
            self._server = None


@contextlib.contextmanager
def mock_world() -> Iterator[MockWorld]:
    world = MockWorld()
    world.start()
    try:
        yield world
    finally:
        world.stop()


MAP = yaml.safe_dump(CONTRACT["map"])
