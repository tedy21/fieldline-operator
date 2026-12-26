"""The only way out. Every action is checked by the policy, written down, and then sent once.

The world keeps the first answer for each idempotency key, and so do we. An action whose answer was
lost is therefore sent again with the same key and the same arguments: it happens once, whatever
got lost on the way. A key that the world refused stays refused.
"""

import logging
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from fieldline_operator.common import Clock, iso
from fieldline_operator.market import book, policy
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import market as store
from fieldline_operator.persistence.db import Database
from fieldline_operator.ports.mail import NotSentError
from fieldline_operator.ports.world import WorldRefusedError, WorldTools

log = logging.getLogger("fieldline")

Json = dict[str, Any]
TRIES = 4
PAUSE_S = 0.3
WITHOUT_KEY = frozenset({"ask_person"})
_PASSING = frozenset(
    {"service_unavailable", "internal_error", "timeout", "unavailable", "rate_limited", "outage",
     "temporarily_unavailable", "too_many_requests", "try_again", "bad_gateway", "overloaded"}
)  # fmt: skip
_BAD = frozenset({"error", "rejected", "blocked", "failed", "refused", "suppressed", "denied"})


class LaterError(RuntimeError):
    """Not now. The same call can succeed at the next event."""


class RefusedError(RuntimeError):
    """The world said no, and nothing was changed. `code` is its word for why."""

    def __init__(self, tool: str, code: str) -> None:
        super().__init__(f"{tool}: {code}")
        self.code = code


class StoppedError(RuntimeError):
    """The owner stopped the run."""


def dig(value: Any, *names: str) -> Any:
    """The first of these fields, in the object or in the objects right inside it."""
    if not isinstance(value, dict):
        return None
    for name in names:
        if value.get(name) is not None and not isinstance(value[name], dict):
            return value[name]
    for inner in value.values():
        if isinstance(inner, dict) and (found := dig(inner, *names)) is not None:
            return found
    return None


def response_of(tool: str, answer: Json) -> Json:
    """The useful part of an answer. LaterError or RefusedError if it says that it failed."""
    data = answer.get("data")
    problem = answer.get("error") if answer.get("ok") is False else None
    if isinstance(data, dict) and problem is None:
        inner = data.get("response") if "response" in data else data
        status = str(data.get("status") or "")
        if isinstance(inner, dict) and inner.get("error"):
            problem = inner
        elif status in _BAD or status == "service_error":
            problem = inner or status
        elif isinstance(inner, dict):
            if str(inner.get("status") or "") in {"blocked", "suppressed"}:
                problem = inner
            else:
                return inner
        else:
            return {"value": inner}
    if problem is None:
        return answer
    code, http = _code(problem), dig(problem, "status")
    if code in _PASSING or (isinstance(http, int) and (http >= 500 or http == 429)):
        raise LaterError(f"{tool}: {code}")
    raise RefusedError(tool, code)


def _code(problem: Any) -> str:
    found = problem
    if isinstance(problem, dict):
        found = dig(problem, "code") or dig(problem, "error", "reason", "message") or "refused"
    return str(found)[:120]


