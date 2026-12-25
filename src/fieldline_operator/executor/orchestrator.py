"""Runs the sales graph, and does the work its nodes ask for. Agents only answer.

`flow.py` holds the graph and decides what comes next. This module finds the threads that have
something to do, runs them one at a time, and carries out one task: context, agent, check, answer.

An answer is stored before its effects are applied, in separate transactions. A crash between
them applies the stored answer again from a clean state, without asking the agent twice.
"""

import json
import sqlite3
import threading
from collections.abc import Callable

from fieldline_operator.agents.checks import UNCONFIRMED, check
from fieldline_operator.agents.model import (
    Agent,
    Answer,
    Brain,
    BrainStoppedError,
    Job,
    Json,
    UnusableAnswerError,
    schema_problem,
)
from fieldline_operator.agents.retry import INTERRUPTED
from fieldline_operator.common import Clock, canonical_json, iso
from fieldline_operator.context.assembler import ContextAssembler, ContextError
from fieldline_operator.executor.flow import SalesFlow, Turn, WorkReport
from fieldline_operator.executor.sales import SalesWorkflow, follow_up_trace
from fieldline_operator.executor.tasks import MAX_HELP_ROUNDS, TaskBoard
from fieldline_operator.messaging.outbox import Outbox, Submission
from fieldline_operator.messaging.scheduler import Scheduler
from fieldline_operator.observability.security import Level, SecurityLog
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import operations, workflow
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.checkpoints import Checkpoints
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.workflow import Task
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.registry.catalog import Catalog
from fieldline_operator.registry.service import RegistryService

MAX_ATTEMPTS = 3
MAX_STEPS = 2000

Checker = Callable[[Job, Json, Catalog, str], list[str]]


