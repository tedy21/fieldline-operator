"""The inbox: events are stored first, then processed once.

A handler only writes to the database, in the same transaction that marks the event as
processed. A crash therefore undoes the whole step, and running it again is safe.
"""

import json
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fieldline_operator.common import Clock, canonical_json, iso, new_id, sha256_json
from fieldline_operator.observability.tracing import SYSTEM_SESSION, TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.records import InboxEvent

MAX_ATTEMPTS = 3
MAX_PAYLOAD_CHARS = 200_000
_ID = re.compile(r"[\x21-\x7e]{1,200}")  # the contract gives ids no format: any visible ASCII

Payload = dict[str, Any]
Handler = Callable[[sqlite3.Connection, TraceContext, Payload], str]


class EventRejected(ValueError):
    """The event is malformed. `code` is safe to return to the sender."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EventUnreadableError(ValueError):
    """The event is genuine, but we cannot use its content yet. It is kept, and can be retried."""


@dataclass(frozen=True)
class IncomingEvent:
    session_id: str
    event_id: str
    type: str
    payload: Payload
    occurred_at: str | None = None


@dataclass(frozen=True)
class Receipt:
    event_id: str
    status: str
    duplicate: bool
    trace_id: str


class Inbox:
    def __init__(
        self, db: Database, handlers: Mapping[str, Handler], tracer: Tracer, clock: Clock
    ) -> None:
        self._db = db
        self._handlers = handlers
        self._tracer = tracer
        self._clock = clock
        # Copies of one event can arrive at the same moment on different threads.
        self._one_at_a_time = threading.Lock()

    def deliver(self, event: IncomingEvent) -> Receipt:
        """Store the event, then process it unless that already happened."""
        with self._one_at_a_time:
            stored, duplicate = self._store(event)
            status = self._process(stored) if stored.status == "received" else stored.status
        return Receipt(stored.event_id, status, duplicate, stored.trace_id)

    def recover(self) -> dict[str, str]:
        """Process events that were stored but not finished.

        Holding the lock means that no delivery is in progress, so nothing here is only half done.
        """
        with self._one_at_a_time:
            return self._recover()

    def _recover(self) -> dict[str, str]:
        with self._db.read() as conn:
            unfinished = repo.unfinished_events(conn)
        outcome = {}
        for event in unfinished:
            with self._db.transaction() as conn:
                self._tracer.record(
                    conn,
                    self._ctx(event),
                    "inbox",
                    "recovery.event",
                    "resumed",
                    "stored but not finished before the last stop",
                    attempts=event.attempts,
                )
            outcome[event.event_id] = self._process(event)
        return outcome

    def retry(self, session_id: str, event_id: str) -> str:
        """Give a failed event a fresh set of attempts. Failed events never retry themselves."""
        with self._one_at_a_time:
            with self._db.transaction() as conn:
                event = repo.get_event(conn, session_id, event_id)
                if event is None or not repo.reopen_failed_event(conn, session_id, event_id):
                    raise EventRejected("not_a_failed_event")
                self._tracer.record(
                    conn, self._ctx(event), "inbox", "event.retry", "reopened", "asked by the owner"
                )
            return self._process(event)

    def _store(self, event: IncomingEvent) -> tuple[InboxEvent, bool]:
        ctx = TraceContext(new_id("trc"), event.session_id, event.event_id)
        try:
            payload_json = self._validate(event)
        except EventRejected as exc:
            self._reject(event, exc.code)
            raise
        digest = sha256_json([event.type, event.payload])
        conflict = False
        with self._db.transaction() as conn:
            inserted = repo.insert_event(
                conn,
                session_id=event.session_id,
                event_id=event.event_id,
                type_=event.type,
                payload_json=payload_json,
                payload_sha256=digest,
                occurred_at=event.occurred_at,
                at=iso(self._clock.now()),
                trace_id=ctx.trace_id,
            )
            stored = repo.get_event(conn, event.session_id, event.event_id)
            if stored is None:
                raise RuntimeError("the event was not stored")
            if inserted:
                self._tracer.record(
                    conn, ctx, "inbox", "event.received", "stored", "new event", type=event.type
                )
                self._tracer.record(
                    conn, ctx, "inbox", "event.validated", "valid", "the envelope is well formed"
                )
            else:
                conflict = stored.payload_sha256 != digest
                self._tracer.record(
                    conn,
                    self._ctx(stored),
                    "inbox",
                    "event.duplicate",
                    "conflict" if conflict else "ignored",
                    "same id with different content" if conflict else "already stored",
                    stored_status=stored.status,
                )
                if conflict:
                    self._notify(conn, event.event_id, "an event id came back with new content")
        if conflict:
            raise EventRejected("event_id_conflict")
        return stored, not inserted

    def _validate(self, event: IncomingEvent) -> str:
        if not isinstance(event.event_id, str) or not _ID.fullmatch(event.event_id):
            raise EventRejected("invalid_event_id")
        if not isinstance(event.type, str) or not _ID.fullmatch(event.type):
            raise EventRejected("invalid_event_type")
        if not isinstance(event.payload, dict):
            raise EventRejected("invalid_payload")
        try:
            text = canonical_json(event.payload)
            text.encode()
        except (TypeError, ValueError) as exc:
            raise EventRejected("invalid_payload") from exc
        if len(text) > MAX_PAYLOAD_CHARS:
            raise EventRejected("payload_too_large")
        with self._db.read() as conn:
            if not repo.session_exists(conn, event.session_id):
                raise EventRejected("unknown_session")
        return text

    def _reject(self, event: IncomingEvent, code: str) -> None:
        """Leave a trace without copying any of the malformed input into it."""
        with self._db.transaction() as conn:
            self._tracer.record(
                conn,
                TraceContext(new_id("trc"), SYSTEM_SESSION),
                "inbox",
                "event.rejected",
                "rejected",
                code,
                event_id_sha256=sha256_json(repr(event.event_id)),
            )
            self._notify(conn, "unidentified", f"an event was rejected: {code}")

    def _process(self, event: InboxEvent) -> str:
        ctx = self._ctx(event)
        with self._db.transaction() as conn:
            repo.count_event_attempt(conn, event.session_id, event.event_id)
            counted = repo.get_event(conn, event.session_id, event.event_id)
        if counted and counted.status == "received" and counted.attempts > MAX_ATTEMPTS:
            # It took the process down every time. Set it aside, or no restart would succeed.
            return self._give_up(ctx, event, "failed", "too many interrupted attempts")
        handler = self._handlers.get(event.type)
        try:
            with self._db.transaction() as conn:
                current = repo.get_event(conn, event.session_id, event.event_id)
                if current is None or current.status != "received":
                    return current.status if current else "ignored"
                if handler is None:
                    status, reason = "ignored", "no handler for this event type"
                    self._notify(conn, event.event_id, reason)
                else:
                    reason = handler(conn, ctx, json.loads(current.payload_json or "{}"))
                    status = "processed"
                self._finish(conn, ctx, event, status, reason)
                return status
        except EventRejected as exc:
            return self._give_up(ctx, event, "rejected", exc.code)
        except EventUnreadableError as exc:
            return self._give_up(ctx, event, "failed", str(exc))
        except Exception as exc:  # everything the handler did was rolled back
            return self._failed_attempt(ctx, event, type(exc).__name__)

    def _failed_attempt(self, ctx: TraceContext, event: InboxEvent, error: str) -> str:
        with self._db.transaction() as conn:
            current = repo.get_event(conn, event.session_id, event.event_id)
            attempts = current.attempts if current else MAX_ATTEMPTS
            self._tracer.record(
                conn, ctx, "inbox", "event.failed", "rolled_back", error, attempts=attempts
            )
        if attempts >= MAX_ATTEMPTS:
            return self._give_up(ctx, event, "failed", error)
        return "received"

    def _give_up(self, ctx: TraceContext, event: InboxEvent, status: str, error: str) -> str:
        with self._db.transaction() as conn:
            self._finish(conn, ctx, event, status, error, error=error)
            self._notify(conn, event.event_id, f"event {status}: {error}")
        return status

    def _finish(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        event: InboxEvent,
        status: str,
        reason: str,
        error: str | None = None,
    ) -> None:
        repo.finish_event(
            conn,
            event.session_id,
            event.event_id,
            status=status,
            at=iso(self._clock.now()),
            error=error,
        )
        self._tracer.record(conn, ctx, "inbox", f"event.{status}", status, reason)

    def _notify(self, conn: sqlite3.Connection, event_id: str, message: str) -> None:
        repo.insert_notification(
            conn, kind="event", subject_id=event_id, message=message, at=iso(self._clock.now())
        )

    @staticmethod
    def _ctx(event: InboxEvent) -> TraceContext:
        return TraceContext(event.trace_id, event.session_id, event.event_id)
