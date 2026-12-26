"""One MCP tool call over HTTP, and Standard Webhooks signatures. Used by every adapter that has a
network client.

The question that matters after a failed call is: can it have had an effect? Only `NotRunError`
says that it certainly did not.
"""

import json
import secrets
import threading
from collections.abc import AsyncGenerator, Generator, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx
from anyio.from_thread import BlockingPortal, start_blocking_portal
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent
from standardwebhooks import Webhook

Json = dict[str, Any]
Transport = httpx.BaseTransport
_LOCAL = {"localhost", "127.0.0.1", "::1"}
OPEN_S = 10.0  # to open a session
KEEP_S = 50.0  # an idle connection is used again for this long
# The service answered without running anything.
_NOT_RUN = {400, 401, 403, 404, 405, 413, 429}


class NotRunError(RuntimeError):
    """The call certainly had no effect."""


class NoAnswerError(RuntimeError):
    """The call may have had an effect, but there is no answer that says so."""


def is_local(url: str) -> bool:
    try:
        return urlsplit(url).hostname in _LOCAL
    except ValueError:
        return False


def url_problem(url: str, name: str) -> str | None:
    """Tokens travel in the request, so it may only go over TLS, or stay on this machine."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return f"{name} is not a URL"
    if not host or parts.scheme not in ("http", "https"):
        return f"{name} is not a URL"
    if parts.scheme == "http" and host not in _LOCAL:
        return f"{name} must use https"
    return None


def load_webhook(secret: str) -> Webhook:
    """The library accepts other secrets too. The contracts promise `whsec_`."""
    if not secret.startswith("whsec_"):
        raise ValueError("the endpoint secret must start with whsec_")
    try:
        return Webhook(secret)
    except Exception:  # never show any part of it
        raise ValueError("the endpoint secret is not valid") from None


class SignedRequests(httpx.Auth):
    """Signs each request as it leaves. Signatures need the real time, never the simulated one."""

    requires_request_body = True

    def __init__(self, secret: str) -> None:
        self._webhook = load_webhook(secret)

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        webhook_id, now = f"msg_{secrets.token_hex(16)}", datetime.now(UTC)
        request.headers["webhook-id"] = webhook_id
        request.headers["webhook-timestamp"] = str(int(now.timestamp()))
        request.headers["webhook-signature"] = self._webhook.sign(
            webhook_id, now, request.content.decode()
        )
        yield request


@dataclass
class _Seen:
    """What became of the one HTTP request that carries the tool call."""

    sent: bool = False
    status: int | None = None


class _Watch(httpx.AsyncBaseTransport):
    """The MCP client hides why a call failed. Whether it can have run is decided from this."""

    def __init__(self, inner: httpx.AsyncBaseTransport, seen: _Seen) -> None:
        self._inner = inner
        self._seen = seen

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        is_call = request.method == "POST" and b'"tools/call"' in await request.aread()
        if is_call:
            self._seen.sent = True
        try:
            response = await self._inner.handle_async_request(request)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            if is_call:
                self._seen.sent = False  # no connection, so nobody received it
            raise
        if is_call or (response.status_code in _NOT_RUN and self._seen.status is None):
            self._seen.status = response.status_code
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def call_tool(
    url: str,
    tool: str,
    arguments: Json,
    *,
    timeout_s: float,
    headers: Mapping[str, str] | None = None,
    auth: httpx.Auth | None = None,
) -> CallToolResult:
    """Opens a session, calls once, and closes. An error that the tool reports is a result."""
    seen = _Seen()

    async def session_call() -> CallToolResult:
        with anyio.fail_after(timeout_s):
            async with (
                httpx.AsyncClient(
                    headers=headers,
                    auth=auth,
                    transport=_Watch(httpx.AsyncHTTPTransport(), seen),
                    timeout=timeout_s,
                    follow_redirects=False,  # credentials go to the given address only
                ) as http,
                streamable_http_client(url, http_client=http, terminate_on_close=False) as (
                    read,
                    write,
                    _,
                ),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                return await session.call_tool(tool, arguments)

    try:
        return anyio.run(session_call)
    except Exception as exc:
        why = f"HTTP {seen.status}" if seen.status else _innermost(exc)
        if not seen.sent or seen.status in _NOT_RUN:
            raise NotRunError(f"{tool} was not run: {why}") from None
        raise NoAnswerError(f"{tool} has no answer: {why}") from None


class OpenSession:
    """One session that stays open for many calls. Opening one takes several round trips, which is
    most of the time of a call to a service far away. Calls go out one after another. After any
    failure the session is closed, and the next call opens a new one."""

    def __init__(self, url: str, headers: Mapping[str, str]) -> None:
        self._url = url
        self._headers = dict(headers)
        self._one = threading.Lock()
        self._seen = _Seen()
        self._ends: list[AbstractContextManager[Any]] = []
        self._ready: tuple[BlockingPortal, ClientSession] | None = None

    def call(self, tool: str, arguments: Json, *, timeout_s: float) -> CallToolResult:
        """An error that the tool reports is a result."""
        with self._one:
            kept = self._ready is not None
            try:
                return self._try(tool, arguments, timeout_s)
            except NotRunError:
                if not kept:
                    raise
            # The kept session was dead and the call never ran, so a new session may try it.
            return self._try(tool, arguments, timeout_s)

    def close(self) -> None:
        """Does not wait for a call that is under way: that one ends without an answer."""
        if ready := self._ready:
            with suppress(RuntimeError):  # it has stopped already
                ready[0].call(ready[0].stop, True)
        with self._one:
            self._close()

    def _try(self, tool: str, arguments: Json, timeout_s: float) -> CallToolResult:
        self._seen.sent, self._seen.status = False, None
        try:
            portal, session = self._ready or self._open(timeout_s)
            return portal.call(self._ask, session, tool, arguments, timeout_s)
        except Exception as exc:
            seen = _Seen(self._seen.sent, self._seen.status)
            self._close()
            why = f"HTTP {seen.status}" if seen.status else _innermost(exc)
            if not seen.sent or seen.status in _NOT_RUN:
                raise NotRunError(f"{tool} was not run: {why}") from None
            raise NoAnswerError(f"{tool} has no answer: {why}") from None

    @staticmethod
    async def _ask(
        session: ClientSession, tool: str, arguments: Json, timeout_s: float
    ) -> CallToolResult:
        with anyio.fail_after(timeout_s):
            return await session.call_tool(tool, arguments)

    def _open(self, timeout_s: float) -> tuple[BlockingPortal, ClientSession]:
        runner = start_blocking_portal()
        portal = runner.__enter__()
        self._ends.append(runner)
        opened = portal.wrap_async_context_manager(self._opened(min(timeout_s, OPEN_S)))
        self._ready = portal, opened.__enter__()
        self._ends.append(opened)
        return self._ready

    @asynccontextmanager
    async def _opened(self, timeout_s: float) -> AsyncGenerator[ClientSession]:
        transport = httpx.AsyncHTTPTransport(limits=httpx.Limits(keepalive_expiry=KEEP_S))
        async with (
            httpx.AsyncClient(
                headers=self._headers,
                transport=_Watch(transport, self._seen),
                timeout=httpx.Timeout(timeout_s, read=None),  # each call has its own limit
                follow_redirects=False,  # credentials go to the given address only
            ) as http,
            streamable_http_client(self._url, http_client=http, terminate_on_close=False) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as session,
        ):
            with anyio.fail_after(timeout_s):
                await session.initialize()
            yield session

    def _close(self) -> None:
        self._ready = None
        while self._ends:
            with suppress(Exception):  # it may be broken already
                self._ends.pop().__exit__(None, None, None)


def request_json(
    url: str,
    body: Any = None,
    *,
    headers: Mapping[str, str],
    timeout_s: float,
    transport: Transport | None = None,
) -> tuple[int, Any]:
    """The status and the JSON that came with it, or None if it was no JSON. A body makes it a
    POST. Without any answer nobody can tell whether a POST had an effect."""
    try:
        with httpx.Client(
            headers=headers,
            timeout=timeout_s,
            follow_redirects=False,  # credentials go to the given address only
            transport=transport,
        ) as http:
            answer = http.get(url) if body is None else http.post(url, json=body)
    except httpx.HTTPError as exc:
        raise NoAnswerError(f"no answer: {type(exc).__name__}") from None
    try:
        return answer.status_code, answer.json()
    except ValueError:
        return answer.status_code, None


def _innermost(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return type(exc).__name__


def content(tool: str, result: CallToolResult) -> Json:
    """The structured answer, or a JSON object in the first text."""
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    first = result.content[0] if result.content else None
    if isinstance(first, TextContent):
        with suppress(ValueError):
            value = json.loads(first.text)
            if isinstance(value, dict):
                return value
    raise NoAnswerError(f"{tool} gave an answer that is not an object")
