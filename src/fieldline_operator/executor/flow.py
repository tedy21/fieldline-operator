"""The workflow as a LangGraph graph: one lead that routes, and nodes that each do one thing.

    lead --> qualification | product | conversation   one specialist answers one task
         --> handoff      an accepted answer takes effect; it may create the next task
         --> policy       an answer that would reach a person becomes an action, if policy allows it
         --> approval     the graph pauses here until the owner has decided
         --> outbox       the only way out; policy looks once more
         --> record       what really happened changes the sale
         --> follow_up    a date that has come
         --> END

Every node returns to the lead. One execution (a LangGraph thread) belongs to one trigger: an event
or a follow-up that came due, for one prospect in one run.

Two rules make a crash harmless, because LangGraph runs an interrupted node again from its start:

1. `operator.db` says what is true. The checkpoint only says where we were. Each node reads the
   rows it was sent to, and does nothing if they have moved on.
2. The state holds ids and verdicts, never a person's words, a context or a secret.

So a checkpoint that cannot be read, or that belongs to other work, is thrown away: the lead then
finds the place again. That can never repeat an effect, because no effect is recorded in it.
"""

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, StateSnapshot, interrupt
from langsmith import tracing_context

from fieldline_operator.agents.model import Agent, Json, TaskKind
from fieldline_operator.common import Clock, iso, sha256_text
from fieldline_operator.executor.sales import SalesWorkflow, follow_up_trace
from fieldline_operator.messaging.outbox import Outbox, Submission
from fieldline_operator.messaging.scheduler import Scheduler
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.checkpoints import Checkpoints
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.records import OutboxItem
from fieldline_operator.persistence.workflow import Task
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.registry.service import RegistryService

# Far more nodes than one trigger can need: the task board allows it 15 tasks.
RECURSION_LIMIT = 300
_STARTED_WITH = ("run_id", "prospect_id", "trace_metadata", "incoming_event")
KEPT_ERRORS = 10
SPECIALISTS = (Agent.QUALIFICATION, Agent.PRODUCT, Agent.CONVERSATION)
WORK_NODES = (*SPECIALISTS, "handoff", "policy", "approval", "outbox", "record", "follow_up")


def _latest(old: list[str], new: list[str]) -> list[str]:
    return [*old, *new][-KEPT_ERRORS:]


class FlowState(TypedDict, total=False):
    """What the nodes tell each other, and what a checkpoint holds."""

    run_id: str
    prospect_id: str | None
    event_id: str | None
    trace_metadata: dict[str, str]
    incoming_event: dict[str, str | None]  # its id and kind; the text stays in the inbox
    owner_goal: Json
    virtual_now: str
    next_step: str
    current_task: Json | None
    assembled_context: Json | None  # the id of the stored record, not the context
    qualification_result: Json | None
    product_result: Json | None
    conversation_result: Json | None
    policy_decision: Json | None
    pending_action: Json | None
    approval_status: str | None
    execution_result: Json | None
    errors: Annotated[list[str], _latest]


@dataclass
class WorkReport:
    """What one call to `work` did. `finished` is False if it stopped early."""

    tasks: int = 0
    follow_ups: int = 0
    dispatched: dict[str, str] = field(default_factory=dict)
    stopped: bool = False
    finished: bool = True


@dataclass
class Turn:
    """Belongs to one call of `work`, not to the graph, so it is never in a checkpoint."""

    report: WorkReport
    skip: frozenset[str]
    steps_left: int


@dataclass(frozen=True)
class Case:
    """One trigger: the thread that has something to do."""

    run_id: str
    prospect_id: str | None
    trace_id: str
    event_id: str | None = None
    schedule_id: str | None = None

    @property
    def thread_id(self) -> str:
        return f"{self.run_id}/{self.prospect_id or '-'}/{self.trace_id}"


class Work(Protocol):
    """What the nodes call. The business rules live behind it, not in the graph."""

    def run_task(self, task: Task) -> None: ...
    def apply_answer(self, task: Task) -> Submission | None: ...
    def fire(self, schedule_id: str) -> None: ...
    def settle(self, outbox_id: str) -> bool: ...
    def place_lost(self, trace_id: str, run_id: str, reason: str) -> None: ...


