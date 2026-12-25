"""Durable follow-ups. The schedule only says when to look again: it never sends anything."""

import sqlite3
from datetime import datetime, timedelta

from fieldline_operator.common import Clock, iso, new_id
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.workflow import Scheduled

MAX_ATTEMPTS = 3
MISSED_AFTER = timedelta(days=14)
CALL = "call"  # a call with the owner on a day; the others are messages that we may write
MESSAGES = ("silence", "requested")


class Scheduler:
    def __init__(self, tracer: Tracer, clock: Clock) -> None:
        self._tracer = tracer
        self._clock = clock

    def add(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect_id: str,
        *,
        kind: str,
        after_days: int,
        dedup_key: str,
        reason: str,
    ) -> bool:
        """The same key is only ever scheduled once. Returns False for a repeat."""
        due = self._clock.now() + timedelta(days=after_days)
        return self.add_at(conn, ctx, prospect_id, kind=kind, due=due, dedup_key=dedup_key,
                           reason=reason)  # fmt: skip

    def add_at(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect_id: str,
        *,
        kind: str,
        due: datetime,
        dedup_key: str,
        reason: str,
    ) -> bool:
        item = Scheduled(
            new_id("sch"), dedup_key, prospect_id, kind, iso(due), "scheduled", 0, reason
        )
        added = workflow.insert_scheduled(conn, item, iso(self._clock.now()))
        if added:
            self._trace(conn, ctx, "follow_up.scheduled", "scheduled", reason, item)
        return added

    def due(self, conn: sqlite3.Connection) -> list[Scheduled]:
        return workflow.due_items(conn, iso(self._clock.now()))

    def is_missed(self, item: Scheduled) -> bool:
        """So late that sending it now would confuse the person."""
        return self._clock.now() - datetime.fromisoformat(item.due_at) > MISSED_AFTER

    def finish(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        item: Scheduled,
        state: str,
        reason: str,
    ) -> bool:
        """False if it was already finished: a due item takes effect once."""
        done = workflow.finish_scheduled(
            conn, item.schedule_id, state, reason, iso(self._clock.now())
        )
        if done:
            self._trace(conn, ctx, f"follow_up.{state}", state, reason, item)
        return done

    def cancel_for(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect_id: str,
        reason: str,
        *,
        only: tuple[str, ...] = (*MESSAGES, CALL),
    ) -> int:
        count = workflow.cancel_schedule(
            conn, prospect_id, reason, iso(self._clock.now()), only=only
        )
        if count:
            self._tracer.record(
                conn,
                ctx,
                "scheduler",
                "follow_up.cancelled",
                "cancelled",
                reason,
                prospect_id=prospect_id,
                count=count,
            )
        return count

    def failed_attempt(
        self, conn: sqlite3.Connection, ctx: TraceContext, item: Scheduled, error: str
    ) -> bool:
        """Count a failure. Returns True when there are no attempts left."""
        attempts = workflow.count_schedule_attempt(conn, item.schedule_id, iso(self._clock.now()))
        if attempts < MAX_ATTEMPTS:
            self._trace(conn, ctx, "follow_up.retry", "scheduled", error, item)
            return False
        return self.finish(conn, ctx, item, "failed", error)

    def _trace(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        action: str,
        result: str,
        reason: str,
        item: Scheduled,
    ) -> None:
        self._tracer.record(
            conn,
            ctx,
            "scheduler",
            action,
            result,
            reason,
            prospect_id=item.prospect_id,
            schedule_id=item.schedule_id,
            due_at=item.due_at,
        )