class Orchestrator:
    def __init__(
        self,
        db: Database,
        registry: RegistryService,
        outbox: Outbox,
        kill: KillSwitch,
        board: TaskBoard,
        scheduler: Scheduler,
        sales: SalesWorkflow,
        assembler: ContextAssembler,
        brain: Brain,
        tracer: Tracer,
        clock: Clock,
        checker: Checker = check,
        *,
        checkpoints: Checkpoints,
    ) -> None:
        self._db = db
        self._registry = registry
        self._outbox = outbox
        self._kill = kill
        self._board = board
        self._scheduler = scheduler
        self._sales = sales
        self._assembler = assembler
        self._brain = brain
        self._tracer = tracer
        self._clock = clock
        self._check = checker
        self._security = SecurityLog(clock)
        self._one_at_a_time = threading.Lock()
        self.flow = SalesFlow(
            db, checkpoints, self, sales, scheduler, outbox, registry, kill, clock
        )

    # ------------------------------------------------------------ driving the graph

    def work(
        self,
        max_steps: int = MAX_STEPS,
        *,
        reconcile: bool = True,
        skip: frozenset[str] = frozenset(),
    ) -> WorkReport:
        """Do everything that can be done now, then return. Starts no background work.

        Finds a thread with something to do and lets the graph run it, until it ends or pauses.
        `skip` names actions that were just tried and have to wait before the next attempt.
        """
        turn = Turn(WorkReport(), skip, max_steps)
        report = turn.report
        failed: dict[str, Exception] = {}
        with self._one_at_a_time:
            if reconcile and not self._stopped():
                self._outbox.recover()  # ask about uncertain deliveries, never re-send them
            while turn.steps_left > 0:
                if self._stopped():
                    report.stopped, report.finished = True, False
                    return report
                case = self.flow.next_case(skip | report.dispatched.keys(), frozenset(failed))
                if case is None:
                    break
                try:
                    self.flow.run(case, turn)
                except Exception as exc:
                    if case.prospect_id is None:
                        raise
                    failed[case.prospect_id] = exc  # the others go on
            else:
                report.finished = False
        if failed:  # what is stored is tried again later, and the runner waits longer each time
            self._tell_of(failed)
            raise next(iter(failed.values()))
        return report

    def _tell_of(self, failed: dict[str, Exception]) -> None:
        with self._db.transaction() as conn:
            for prospect_id, exc in failed.items():
                operations.notify_once(
                    conn,
                    kind="attention.work_failed",
                    subject_id=prospect_id,
                    message=f"work for this prospect keeps failing: {type(exc).__name__}",
                    at=iso(self._clock.now()),
                )

    def place_lost(self, trace_id: str, run_id: str, reason: str) -> None:
        """A checkpoint was thrown away. The work itself is in the database and goes on."""
        with self._db.transaction() as conn:
            ctx = TraceContext(trace_id, run_id)
            self._tracer.record(conn, ctx, "graph", "graph.place_lost", "restarted", reason)
            operations.notify_once(
                conn,
                kind="graph.place_lost",
                subject_id=trace_id,
                message=f"the graph lost its place and starts at its lead again: {reason}",
                at=iso(self._clock.now()),
            )

    def has_work(self, skip: frozenset[str] = frozenset()) -> bool:
        """A cheap look, so that an idle operator writes nothing."""
        with self._db.read() as conn:
            if self._kill.is_stopped(conn):
                return False
            if workflow.next_task(conn) or self._scheduler.due(conn):
                return True
            if any(i.outbox_id not in skip for i in repo.outbox_in_state(conn, "approved")):
                return True
            return any(self._sales.can_settle(conn, a) for a in workflow.unsettled_actions(conn))

    def tend(self) -> tuple[int, dict[str, str]]:
        """Pick up what no worker holds any more: interrupted tasks and uncertain deliveries.

        Holding the lock means that nobody is running a task, so a `running` one was abandoned.
        """
        with self._one_at_a_time:
            if self._stopped():
                return 0, {}
            return self.recover(), self._outbox.recover()

    def reopen_unanswered(self) -> int:
        """Read again what somebody wrote last, if it was read and led to nothing at all."""
        with self._one_at_a_time, self._db.transaction() as conn:
            if self._kill.is_stopped(conn):
                return 0
            tasks = [workflow.get_task(conn, i) for i in operations.unanswered(conn)]
            return sum(self._sales.reopen(conn, task) for task in tasks if task)

    def recover(self) -> int:
        """After a restart: a task that was running has no stored answer, so it runs again."""
        with self._db.transaction() as conn:
            interrupted = workflow.running_tasks(conn)
            for task in interrupted:
                self._trace(conn, task, "recovery.task", "resumed", "interrupted before an answer")
        for task in interrupted:
            self._attempt_failed(task, INTERRUPTED)
        return len(interrupted)

    def _stopped(self) -> bool:
        with self._db.read() as conn:
            return self._kill.is_stopped(conn)

    # ------------------------------------------------------------ what the nodes do

    def settle(self, outbox_id: str) -> bool:
        with self._db.transaction() as conn:
            action = workflow.get_action(conn, outbox_id)
            return action is not None and self._sales.settle(conn, action)

    def fire(self, schedule_id: str) -> None:
        with self._db.read() as conn:
            item = workflow.get_scheduled(conn, schedule_id)
        if item is None or item.state != "scheduled":
            return
        try:
            with self._db.transaction() as conn:
                current = workflow.get_scheduled(conn, schedule_id)
                if current and current.state == "scheduled":
                    self._sales.follow_up(conn, current)
        except Exception as exc:  # rolled back: the entry is still there
            with self._db.transaction() as conn:
                ctx = TraceContext(follow_up_trace(schedule_id))
                if self._scheduler.failed_attempt(conn, ctx, item, type(exc).__name__):
                    repo.insert_notification(
                        conn,
                        kind="escalation",
                        subject_id=item.prospect_id,
                        message="a follow-up failed for good",
                        at=iso(self._clock.now()),
                    )

    def run_task(self, task: Task) -> None:
        """One attempt: context, agent, check, stored answer."""
        job = self._prepare(task)
        if job is None:
            return
        try:
            answer = self._brain.run(job)
        except BrainStoppedError:
            with self._db.transaction() as conn:
                workflow.release_task(conn, task.task_id, iso(self._clock.now()))
            return
        except UnusableAnswerError as exc:
            self._attempt_failed(task, str(exc))
            return
        except Exception as exc:  # whatever an agent does, it costs only this attempt
            self._attempt_failed(task, f"no answer: {type(exc).__name__}")
            return
        self._accept(task, job, answer)

    def apply_answer(self, task: Task) -> Submission | None:
        return self._apply(task)

    def _prepare(self, task: Task) -> Job | None:
        """Claim the task and build its context. The claim survives a crash in the agent."""
        try:
            with self._db.transaction() as conn:
                if not workflow.claim_task(conn, task.task_id, iso(self._clock.now())):
                    return None
        except sqlite3.IntegrityError:
            return None
        try:
            with self._db.transaction() as conn:
                claimed = workflow.get_task(conn, task.task_id)
                if claimed is None or claimed.state != "running":
                    return None
                context = self._assembler.assemble(conn, claimed)
                self._tracer.record(
                    conn,
                    self._board.ctx(claimed),
                    "context",
                    "context.assembled",
                    "assembled",
                    f"{len(context.items)} items, {len(context.dropped)} left out",
                    task_id=claimed.task_id,
                    context_id=context.context_id,
                    prospect_id=claimed.prospect_id,
                    agent=claimed.agent,
                    kind=claimed.kind,
                    **context.report,
                )
        except ContextError as exc:  # the same facts would refuse again
            with self._db.transaction() as conn:
                self._trace(conn, task, "context.refused", "refused", str(exc))
            self._attempt_failed(task, f"no context: {exc}", final=True)
            return None
        except Exception as exc:  # a fault of ours: it costs this attempt, not the operator
            self._attempt_failed(task, f"no context: {type(exc).__name__}")
            return None
        return Job.of(claimed, context)

    def _accept(self, task: Task, job: Job, answer: Answer) -> None:
        """Check the answer and store it. Nothing has happened yet when this returns."""
        problem = schema_problem(job.kind, "output", answer.value)
        if problem:
            self._refused(task, answer, "invalid_answer", "refused by the schema")
            self._attempt_failed(task, f"invalid answer: {problem}")
            return
        value: Json = answer.value
        if value["status"] == "needs_help":
            if task.help_rounds > MAX_HELP_ROUNDS:
                self._attempt_failed(task, "keeps asking for help", final=True)
                return
            with self._db.transaction() as conn:
                current = workflow.get_task(conn, task.task_id)
                record = self._registry.catalog(conn).get("agent", task.agent)
                if current and current.state == "running" and record:
                    self._board.delegate(conn, current, value["requests"], record["may_request"])
            return
        with self._db.read() as conn:
            catalog = self._registry.catalog(conn)
        problems = self._check(job, value["result"], catalog, iso(self._clock.now())[:10])
        if problems:
            self._refused(task, answer, "unsupported_answer", "refused by the checks")
            if any(p.startswith(UNCONFIRMED) for p in problems):
                self._not_confirmed(task)
            self._attempt_failed(task, f"unsupported answer: {'; '.join(problems[:3])}")
            return
        with self._db.transaction() as conn:
            stored = workflow.store_answer(
                conn, task.task_id, canonical_json(value["result"]), iso(self._clock.now())
            )
            self._trace(
                conn,
                task,
                "task.answered",
                "stored" if stored else "discarded",
                f"decided by {answer.decided_by}, from context {job.context.context_id}",
            )

    def _refused(self, task: Task, answer: Answer, category: str, enforcement: str) -> None:
        """An answer that was not accepted. Most are mistakes, so the owner is not told of each."""
        source = "model" if answer.decided_by != "rules" else "rules"
        with self._db.transaction() as conn:
            self._security.record(
                conn, self._board.ctx(task), Level.BLOCKED, source=source, category=category,
                enforcement=enforcement, specialist=task.agent,
            )  # fmt: skip

    def _not_confirmed(self, task: Task) -> None:
        """A model says qualified and our criteria are not met: uncertain, so the owner may look.
        The sale goes on with a question, not with an offer."""
        with self._db.transaction() as conn:
            prospect = workflow.get_prospect(conn, task.prospect_id)
            self._security.record(
                conn, self._board.ctx(task), Level.ESCALATED, source="model",
                category="unconfirmed_verdict", enforcement="not qualified", specialist=task.agent,
                subject=prospect.contact_id if prospect else "",
                alert="an agent called somebody qualified, but their own words do not confirm it",
            )  # fmt: skip

    def _apply(self, task: Task) -> Submission | None:
        """The action that the answer proposed, if it did, with what policy said about it."""
        try:
            with self._db.transaction() as conn:
                current = workflow.get_task(conn, task.task_id)
                if current is None or current.state != "answered":
                    return None
                workflow.set_task_state(conn, task.task_id, "done", iso(self._clock.now()))
                result: Json = json.loads(current.output_json or "{}")
                if current.parent_task_id:
                    self._board.report_back(conn, current, result)
                else:
                    self._board.handoff(
                        conn, current, current.agent, Agent.ORCHESTRATOR, "result", current.kind
                    )
                return self._sales.apply(conn, current, result)
        except Exception as exc:  # rolled back, and the same answer would fail again
            self._attempt_failed(task, f"could not be applied: {type(exc).__name__}", final=True)
            return None

    def _attempt_failed(self, task: Task, error: str, *, final: bool = False) -> None:
        with self._db.transaction() as conn:
            current = workflow.get_task(conn, task.task_id)
            if current is None or current.state not in ("running", "answered"):
                return  # cancelled in the meantime
            now = iso(self._clock.now())
            if not final and current.attempts < MAX_ATTEMPTS:
                workflow.set_task_state(conn, task.task_id, "pending", now, error=error)
                self._trace(conn, current, "task.retry", "pending", error)
                return
            workflow.set_task_state(conn, task.task_id, "failed", now, error=error)
            self._trace(conn, current, "task.failed", "failed", error)
            if current.parent_task_id:
                self._board.report_back(conn, current, None)
                return
            self._board.handoff(
                conn, current, current.agent, Agent.ORCHESTRATOR, "failure", current.kind
            )
            self._sales.task_failed(conn, current, error)

    def _trace(
        self, conn: sqlite3.Connection, task: Task, action: str, result: str, reason: str
    ) -> None:
        self._tracer.record(
            conn,
            self._board.ctx(task),
            "orchestrator",
            action,
            result,
            reason,
            task_id=task.task_id,
            agent=task.agent,
            kind=task.kind,
        )
