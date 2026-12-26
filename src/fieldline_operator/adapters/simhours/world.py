"""Calls the tools of the simulated world, with the address and token that `start_session` gave us.

The contract says where the world is and that the token opens it. It does not name one tool. This
module therefore knows how to call a tool safely, and `mapping.py` says which one, from a file.

Reads may be repeated. A write is tried once here: the outbox decides about another attempt, and
only `NotSentError` tells it that the first one certainly did nothing.
"""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.types import CallToolResult, TextContent

from fieldline_operator.adapters.wire import (
    NoAnswerError,
    NotRunError,
    OpenSession,
    call_tool,
    content,
)
from fieldline_operator.common import sha256_text
from fieldline_operator.ports.mail import NotSentError
from fieldline_operator.ports.world import WorldRefusedError

log = logging.getLogger("fieldline")

Json = dict[str, Any]
# A fault of Sim Hours can hold a call for 10 seconds (its guide on tool faults), and `stop` waits
# 12 for a write to end. Between these two there is little room.
CALL_TIMEOUT_S = 11.5
PATIENCE = {"ask_person": 60.0}  # seconds. Real answers of people took 20 to 25
READ_ATTEMPTS = 3
READ_PAUSE_S = 0.2


class WorldNotCalledError(NotSentError):
    """The call certainly had no effect."""


class WorldAnswerError(RuntimeError):
    """The call may have had an effect, but there is no answer that says so."""


class WorldSaidNoError(WorldAnswerError, WorldRefusedError):
    """The tool reported an error and named it. Whoever does not know the names treats it as an
    unknown outcome, like any other error."""


@dataclass(frozen=True)
class WorldAccess:
    mcp_url: str
    operator_token: str = field(repr=False)
    expires_at: datetime


class WorldTokens:
    """One private file per run, outside the database: it is not in backups, exports or traces."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def _path(self, run_id: str) -> Path:
        return self._folder / f"{sha256_text(run_id)[:32]}.json"

    def save(self, run_id: str, access: WorldAccess) -> None:
        self._folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._path(run_id)
        fresh = path.with_suffix(".new")
        fresh.unlink(missing_ok=True)
        text = json.dumps(
            {
                "mcp_url": access.mcp_url,
                "operator_token": access.operator_token,
                "expires_at": access.expires_at.isoformat(),
            }
        )
        with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        fresh.replace(path)

    def load(self, run_id: str | None) -> WorldAccess | None:
        if run_id is None:
            return None
        try:
            stored = json.loads(self._path(run_id).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        return WorldAccess(
            stored["mcp_url"],
            stored["operator_token"],
            datetime.fromisoformat(stored["expires_at"]),
        )

    def keep_only(self, run_id: str | None) -> None:
        """A token outlives neither its run nor a stop."""
        keep = self._path(run_id) if run_id else None
        for path in self._folder.glob("*") if self._folder.exists() else ():
            if path != keep:
                path.unlink(missing_ok=True)


class WorldClient:
    def __init__(
        self,
        access: Callable[[], WorldAccess | None],
        stopped: Callable[[], bool],
        now: Callable[[], datetime],
        *,
        timeout_s: float = CALL_TIMEOUT_S,
        keep_open: bool = False,
    ) -> None:
        """`keep_open` uses one session for all calls of a run, which is much faster."""
        self._access = access
        self._stopped = stopped
        self._now = now
        self._timeout_s = timeout_s
        self._writing = threading.Lock()
        self._keep_open = keep_open
        self._opening = threading.Lock()
        self._open: tuple[WorldAccess, OpenSession] | None = None

    def read(self, tool: str, arguments: Json) -> Json:
        """Repeated a few times, because looking twice changes nothing. Not after a long wait: the
        caller has a deadline of its own, and comes back later."""
        began = time.monotonic()
        for attempt in range(1, READ_ATTEMPTS + 1):
            try:
                return self._call(tool, arguments)
            except (WorldNotCalledError, WorldAnswerError):
                if attempt == READ_ATTEMPTS or time.monotonic() - began >= self._timeout_s:
                    raise
                time.sleep(READ_PAUSE_S * attempt)
        raise AssertionError("unreachable")

    def write(self, tool: str, arguments: Json) -> Json:
        """Once. The stop is checked under the lock that `quiesce` waits for, so no write can
        begin after a stop has been answered. A question to somebody changes nothing, and takes
        longer than a stop may wait."""
        if tool in PATIENCE:
            if self._stopped():
                raise WorldNotCalledError("the operator is stopped")
            return self._call(tool, arguments)
        with self._writing:
            if self._stopped():
                raise WorldNotCalledError("the operator is stopped")
            return self._call(tool, arguments)

    def quiesce(self, timeout_s: float) -> bool:
        """Wait until no write is under way. False if one still is."""
        if not self._writing.acquire(timeout=timeout_s):
            return False
        self._writing.release()
        return True

    def _call(self, tool: str, arguments: Json) -> Json:
        access = self._access()
        if access is None:
            raise WorldNotCalledError("no access to a world")
        # `now` is the earlier of real and simulated time; see `Runs`. The world has the last word.
        if access.expires_at <= self._now():
            raise WorldNotCalledError("the world token has expired")
        try:
            result = self._exchange(access, tool, arguments)
            if result.isError:
                # Its text could hold anything, so only something that looks like a code gets out.
                if code := _error_code(result):
                    raise WorldSaidNoError(tool, code)
                raise NoAnswerError(f"{tool} answered with an error")
            return content(tool, result)
        except NotRunError as exc:
            raise WorldNotCalledError(str(exc)) from None
        except WorldSaidNoError:
            raise
        except NoAnswerError as exc:
            raise WorldAnswerError(str(exc)) from None

    def _exchange(self, access: WorldAccess, tool: str, arguments: Json) -> CallToolResult:
        headers = {"Authorization": f"Bearer {access.operator_token}"}
        timeout_s = max(self._timeout_s, PATIENCE.get(tool, 0.0))
        if not self._keep_open:
            return call_tool(access.mcp_url, tool, arguments, timeout_s=timeout_s, headers=headers)
        with self._opening:
            if self._open is None or self._open[0] != access:
                self._close()
                self._open = access, OpenSession(access.mcp_url, headers)
            session = self._open[1]
        return session.call(tool, arguments, timeout_s=timeout_s)

    def close(self) -> None:
        with self._opening:
            self._close()

    def _close(self) -> None:
        if self._open:
            self._open[1].close()
        self._open = None


_CODE = re.compile(r"[a-z][a-z0-9_.-]{2,59}")


def _error_code(result: CallToolResult) -> str | None:
    """The `code` of a reported error, if it has the form of one."""
    found: Any = result.structuredContent
    if not isinstance(found, dict):
        first = result.content[0] if result.content else None
        try:
            found = json.loads(first.text) if isinstance(first, TextContent) else None
        except ValueError:
            return None
    error = found.get("error", found) if isinstance(found, dict) else None
    code = error.get("code") if isinstance(error, dict) else error
    return code if isinstance(code, str) and _CODE.fullmatch(code) else None
