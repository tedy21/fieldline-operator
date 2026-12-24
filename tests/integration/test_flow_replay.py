"""Each node with an effect looks first whether that effect already happened. These tests run a node
again, by itself, with a stand-in behind it that would show any second call."""

from typing import Any

import pytest
from langgraph.runtime import Runtime

from fieldline_operator.agents.model import Agent
from fieldline_operator.executor.flow import Turn, WorkReport
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)


class Recorder:
    """Stands behind the nodes. It has no checks of its own, so nothing hides a second call."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return lambda *args, **kwargs: self.calls.append(name)


@pytest.fixture
def done(sales) -> Any:
    """A sale after its first answer, with a silent recorder behind the nodes."""
    sales.write("e1", NEED)
    sales.clock.advance(days=3, hours=1)
    sales.op.work()
    flow = sales.op.orchestrator.flow
    sales.behind = Recorder()
    flow._work = flow._outbox = sales.behind
    return sales


def state_of(h: Any, **changes: Any) -> Any:
    with h.op.db.read() as conn:
        event = repo.get_event(conn, "run-1", "e1")
        task = workflow.list_tasks(conn, h.prospect().prospect_id)[0]
        (item,) = repo.outbox_of_trace(conn, event.trace_id)
    return {
        "run_id": "run-1",
        "prospect_id": h.prospect().prospect_id,
        "trace_metadata": {"trace_id": event.trace_id},
        "incoming_event": {"id": "e1", "kind": "message.received"},
        "current_task": {"task_id": task.task_id, "kind": task.kind, "agent": task.agent},
        "pending_action": {"outbox_id": item.outbox_id, "kind": item.kind},
        **changes,
    }


def runtime() -> Any:
    return Runtime(context=Turn(WorkReport(), frozenset(), 10))


def test_a_specialist_does_not_answer_a_finished_task_again(done) -> None:
    node = done.op.orchestrator.flow._specialist(Agent.CONVERSATION)
    assert node(state_of(done), runtime()) == {}
    assert done.behind.calls == []


@pytest.mark.parametrize("node", ["_handoff", "_policy"])
def test_an_applied_answer_is_not_applied_again(done, node: str) -> None:
    getattr(done.op.orchestrator.flow, node)(state_of(done), runtime())
    assert done.behind.calls == []


def test_a_sent_action_is_not_dispatched_again(done) -> None:
    turn = runtime()
    result = done.op.orchestrator.flow._send(state_of(done), turn)
    assert result["execution_result"]["state"] == "sent"
    assert list(turn.context.report.dispatched.values()) == ["sent"]
    assert done.behind.calls == []


def test_a_settled_action_is_not_counted_again(done) -> None:
    done.op.orchestrator.flow._record(state_of(done))
    assert done.behind.calls == []


def test_a_follow_up_that_ran_does_not_run_again(done) -> None:
    ran = next(i for i in done.schedule() if i.state == "done")
    state = state_of(done, incoming_event={"id": ran.schedule_id, "kind": "follow_up"})
    done.op.orchestrator.flow._follow_up(state, runtime())
    assert done.behind.calls == []


def test_the_checks_are_not_simply_always_closed(sales) -> None:
    """The counterpart: with work that is really open, each node does call what is behind it."""
    sales.deliver("e1", text=NEED)
    flow = sales.op.orchestrator.flow
    task = sales.tasks()[0]
    with sales.op.db.read() as conn:
        event = repo.get_event(conn, "run-1", "e1")
    state: Any = {
        "trace_metadata": {"trace_id": event.trace_id},
        "current_task": {"task_id": task.task_id, "kind": task.kind, "agent": task.agent},
    }
    real, flow._work = flow._work, Recorder()
    flow._specialist(Agent.CONVERSATION)(state, runtime())
    assert flow._work.calls == ["run_task"]
    real.run_task(task)
    flow._work = Recorder()
    flow._handoff(state, runtime())
    assert flow._work.calls == ["apply_answer"]


def test_the_same_intent_with_other_content_is_not_the_first_action(h) -> None:
    contact = h.contact()

    def ask(claim: str) -> Any:
        parts = (Part.claim(claim),)
        request = OutboundRequest(ActionKind.SEND_MESSAGE, contact.contact_id, "reply:1", parts)
        return h.op.submit("run-1", request)

    first, same, other = ask("dh-c1"), ask("dh-c1"), ask("dh-c4")
    assert (same.duplicate, same.other_content) == (True, False)
    assert (other.duplicate, other.other_content) == (True, True)
    assert first.outbox_id == same.outbox_id == other.outbox_id
    h.op.work()
    assert len(h.mail.sent()) == 1


def test_a_replay_from_every_checkpoint_repeats_nothing(sales) -> None:
    """Every place where a finished sale has ever been, run again from there."""
    for number, text in enumerate(
        (NEED, "Please describe the pilot.", "We accept the pilot on these terms.")
    ):
        sales.write(f"e{number}", text)
        sales.approve_all()
    assert sales.prospect().state == "WON"

    def count() -> list[int]:
        tables = ("outbox", "approvals", "tasks", "pilots", "schedule", "workflow_transitions")
        with sales.op.db.read() as conn:
            return [
                len(sales.mail.sent()),
                len(sales.orders.placed()),
                *(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables),  # noqa: S608
            ]

    before, flow = count(), sales.op.orchestrator.flow
    points = [
        p.config
        for thread_id in flow._checkpoints.threads()
        for p in flow._graph().get_state_history({"configurable": {"thread_id": thread_id}})
        if p.next
    ]
    assert len(points) > 40
    for point in points:
        flow._graph().invoke(None, point, context=Turn(WorkReport(), frozenset(), 30))
    assert count() == before
