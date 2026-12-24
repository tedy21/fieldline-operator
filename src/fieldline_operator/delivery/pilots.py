"""Follows placed pilots by asking the delivery channel. A pilot is "in progress" only once the
channel says so: that an order was accepted proves nothing about the work."""

import sqlite3
from datetime import datetime, timedelta

from fieldline_operator.common import Clock, iso
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import operations
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.operations import Pilot
from fieldline_operator.ports.orders import OrderChannel

QUIET_AFTER = timedelta(days=3)
STATES = frozenset({"queued", "discovering", "building", "testing", "deploying", "live", "failed"})


class PilotTracker:
    def __init__(
        self, db: Database, orders: OrderChannel | None, tracer: Tracer, clock: Clock
    ) -> None:
        self._db = db
        self._orders = orders
        self._tracer = tracer
        self._clock = clock

    def track(self) -> dict[str, str]:
        """Ask about every open pilot once. Returns the ones that changed."""
        if self._orders is None:
            return {}
        with self._db.read() as conn:
            pilots = operations.list_pilots(conn, only_open=True)
        changed = {}
        for pilot in pilots:
            try:
                answer = self._orders.progress(pilot.reference)
            except Exception as exc:  # the channel is unreachable: what we know stays as it is
                self._quiet(pilot, f"cannot be asked: {type(exc).__name__}")
                continue
            state = answer.state if answer else "missing"
            note = answer.note if answer else "the channel does not know this order"
            if state != "missing" and state not in STATES:
                self._quiet(pilot, "answered with an unknown state")
            elif state == pilot.state:
                self._quiet(pilot, f"still {state}")
            else:
                self._move(pilot, state, note)
                changed[pilot.outbox_id] = state
        return changed

    def _move(self, pilot: Pilot, state: str, note: str) -> None:
        now = iso(self._clock.now())
        with self._db.transaction() as conn:
            if not operations.move_pilot(conn, pilot, state, note, now):
                return
            self._trace(conn, pilot, state, f"was {pilot.state}. {note}".strip())
            repo.insert_notification(
                conn,
                kind=f"pilot.{state}",
                subject_id=pilot.outbox_id,
                message=f"pilot {pilot.reference} is {state}. {note}".strip(),
                at=now,
            )

    def _quiet(self, pilot: Pilot, reason: str) -> None:
        """No progress for days is news, once per state."""
        now = self._clock.now()
        if now - datetime.fromisoformat(pilot.changed_at) < QUIET_AFTER:
            return
        with self._db.transaction() as conn:
            if operations.notify_once(
                conn,
                kind="pilot.quiet",
                subject_id=f"{pilot.outbox_id}:{pilot.state}",
                message=f"pilot {pilot.reference} made no progress for days: {reason}",
                at=iso(now),
            ):
                self._trace(conn, pilot, "quiet", reason)

    def _trace(self, conn: sqlite3.Connection, pilot: Pilot, result: str, reason: str) -> None:
        item = repo.get_outbox(conn, pilot.outbox_id)
        if item is None:
            return
        self._tracer.record(
            conn,
            TraceContext(item.trace_id, item.session_id, item.event_id),
            "delivery",
            "pilot.tracked",
            result,
            reason,
            outbox_id=pilot.outbox_id,
            reference=pilot.reference,
        )
