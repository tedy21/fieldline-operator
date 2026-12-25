"""The regular look at the whole pipeline. It repairs what is safe to repair, asks a person about
the rest, and says nothing when nothing is wrong."""

import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta

from fieldline_operator.common import Clock, canonical_json, iso, new_id
from fieldline_operator.delivery.pilots import PilotTracker
from fieldline_operator.executor.orchestrator import Orchestrator
from fieldline_operator.messaging.inbox import Inbox
from fieldline_operator.observability.tracing import SYSTEM_SESSION, TraceContext, Tracer
from fieldline_operator.persistence import operations
from fieldline_operator.persistence.db import Database
from fieldline_operator.policy.kill_switch import KillSwitch

REMIND_AFTER = timedelta(hours=24)
_UNHEALTHY = (
    "pending_events", "failed_events", "uncertain_actions", "running_tasks", "restriction_problems",
    "unanswered_messages",
)  # fmt: skip
_FOR_OWNER = ("approvals_waiting", "holds_waiting", "sending_paused", "blocked_prospects")


@dataclass
class Beat:
    at: str
    state: str
    found: dict[str, list[str]]
    repaired: dict[str, int] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        return {name: len(ids) for name, ids in self.found.items()}


class Heartbeat:
    def __init__(
        self,
        db: Database,
        inbox: Inbox,
        orchestrator: Orchestrator,
        pilots: PilotTracker,
        kill: KillSwitch,
        tracer: Tracer,
        clock: Clock,
    ) -> None:
        self._db = db
        self._inbox = inbox
        self._orchestrator = orchestrator
        self._pilots = pilots
        self._kill = kill
        self._tracer = tracer
        self._clock = clock

    def beat(self) -> Beat:
        """Events are finished even while stopped: an opt-out has to count. Nothing else is."""
        repaired = {"events": len(self._inbox.recover())}
        with self._db.read() as conn:
            stopped = self._kill.is_stopped(conn)
        if not stopped:
            tasks, actions = self._orchestrator.tend()
            settled = sum(state != "uncertain" for state in actions.values())
            repaired |= {"tasks": tasks, "actions": settled, "pilots": len(self._pilots.track())}
            repaired["messages"] = self._orchestrator.reopen_unanswered()
        with self._db.transaction() as conn:
            beat = self._look(conn)
            beat.repaired = {name: count for name, count in repaired.items() if count}
            self._tell_owner(conn, beat)
            report = {"found": beat.counts(), "repaired": beat.repaired}
            operations.save_heartbeat(conn, beat.at, beat.state, canonical_json(report))
            if beat.repaired:
                self._tracer.record(
                    conn,
                    TraceContext(new_id("trc"), SYSTEM_SESSION),
                    "heartbeat",
                    "heartbeat.repaired",
                    beat.state,
                    ", ".join(f"{count} {name}" for name, count in beat.repaired.items()),
                )
        return beat

    def look(self) -> Beat:
        """The same report without touching anything. Works while a worker is busy or hangs."""
        with self._db.read() as conn:
            return self._look(conn)

    def _look(self, conn: sqlite3.Connection) -> Beat:
        now = iso(self._clock.now())
        found = operations.look(conn, now)
        if self._kill.is_stopped(conn):
            state = "stopped"
        elif any(found[name] for name in _UNHEALTHY):
            state = "unhealthy"
        elif any(found[name] for name in _FOR_OWNER):
            state = "needs_owner"
        else:
            state = "ok"
        return Beat(now, state, found)

    def _tell_owner(self, conn: sqlite3.Connection, beat: Beat) -> None:
        """Once per subject. A heartbeat that repeats itself teaches the owner to ignore it."""
        news = [
            ("attention.blocked", prospect, "nothing can move this prospect without you")
            for prospect in beat.found["blocked_prospects"]
        ]
        before = iso(self._clock.now() - REMIND_AFTER)
        news += [
            (f"attention.{kind}", subject, f"this {kind} has waited for you for over a day")
            for kind, subject in operations.waiting_since(conn, before)
        ]
        for kind, subject, message in news:
            operations.notify_once(conn, kind=kind, subject_id=subject, message=message, at=beat.at)
