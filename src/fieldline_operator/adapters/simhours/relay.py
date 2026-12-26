"""The five tools over the Sim Hours relay: this machine calls out, so it needs no public address.

One worker asks for an item, carries it out, answers, and only then confirms it. An item whose
answer was lost is offered again after 30 seconds, and the operator gives a repeat its first answer.
So nothing has to be remembered here. The approach comes from our Week 2 relay client; this one is
smaller, because `deliver` only stores an event and never waits for the agents.

Nothing on the relay is signed. The key is the proof, so it is neither logged nor recorded.
"""

import json
import logging
import os
import random
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from fieldline_operator.adapters.simhours.endpoint import CallRefusedError, OperatorEndpoint
from fieldline_operator.adapters.wire import content, url_problem

log = logging.getLogger("fieldline")

Json = dict[str, Any]
RELAY_URL = "https://simhours.10academy.org/api/mcp/relay"
WORKERS = 3  # Sim Hours allows four open polls. One is left for a poll that we gave up.
POLL_S = 10
ANSWER_S = 40.0  # a poll that takes longer than this has failed
MAX_OUTPUT = 64 * 1024
LONGEST_PAUSE_S = 30.0


class RelayKeyRefusedError(RuntimeError):
    """The relay does not accept the key. Asking again would not help."""


def check_key(key: str) -> str:
    if not key.startswith("swrelay.") or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("the relay key must start with swrelay. and hold no spaces")
    return key


def answer(endpoint: OperatorEndpoint, item: Json) -> Json:
    """What `endpoint_reply` needs besides the message id: an output or an error."""
    kind = item.get("kind")
    tool: Any = "describe"
    arguments: Any = {}
    if kind == "webhook":
        return _webhook(endpoint, item)
    if kind == "call":
        tool, arguments = item.get("tool"), item.get("args") or {}
    elif kind not in ("health", "probe"):
        return {"error": {"code": "unsupported_kind"}}
    if not isinstance(tool, str) or not isinstance(arguments, dict):
        return {"error": {"code": "unreadable_item"}}
    try:
        output = endpoint.call(tool, arguments)
    except CallRefusedError as exc:
        log.warning("relay.refused", extra={"fields": {"tool": tool[:64], "why": str(exc)}})
        return {"error": {"code": "call_refused"}}
    if len(json.dumps(output).encode()) > MAX_OUTPUT:
        return {"error": {"code": "output_too_large"}}
    return {"output": output}


def _webhook(endpoint: OperatorEndpoint, item: Json) -> Json:
    """`{}` says that we have it. An error makes Sim Hours send it again, at most three times."""
    body = item.get("body")
    if not isinstance(body, dict):
        return {"error": {"code": "unreadable_item"}}
    kind = item.get("type") or body.get("type")
    try:
        endpoint.webhook(item.get("run_id"), item.get("webhook_id"), kind, body.get("data"))
    except CallRefusedError as exc:
        log.warning("relay.refused", extra={"fields": {"tool": "webhook", "why": str(exc)}})
        return {"error": {"code": "call_refused"}}
    return {"output": {}}


_SECRET = re.compile(r"token|secret|authorization|password|api_?key", re.IGNORECASE)


def _mark(value: Any) -> str:
    return "<empty>" if value in (None, "", [], {}) else "<removed>"


def _masked(value: Any) -> Any:
    """Secrets are found by the name of their field. A field that did not come is not invented."""
    if isinstance(value, dict):
        return {
            k: _mark(v) if _SECRET.search(k) and not k.endswith("_at") else _masked(v)
            for k, v in value.items()
        }
    return [_masked(v) for v in value] if isinstance(value, list) else value


class Recorder:
    """What came in, for whoever has to learn the formats. A private file, without secrets."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._path = path

    def __call__(self, item: Json, reply: Json) -> None:
        row = {"at": datetime.now(UTC).isoformat(), "item": _masked(item), "reply": reply}
        arguments = item.get("args")
        if isinstance(arguments, dict) and isinstance(world := arguments.get("world"), dict):
            came = "operator_token" in world
            row["operator_token"] = _mark(world["operator_token"]) if came else "<absent>"
        line = json.dumps(row, ensure_ascii=False) + "\n"
        try:
            with os.fdopen(
                os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a"
            ) as out:
                out.write(line)
        except OSError as exc:  # a note must not cost an answer
            log.warning("relay.not_recorded", extra={"fields": {"error": type(exc).__name__}})


async def _work(session: ClientSession, handle: Callable[[Json], Json]) -> None:
    async def ask(tool: str, arguments: Json) -> Json:
        result = await session.call_tool(tool, arguments)
        if result.isError:
            raise RuntimeError(f"{tool} was refused")
        return content(tool, result)

    while True:
        item = (await ask("endpoint_inbox_next", {"wait_s": POLL_S})).get("item")
        if not isinstance(item, dict) or not isinstance(item.get("message_id"), str):
            continue
        # In a thread of its own, so that a stop is never behind another call.
        reply = await anyio.to_thread.run_sync(handle, item)
        message = {"message_id": item["message_id"]}
        status = (await ask("endpoint_reply", message | reply)).get("status")
        fields = {"kind": item.get("kind"), "tool": item.get("tool"), "status": status}
        log.info("relay.answered", extra={"fields": fields})
        await ask("endpoint_inbox_ack", message)


async def serve_relay(
    endpoint: OperatorEndpoint,
    key: str,
    *,
    url: str = RELAY_URL,
    record: Recorder | None = None,
    pause_s: float = 1.0,
) -> None:
    """Until it is cancelled, or until the key is refused."""
    if problem := url_problem(url, "the relay address"):
        raise ValueError(problem)
    headers = {"Authorization": f"Bearer {check_key(key)}"}

    def handle(item: Json) -> Json:
        reply = answer(endpoint, item)
        if record is not None:
            record(item, reply)
        return reply

    async def worker() -> None:
        pause = pause_s
        while True:
            refused: list[int] = []

            async def note(response: httpx.Response, seen: list[int] = refused) -> None:
                if response.status_code in (401, 403):
                    seen.append(response.status_code)

            began = anyio.current_time()
            try:
                async with (
                    httpx.AsyncClient(
                        headers=headers,
                        timeout=ANSWER_S,
                        follow_redirects=False,  # the key goes to the given address only
                        event_hooks={"response": [note]},
                    ) as http,
                    streamable_http_client(url, http_client=http, terminate_on_close=False) as (
                        read,
                        write,
                        _,
                    ),
                    ClientSession(
                        read, write, read_timeout_seconds=timedelta(seconds=ANSWER_S)
                    ) as session,
                ):
                    await session.initialize()
                    log.info("relay.connected")
                    await _work(session, handle)
            except Exception as exc:
                if refused:
                    raise RelayKeyRefusedError("the relay refused the key") from None
                if anyio.current_time() - began > LONGEST_PAUSE_S:
                    pause = pause_s  # it had worked for a while
                fields = {"error": _first(exc), "pause_s": pause}
                log.warning("relay.connection_lost", extra={"fields": fields})
            await anyio.sleep(pause * random.uniform(1, 1.5))  # noqa: S311 - only spreads the load
            pause = min(pause * 2, LONGEST_PAUSE_S)

    try:
        async with anyio.create_task_group() as group:
            for _ in range(WORKERS):
                group.start_soon(worker)
    except BaseExceptionGroup as group_error:
        refusal, _ = group_error.split(RelayKeyRefusedError)
        if refusal is None:
            raise
        raise RelayKeyRefusedError("the relay refused the key") from None


def _first(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return type(exc).__name__