class _Node(Protocol):
    def __call__(self, state: FlowState, runtime: Runtime[Turn]) -> FlowState: ...


class SalesFlow:
    def __init__(
        self,
        db: Database,
        checkpoints: Checkpoints,
        work: Work,
        sales: SalesWorkflow,
        scheduler: Scheduler,
        outbox: Outbox,
        registry: RegistryService,
        kill: KillSwitch,
        clock: Clock,
    ) -> None:
        self._db = db
        self._checkpoints = checkpoints
        self._work = work
        self._sales = sales
        self._scheduler = scheduler
        self._outbox = outbox
        self._registry = registry
        self._kill = kill
        self._clock = clock
        self._compiled: CompiledStateGraph[FlowState, Turn, FlowState, FlowState] | None = None

    def build(self) -> StateGraph[FlowState, Turn, FlowState, FlowState]:
        graph = StateGraph(FlowState, context_schema=Turn)
        graph.add_node("lead", self._lead)
        for agent in SPECIALISTS:
            graph.add_node(agent.value, self._specialist(agent))
        graph.add_node("handoff", self._handoff)
        graph.add_node("policy", self._policy)
        graph.add_node("approval", self._approval)
        graph.add_node("outbox", self._send)
        graph.add_node("record", self._record)
        graph.add_node("follow_up", self._follow_up)
        graph.add_edge(START, "lead")
        graph.add_conditional_edges(
            "lead", lambda state: state["next_step"], {**{n: n for n in WORK_NODES}, END: END}
        )
        for name in WORK_NODES:
            graph.add_edge(name, "lead")
        return graph

    def diagram(self) -> str:
        """Mermaid, drawn by LangGraph from the graph that runs."""
        return self.build().compile().get_graph().draw_mermaid()

    # ------------------------------------------------------------ from outside

    def next_case(self, skip: frozenset[str], avoid: frozenset[str] = frozenset()) -> Case | None:
        """Which thread has something to do. Messages come last, so that a newer message from
        the same person can still replace them. `avoid` names people whose work just failed."""
        with self._db.read() as conn:
            for action in workflow.unsettled_actions(conn):
                if action.prospect_id not in avoid and self._sales.can_settle(conn, action):
                    return self._case_of_action(conn, action.outbox_id)
            if due := [i for i in self._scheduler.due(conn) if i.prospect_id not in avoid]:
                item = due[0]
                prospect = workflow.get_prospect(conn, item.prospect_id)
                run_id = prospect.session_id if prospect else ""
                trace_id = follow_up_trace(item.schedule_id)
                return Case(run_id, item.prospect_id, trace_id, schedule_id=item.schedule_id)
            if task := workflow.next_task(conn, avoid=avoid):
                return Case(task.session_id, task.prospect_id, task.trace_id, task.event_id)
            for waiting in repo.outbox_in_state(conn, "approved"):
                case = self._case_of_action(conn, waiting.outbox_id)
                if waiting.outbox_id not in skip and case.prospect_id not in avoid:
                    return case
        return None

    @staticmethod
    def _case_of_action(conn: sqlite3.Connection, outbox_id: str) -> Case:
        item = repo.get_outbox(conn, outbox_id)
        if item is None:
            raise LookupError(f"unknown outbox item {outbox_id}")
        action = workflow.get_action(conn, outbox_id)
        prospect_id = action.prospect_id if action else None
        return Case(item.session_id, prospect_id, item.trace_id, item.event_id)

    def run(self, case: Case, turn: Turn) -> None:
        """Start this thread, go on where it was interrupted, or give it the owner's decision."""
        try:
            self._run(case, turn)
        except sqlite3.DatabaseError:
            if not self._checkpoints.damaged():
                raise  # it was the other database, or this one is only busy
            turn.steps_left -= 1  # a disk that keeps failing must not hold us here
            self._compiled = None
            aside = self._checkpoints.set_aside()
            self._work.place_lost(case.trace_id, case.run_id, f"damaged, kept as {aside.name}")

    def _run(self, case: Case, turn: Turn) -> None:
        graph = self._graph()
        place = self._readable_place(graph, case)
        given: FlowState | Command[Any] | None
        if place is None:
            given = self._start(case)
        elif place.interrupts:
            # Only a wake-up: the approval node reads the decision itself.
            given = Command(resume="look again")
        elif place.next:
            given = None
        else:
            given = self._start(case)
        # LangSmith would send every state to its service if the environment asks for it.
        with tracing_context(enabled=False):
            graph.invoke(given, _config(case.thread_id), context=turn, durability="sync")

    def _readable_place(self, graph: Any, case: Case) -> StateSnapshot | None:
        """None if the thread is new, or if its checkpoint had to be thrown away."""
        try:
            place: StateSnapshot = graph.get_state(_config(case.thread_id))
        except sqlite3.DatabaseError:
            raise
        except Exception as exc:  # whatever a changed or half-written value makes of itself
            problem = type(exc).__name__
        else:
            if not place.values and not place.next:
                return None
            if self._belongs_to(place, case):
                return place
            problem = "not of this thread"
        self._checkpoints.forget(case.thread_id)
        self._work.place_lost(case.trace_id, case.run_id, f"unreadable checkpoint: {problem}")
        return None

    @staticmethod
    def _belongs_to(place: StateSnapshot, case: Case) -> bool:
        values = place.values
        return (
            all(name in values for name in _STARTED_WITH)
            and values["run_id"] == case.run_id
            and values["prospect_id"] == case.prospect_id
            and values["trace_metadata"].get("trace_id") == case.trace_id
            and set(place.next) <= {"lead", *WORK_NODES}
        )

    def place(self, thread_id: str) -> tuple[tuple[str, ...], Json]:
        """The nodes that come next in this thread, and its state."""
        found = self._graph().get_state(_config(thread_id))
        return tuple(found.next), dict(found.values)

    def history(self, trace_id: str) -> Iterator[tuple[str, str]]:
        """Thread and node, in the order in which the lead chose them."""
        saver = self._checkpoints.saver()
        threads = {
            str(c.config["configurable"]["thread_id"]): None
            for c in saver.list(None)
            if str(c.config["configurable"]["thread_id"]).endswith(f"/{trace_id}")
        }
        for thread_id in threads:
            for place in reversed(list(self._graph().get_state_history(_config(thread_id)))):
                yield from ((thread_id, node) for node in place.next if node in WORK_NODES)

    def finished_before(self, moment: datetime) -> list[str]:
        """Threads that nobody needs any more: old, and with nothing open in `operator.db`.
        What the checkpoint itself says does not count."""
        with self._db.read() as conn:
            return [
                thread_id
                for thread_id, moved in self._checkpoints.threads().items()
                if moved is not None
                and moved < moment
                and not workflow.trace_is_open(conn, thread_id.rsplit("/", 1)[-1])
            ]

    def _graph(self) -> CompiledStateGraph[FlowState, Turn, FlowState, FlowState]:
        if self._compiled is None:
            self._compiled = self.build().compile(checkpointer=self._checkpoints.saver())
        return self._compiled

    def _start(self, case: Case) -> FlowState:
        with self._db.read() as conn:
            goal = self._registry.catalog(conn).all("owner")[0]["goal"]
            event = repo.get_event(conn, case.run_id, case.event_id) if case.event_id else None
        kind = "follow_up" if case.schedule_id else event.type if event else None
        return {
            "run_id": case.run_id,
            "prospect_id": case.prospect_id,
            "event_id": case.event_id,
            "trace_metadata": {"trace_id": case.trace_id, "thread_id": case.thread_id},
            "incoming_event": {"id": case.schedule_id or case.event_id, "kind": kind},
            "owner_goal": {k: goal[k] for k in ("measure", "target", "status")},
        }

    # ------------------------------------------------------------ the lead

    def _lead(self, state: FlowState, runtime: Runtime[Turn]) -> FlowState:
        """Decide what comes next, from the database. Changes nothing and sends nothing."""
        turn = runtime.context
        with self._db.read() as conn:
            if self._kill.is_stopped(conn):
                turn.report.stopped, turn.report.finished = True, False
                return self._go(END)
            if turn.steps_left <= 0:
                turn.report.finished = False
                return self._go(END)
            turn.steps_left -= 1
            return self._choose(conn, state, turn)

    def _go(self, step: str, **changes: Any) -> FlowState:
        update: FlowState = {"next_step": step, "virtual_now": iso(self._clock.now())}
        update.update(changes)  # type: ignore[typeddict-item]
        return update

    def _choose(self, conn: sqlite3.Connection, state: FlowState, turn: Turn) -> FlowState:
        trace_id, prospect_id = state["trace_metadata"]["trace_id"], state["prospect_id"]
        actions = repo.outbox_of_trace(conn, trace_id)
        for item in actions:
            action = workflow.get_action(conn, item.outbox_id)
            if action and not action.settled and self._sales.can_settle(conn, action):
                return self._go("record", pending_action=_action(item.outbox_id, item.kind))
        if state["incoming_event"]["kind"] == "follow_up":
            wanted = state["incoming_event"]["id"]
            if any(i.schedule_id == wanted for i in self._scheduler.due(conn)):
                return self._go("follow_up")
        task = workflow.next_task(conn, prospect_id) if prospect_id else None
        if task is not None:
            if task.trace_id != trace_id:
                return self._go(END)  # something else from this person goes first
            chosen = {"task_id": task.task_id, "kind": task.kind, "agent": task.agent}
            if task.state == "pending":
                return self._go(task.agent, current_task=chosen)
            reaches_out = self._sales.proposes_action(conn, task)
            return self._go("policy" if reaches_out else "handoff", current_task=chosen)
        for item in actions:
            tried = item.outbox_id in turn.report.dispatched or item.outbox_id in turn.skip
            if item.state == "approved" and not tried:
                return self._go("outbox", pending_action=_action(item.outbox_id, item.kind))
        for item in actions:
            if item.state == "pending":
                return self._go("approval", pending_action=_action(item.outbox_id, item.kind))
        return self._go(END)

    # ------------------------------------------------------------ the specialists

    def _specialist(self, agent: Agent) -> _Node:
        """One agent answers one task. It gets its context from the ContextAssembler, cannot call
        another agent, and can only ask the lead for help. Its answer is stored, not carried out."""

        def node(state: FlowState, runtime: Runtime[Turn]) -> FlowState:
            task = self._task(state)
            if task is None or task.state != "pending" or task.agent != agent:
                return {}  # done before a crash, or cancelled since
            self._work.run_task(task)
            runtime.context.report.tasks += 1
            with self._db.read() as conn:
                after = workflow.get_task(conn, task.task_id) or task
                contexts = workflow.contexts_of(conn, task.task_id)
            update: FlowState = {
                "current_task": {**(state["current_task"] or {}), "state": after.state},
                "assembled_context": {"context_id": contexts[-1].context_id} if contexts else None,
            }
            if after.last_error and after.state in ("pending", "failed"):
                # Only our own words, before the colon: the rest may quote an answer.
                update["errors"] = [f"{task.kind}: {after.last_error.partition(':')[0]}"]
            result = _verdict(after)
            if agent is Agent.QUALIFICATION:
                update["qualification_result"] = result
            elif agent is Agent.PRODUCT:
                update["product_result"] = result
            else:
                update["conversation_result"] = result
            return update

        return node

    def _task(self, state: FlowState) -> Task | None:
        chosen = state.get("current_task")
        if not chosen:
            return None
        with self._db.read() as conn:
            task = workflow.get_task(conn, chosen["task_id"])
        return task if task and task.trace_id == state["trace_metadata"]["trace_id"] else None

    def _action(self, conn: sqlite3.Connection, state: FlowState) -> OutboxItem | None:
        """The action the lead chose, if it is one of this thread."""
        chosen = state.get("pending_action")
        item = repo.get_outbox(conn, chosen["outbox_id"]) if chosen else None
        return item if item and item.trace_id == state["trace_metadata"]["trace_id"] else None

    # ------------------------------------------------------------ from an answer to the world

    def _handoff(self, state: FlowState, runtime: Runtime[Turn]) -> FlowState:
        """An answer takes effect. The effect and the mark that it happened share a transaction."""
        self._apply(state, runtime)
        return {}

    def _policy(self, state: FlowState, runtime: Runtime[Turn]) -> FlowState:
        """The policy engine decides what happens to a proposed action, and its decision is stored
        with the action. What this node returns is a note about that, and opens nothing."""
        submission = self._apply(state, runtime)
        if submission is None or submission.decision is None:
            return {"policy_decision": None}
        decision = submission.decision
        return {
            "policy_decision": {
                "decision": decision.decision.value,
                "rule_id": decision.rule_id,
                "policy_version": decision.policy_version,
                "outbox_id": submission.outbox_id,
            },
        }

    def _apply(self, state: FlowState, runtime: Runtime[Turn]) -> Submission | None:
        task = self._task(state)
        if task is None or task.state != "answered":
            return None
        runtime.context.report.tasks += 1
        return self._work.apply_answer(task)

    def _approval(self, state: FlowState) -> FlowState:
        """Pause until the owner has decided. Nothing above `interrupt` may have an effect,
        because this node runs again from its first line when the graph goes on."""
        with self._db.read() as conn:
            item = self._action(conn, state)
            approval = repo.approval_for(conn, "outbox", item.outbox_id) if item else None
        if approval is None:
            return {"approval_status": None}
        if approval.state == "pending":
            interrupt(
                {
                    "approval_id": approval.approval_id,
                    "outbox_id": approval.subject_id,
                    "rule_id": approval.rule_id,
                    "content_sha256": approval.content_sha256,
                }
            )
        # Whoever resumed us is not asked what the decision was. It is where the owner put it,
        # and if there is none yet, the lead sends us straight back here.
        with self._db.read() as conn:
            decided = repo.get_approval(conn, approval.approval_id)
        return {"approval_status": decided.state if decided else None}

    def _send(self, state: FlowState, runtime: Runtime[Turn]) -> FlowState:
        """Hand one approved action to the outbox, which asks policy again, checks that the content
        is still what was approved, and claims it. A second call finds it claimed or sent."""
        with self._db.read() as conn:
            item = self._action(conn, state)
        if item is None:
            return {"execution_result": None}
        # Anything but `approved` was sent, taken back or is being looked up since.
        done = item.state != "approved"
        result = item.state if done else self._outbox.dispatch(item.outbox_id)
        runtime.context.report.dispatched[item.outbox_id] = result
        return {"execution_result": {"outbox_id": item.outbox_id, "state": result}}

    def _record(self, state: FlowState) -> FlowState:
        """The sale follows what was really delivered. An action counts once."""
        with self._db.read() as conn:
            item = self._action(conn, state)
            action = workflow.get_action(conn, item.outbox_id) if item else None
        if action is not None and not action.settled:
            self._work.settle(action.outbox_id)
        return {}

    def _follow_up(self, state: FlowState, runtime: Runtime[Turn]) -> FlowState:
        """A date has come, in simulated time. The entry and its work are stored together."""
        schedule_id = state["incoming_event"]["id"] or ""
        with self._db.read() as conn:
            item = workflow.get_scheduled(conn, schedule_id)
        if item is None or item.state != "scheduled":
            return {}
        self._work.fire(schedule_id)
        runtime.context.report.follow_ups += 1
        return {}


def _config(thread_id: str) -> Any:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}


def _action(outbox_id: str, kind: str) -> Json:
    return {"outbox_id": outbox_id, "kind": kind}


def _verdict(task: Task) -> Json:
    """The codes in an answer. Quotes, reasons and texts stay in the task's own record."""
    found: Json = {"task_id": task.task_id, "kind": task.kind, "state": task.state}
    if not task.output_json:
        return found
    result = json.loads(task.output_json)
    shown = {
        TaskKind.QUALIFY: ("result", "missing", "confidence"),
        TaskKind.SUMMARISE_NEED: ("known",),
        TaskKind.SOLVE: ("fits", "product_id", "claim_ids", "pricing_status"),
        TaskKind.ASSESS: ("verdict", "claim_ids"),
        TaskKind.READ: ("intents",),
    }.get(TaskKind(task.kind), ())
    found |= {name: result[name] for name in shown}
    if task.kind == TaskKind.COMPOSE:
        found["parts"] = [p["type"] for p in result["parts"]]
        found["answer_sha256"] = sha256_text(task.output_json)
    return found
