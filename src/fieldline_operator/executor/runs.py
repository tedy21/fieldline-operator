"""One run: it opens once, its time only moves forward, and once closed it never opens again.

Every call that changes something has an id. Its first answer is stored with the change itself, so
a repeat gets that answer and does nothing.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fieldline_operator.common import RunClock, canonical_json, iso
from fieldline_operator.memory.service import Memory, Scope, Source
from fieldline_operator.messaging.outbox import RUN_OVER, Outbox
from fieldline_operator.messaging.scheduler import Scheduler
from fieldline_operator.observability.security import SecurityLog, screen_brief
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import runs, workflow
from fieldline_operator.persistence.runs import Run
from fieldline_operator.policy.kill_switch import KillSwitch

Json = dict[str, Any]


@dataclass(frozen=True)
class RunOrder:
    run_id: str
    client_name: str
    brief: str
    goal: Json
    virtual_now: datetime
    world_expires_at: datetime
    deadline_at: datetime | None = None
    details: Json = field(default_factory=dict)


class Runs:
    def __init__(
        self,
        outbox: Outbox,
        scheduler: Scheduler,
        memory: Memory,
        kill: KillSwitch,
        tracer: Tracer,
        clock: RunClock,
    ) -> None:
        self._outbox = outbox
        self._scheduler = scheduler
        self._memory = memory
        self._kill = kill
        self._tracer = tracer
        self._clock = clock

    # ------------------------------------------------------------ first answers

    def answered(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        tool: str,
        call_id: str,
        request_sha256: str,
        *,
        scope: str = "",
    ) -> Json | None:
        found = runs.first_answer(conn, tool, scope, call_id)
        if found is None:
            return None
        same = found[0] == request_sha256
        self._tracer.record(
            conn, ctx, "runs", "call.repeated", "same" if same else "different",
            f"{tool} came again" + ("" if same else " with other content: the first one counts"),
        )  # fmt: skip
        answer: Json = json.loads(found[1])
        return answer

    def remember(
        self,
        conn: sqlite3.Connection,
        tool: str,
        call_id: str,
        request_sha256: str,
        answer: Json,
        *,
        scope: str = "",
    ) -> None:
        text = canonical_json(answer)
        runs.insert_answer(
            conn, tool, scope, call_id, request_sha256, text, iso(self._clock.real_now())
        )

    # ------------------------------------------------------------ opening and closing

    def open(self, conn: sqlite3.Connection, ctx: TraceContext, order: RunOrder) -> str | None:
        """None if the run is open now, or why it was refused."""
        problem = self._refusal(conn, ctx, order)
        if problem:
            self._tracer.record(conn, ctx, "runs", "run.refused", "refused", problem)
            return problem
        repo.insert_session(conn, order.run_id, iso(order.virtual_now))
        runs.insert_run(
            conn,
            Run(
                order.run_id,
                "open",
                order.client_name,
                canonical_json(order.goal),
                canonical_json(order.details),
                iso(order.virtual_now),
                iso(order.deadline_at) if order.deadline_at else None,
                iso(order.world_expires_at),
            ),
        )
        for name, text in (("brief", order.brief), ("goal", canonical_json(order.goal))):
            self._memory.write(
                conn,
                scope=Scope.SESSION,
                subject_id=order.run_id,
                source=Source.SESSION_BRIEF,
                source_ref=name,
                content=text,
            )
        screen_brief(SecurityLog(self._clock), conn, ctx, order.brief)
        self._tracer.record(conn, ctx, "runs", "run.opened", "open", "start_session")
        return None

    def _refusal(self, conn: sqlite3.Connection, ctx: TraceContext, order: RunOrder) -> str | None:
        if self._kill.is_stopped(conn):
            return "the operator is stopped, and only its owner can resume it"
        # The contract does not say whether `expires_at` is real or simulated time. Refusing ends
        # the run at once, so a token is refused here only if it is expired on both clocks.
        if order.world_expires_at <= min(self._clock.real_now(), order.virtual_now):
            return "the world token has expired"
        if repo.session_exists(conn, order.run_id):
            return "this run id was used before"
        current = runs.open_run(conn)
        if current is None:
            return None
        if not self._is_over(current, order.virtual_now):
            return "another run is open: one at a time"
        self.close(conn, ctx, current.session_id, "ended", "its token or deadline has passed")
        return None

    def _is_over(self, run: Run, virtual_now: datetime) -> bool:
        latest = iso(max(self._clock.real_now(), virtual_now))
        ends = [run.world_expires_at, *([run.deadline_at] if run.deadline_at else [])]
        return min(ends) <= latest

    def close(
        self, conn: sqlite3.Connection, ctx: TraceContext, session_id: str, state: str, reason: str
    ) -> int:
        """Cancel all that has not left yet. Returns how many actions were still open."""
        open_actions = runs.unfinished_actions(conn, session_id)
        runs.close_run(conn, session_id, state, reason)
        for item in open_actions:
            withdrawn = self._outbox.withdraw(conn, item.outbox_id, RUN_OVER)
            self._tracer.record(
                conn, ctx, "runs", "action.open_at_close",
                "cancelled" if withdrawn else item.state,
                "cancelled before it left" if withdrawn else "had already been handed over",
                outbox_id=item.outbox_id,
            )  # fmt: skip
        for prospect in workflow.list_prospects(conn):
            if prospect.session_id == session_id:
                workflow.cancel_tasks(conn, prospect.prospect_id, RUN_OVER, iso(self._clock.now()))
                self._scheduler.cancel_for(conn, ctx, prospect.prospect_id, RUN_OVER)
        self._tracer.record(
            conn, ctx, "runs", f"run.{state}", state, reason, open_actions=len(open_actions)
        )
        return len(open_actions)
