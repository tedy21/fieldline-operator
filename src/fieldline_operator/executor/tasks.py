"""The task board: durable tasks, and the only way work passes from one agent to another."""

import json
import re
import sqlite3

from fieldline_operator.agents.model import (
    AGENT_OF,
    CAPABILITIES,
    Agent,
    Json,
    TaskKind,
    schema_problem,
)
from fieldline_operator.common import Clock, canonical_json, iso, new_id, sha256_json
from fieldline_operator.observability.security import Level, SecurityLog
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.workflow import Task

MAX_DEPTH = 3
MAX_HELP_ROUNDS = 2
MAX_TASKS_PER_TRIGGER = 15
MAX_TASKS_PER_PROSPECT = 80


class TaskLimitError(RuntimeError):
    """This prospect or this trigger caused too much work: a person should look."""


_PLAIN_NAME = re.compile(r"[a-z]{1,20}(?:_[a-z]{1,20}){0,4}")


class TaskBoard:
    def __init__(self, tracer: Tracer, clock: Clock) -> None:
        self._security = SecurityLog(clock)
        self._tracer = tracer
        self._clock = clock

    def add(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect_id: str,
        kind: TaskKind,
        task_input: Json,
        *,
        dedup_key: str,
        parent: Task | None = None,
    ) -> Task | None:
        """Create a task once. A repeated key changes nothing and returns None."""
        problem = schema_problem(kind, "input", task_input)
        if problem:
            raise ValueError(f"bad input for {kind}: {problem}")
        if self._over_limit(conn, prospect_id, ctx.trace_id):
            raise TaskLimitError("too many tasks for one prospect or one trigger")
        task = Task(
            seq=0,
            task_id=new_id("tsk"),
            dedup_key=dedup_key,
            session_id=ctx.session_id,
            prospect_id=prospect_id,
            parent_task_id=parent.task_id if parent else None,
            depth=parent.depth + 1 if parent else 0,
            agent=AGENT_OF[kind],
            kind=kind,
            input_json=canonical_json(task_input),
            output_json=None,
            help_json="[]",
            help_rounds=0,
            state="pending",
            attempts=0,
            last_error=None,
            trace_id=ctx.trace_id,
            event_id=ctx.event_id,
            updated_at=self.now(),
        )
        if not workflow.insert_task(conn, task, self.now()):
            self._trace(conn, ctx, "task.duplicate", "ignored", "already created", kind=kind)
            return None
        if parent is None:
            self.handoff(conn, task, Agent.ORCHESTRATOR, task.agent, "assigned", kind)
        self._trace(
            conn, ctx, "task.created", "pending", "new work", kind=kind, task_id=task.task_id
        )
        return task

    @staticmethod
    def _over_limit(conn: sqlite3.Connection, prospect_id: str, trace_id: str) -> bool:
        total, here = workflow.count_tasks(conn, prospect_id, trace_id)
        return total >= MAX_TASKS_PER_PROSPECT or here >= MAX_TASKS_PER_TRIGGER

    # ------------------------------------------------------------ delegation

    def delegate(
        self, conn: sqlite3.Connection, task: Task, requests: list[Json], may_request: list[str]
    ) -> None:
        """Turn requests for help into tasks, or into refusals the agent will be told about."""
        now = self.now()
        workflow.start_help_round(conn, task.task_id, now)
        results: list[Json] = json.loads(task.help_json)
        opened = 0
        for request in requests:
            capability, question = request["capability"], request["question"]
            reason = self._refusal(conn, task, capability, may_request)
            child = None
            if reason is None:
                kind = CAPABILITIES[capability]
                child = self.add(
                    conn,
                    self.ctx(task),
                    task.prospect_id,
                    kind,
                    {"question": question},
                    dedup_key=f"help:{task.task_id}:{sha256_json([capability, question])}",
                    parent=task,
                )
                reason = None if child else "this was already asked"
            if child:
                opened += 1
                self.handoff(
                    conn, task, task.agent, child.agent, "delegated", capability, child.task_id
                )
            else:
                # The name comes from a model, so only a plain one is repeated.
                name = capability if _PLAIN_NAME.fullmatch(capability) else "unreadable name"
                self.handoff(
                    conn, task, Agent.ORCHESTRATOR, task.agent, "refused", f"{name}: {reason}"
                )
                if capability not in may_request:
                    self._security.record(
                        conn, self.ctx(task), Level.BLOCKED, source="model", category="tool",
                        enforcement=f"refused: {reason}", specialist=task.agent,
                    )  # fmt: skip
                results.append(_help(request, "refused", None, reason))
        workflow.add_help(conn, task.task_id, canonical_json(results), now, wake=opened == 0)

    def _refusal(
        self,
        conn: sqlite3.Connection,
        task: Task,
        capability: str,
        may_request: list[str],
    ) -> str | None:
        if capability not in CAPABILITIES:
            return "nobody offers this"
        if capability not in may_request:
            return "this agent may not ask for it"
        if task.help_rounds >= MAX_HELP_ROUNDS:
            return "no more rounds of help for this task"
        if task.depth + 1 > MAX_DEPTH:
            return "too many levels of delegation"
        if self._over_limit(conn, task.prospect_id, task.trace_id):
            return "too many tasks for one prospect or one trigger"
        helper = AGENT_OF[CAPABILITIES[capability]]
        ancestor: Task | None = task
        while ancestor is not None:
            if ancestor.agent == helper:
                return "circular: this agent is already waiting further up"
            parent_id = ancestor.parent_task_id
            ancestor = workflow.get_task(conn, parent_id) if parent_id else None
        return None

    def report_back(self, conn: sqlite3.Connection, child: Task, result: Json | None) -> None:
        """Give a helper's result, or its failure, to the task that asked for it."""
        parent = workflow.get_task(conn, child.parent_task_id or "")
        if parent is None or parent.state != "waiting":
            return
        question = json.loads(child.input_json or "{}").get("question", "")
        capability = next(c for c, kind in CAPABILITIES.items() if kind == child.kind)
        status = "completed" if result is not None else "failed"
        kind = "result" if result is not None else "failure"
        self.handoff(conn, parent, child.agent, parent.agent, kind, capability, child.task_id)
        request = {"capability": capability, "question": question}
        results = [*json.loads(parent.help_json), _help(request, status, result, None)]
        open_children = [
            t
            for t in workflow.children(conn, parent.task_id)
            if t.task_id != child.task_id and t.state not in ("done", "failed", "cancelled")
        ]
        workflow.add_help(
            conn, parent.task_id, canonical_json(results), self.now(), wake=not open_children
        )

    # ------------------------------------------------------------ helpers

    def handoff(
        self,
        conn: sqlite3.Connection,
        task: Task,
        from_agent: str,
        to_agent: str,
        type_: str,
        detail: str,
        child_id: str | None = None,
    ) -> None:
        workflow.insert_handoff(
            conn,
            task,
            child_id=child_id,
            from_agent=from_agent,
            to_agent=to_agent,
            type_=type_,
            detail=detail,
            at=self.now(),
        )
        self._trace(
            conn,
            self.ctx(task),
            f"handoff.{type_}",
            type_,
            detail,
            task_id=task.task_id,
            from_agent=str(from_agent),
            to_agent=str(to_agent),
        )

    def _trace(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        action: str,
        result: str,
        reason: str,
        **details: str,
    ) -> None:
        self._tracer.record(conn, ctx, "orchestrator", action, result, reason, **details)

    def now(self) -> str:
        return iso(self._clock.now())

    @staticmethod
    def ctx(task: Task) -> TraceContext:
        return TraceContext(task.trace_id, task.session_id, task.event_id)


def _help(request: Json, status: str, result: Json | None, reason: str | None) -> Json:
    return {
        "capability": request["capability"],
        "question": request["question"],
        "status": status,
        "result": result,
        "reason": reason,
    }