class Ledger:
    def __init__(
        self,
        db: Database,
        world: WorldTools,
        tracer: Tracer,
        clock: Clock,
        stopped: Callable[[], bool],
        between: Callable[[str], None] = lambda tool: None,
        *,
        pause_s: float = PAUSE_S,
        posts: bool = False,
    ) -> None:
        """`between` is asked before each request, and raises if somebody else has to go first.
        `posts`: may anything be published at all? Only the settings can say so."""
        self._posts = posts
        self._db = db
        self._world = world
        self._tracer = tracer
        self._clock = clock
        self._stopped = stopped
        self._between = between
        self._pause_s = pause_s

    def book(self, session_id: str) -> book.Book:
        with self._db.read() as conn:
            return book.load(conn, session_id, self._clock.now(), posts=self._posts)

    def learn(self, ctx: TraceContext, kind: str, subject: str, value: Any, source: str) -> bool:
        """False if we knew it."""
        with self._db.transaction() as conn:
            return store.put_fact(conn, ctx.session_id, kind, subject, value, source, self._at())

    def versions(self, ctx: TraceContext, kind: str, subject: str) -> int:
        """How many different values this fact has had so far."""
        with self._db.read() as conn:
            return store.count_versions(conn, ctx.session_id, kind, subject)

    def seen(self, ctx: TraceContext, key: str) -> store.Action | None:
        with self._db.read() as conn:
            return store.get_action(conn, ctx.session_id, key)

    def begun(self, ctx: TraceContext, tool: str, prefix: str) -> store.Action | None:
        """An action that happened, or may have. It has to be settled before another one like it."""
        with self._db.read() as conn:
            actions = store.list_actions(conn, ctx.session_id, tool)
        return next(
            (a for a in reversed(actions)
             if a.action_key.startswith(prefix) and a.state in ("leaving", "done")), None,
        )  # fmt: skip

    def tried(self, ctx: TraceContext, tool: str, prefix: str) -> bool:
        with self._db.read() as conn:
            actions = store.list_actions(conn, ctx.session_id, tool)
        return any(a.action_key.startswith(prefix) for a in actions)

    def look(self, tool: str, arguments: Json) -> Json:
        """Reading changes nothing, so it needs no permission and no record."""
        for attempt in range(1, TRIES + 1):
            self._go_on(tool)
            try:
                return response_of(tool, self._world.read(tool, arguments))
            except WorldRefusedError as exc:
                raise RefusedError(tool, exc.code) from None
            except LaterError:
                if attempt == TRIES:
                    raise
            except RefusedError:
                raise
            except (RuntimeError, NotSentError):  # the client tried a few times already
                raise LaterError(f"{tool}: no answer") from None
            time.sleep(self._pause_s * attempt)
        raise AssertionError("unreachable")

    def do(
        self, ctx: TraceContext, key: str, tool: str, arguments: Json,
        before: Callable[[], object] | None = None,
    ) -> Json:  # fmt: skip
        """Carry an action out, or say what became of it before. `before` reads again what the
        policy decides with, ahead of every single attempt. If it cannot, nothing leaves."""
        tries = 1 if tool in WITHOUT_KEY else TRIES  # a question holds up the whole world
        for attempt in range(1, tries + 1):
            self._go_on(tool)
            old = self.seen(ctx, key)
            if old and old.state == "done":
                return old.answer or {}
            if old and old.state == "refused":
                raise RefusedError(tool, str((old.answer or {}).get("code")))
            if before:
                before()
                self._go_on(tool)  # that took a while, and a stop counts at once
            if old and old.state == "leaving":
                arguments = old.arguments  # it may have arrived: only the very same is safe
            self._leave(ctx, key, tool, arguments)
            sent = arguments if tool in WITHOUT_KEY else {**arguments, "idempotency_key": key}
            try:
                answer = response_of(tool, self._world.write(tool, sent))
            except NotSentError as exc:
                self._end(ctx, key, tool, "not_sent", None, str(exc))
            except LaterError as exc:
                self._end(ctx, key, tool, "leaving", None, str(exc))
            except (RefusedError, WorldRefusedError) as exc:
                self._end(ctx, key, tool, "refused", {"code": exc.code}, exc.code)
                raise RefusedError(tool, exc.code) from None
            except RuntimeError as exc:
                self._end(ctx, key, tool, "leaving", None, str(exc))
            else:
                self._end(ctx, key, tool, "done", answer, "the world confirmed it")
                return answer
            if attempt < tries:
                time.sleep(self._pause_s * attempt)
        self._go_on(tool)
        raise LaterError(f"{tool}: no answer after {tries} attempts")

    # ------------------------------------------------------------ inside

    def _go_on(self, tool: str) -> None:
        if self._stopped():
            raise StoppedError
        self._between(tool)

    def _leave(self, ctx: TraceContext, key: str, tool: str, arguments: Json) -> None:
        with self._db.transaction() as conn:
            now = self._clock.now()
            facts = book.load(conn, ctx.session_id, now, posts=self._posts).facts()
            try:
                verdict = policy.check(tool, arguments, facts)
            except policy.NotAllowedError as exc:
                denied = exc
            else:
                store.action_leaves(
                    conn, ctx.session_id, key, event_id=ctx.event_id or "", tool=tool,
                    arguments=arguments, rule=verdict.rule, at=self._at(),
                )  # fmt: skip
                self._note(conn, ctx, tool, "leaving", verdict.tier, verdict.rule, key)
                return
        with self._db.transaction() as conn:
            self._note(conn, ctx, tool, "denied", denied.reason, denied.rule, key)
        raise denied

    def _end(
        self, ctx: TraceContext, key: str, tool: str, state: str, answer: Json | None, why: str
    ) -> None:
        with self._db.transaction() as conn:
            store.action_ends(conn, ctx.session_id, key, state=state, answer=answer, at=self._at())
            result = "unknown" if state == "leaving" else state
            self._note(conn, ctx, tool, result, why, None, key)

    def _note(
        self, conn: sqlite3.Connection, ctx: TraceContext, tool: str, result: str, why: str,
        rule: str | None, key: str,
    ) -> None:  # fmt: skip
        self._tracer.record(conn, ctx, "market", tool, result, why, rule_id=rule, key=key)

    def _at(self) -> str:
        return iso(self._clock.now())
