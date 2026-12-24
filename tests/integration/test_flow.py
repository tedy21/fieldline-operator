"""The sales graph: what it routes, where it pauses, and what it can never do."""

import json
import sqlite3
from typing import Any

import pytest
from langgraph.types import Command
from langsmith.utils import tracing_is_enabled

from fieldline_operator.adapters import cli
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.agents.model import Answer, Job, TaskKind, completed
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.executor.flow import SPECIALISTS, WORK_NODES, Turn, WorkReport, _config
from fieldline_operator.persistence import repositories as repo
from simhours import event_args, start_args, stop_args

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
OWNER = "owner-dev"


def path(h: Any, event_id: str) -> list[str]:
    """The nodes that this event went through."""
    with h.op.db.read() as conn:
        event = repo.get_event(conn, "run-1", event_id)
    return [node for _, node in h.op.orchestrator.flow.history(event.trace_id)]


def threads(h: Any) -> list[str]:
    with sqlite3.connect(h.settings.home / "graph.db") as conn:
        return [r[0] for r in conn.execute("SELECT DISTINCT thread_id FROM checkpoints")]


def thread_of(h: Any, event_id: str) -> str:
    with h.op.db.read() as conn:
        event = repo.get_event(conn, "run-1", event_id)
    return f"run-1/{h.prospect().prospect_id}/{event.trace_id}"


def rows(h: Any, sql: str) -> list[tuple[Any, ...]]:
    with h.op.db.read() as conn:
        return [tuple(r) for r in conn.execute(sql)]


@pytest.fixture
def paused(sales) -> Any:
    """A pilot offer that waits for the owner."""
    sales.write("evt-1", NEED)
    sales.write("evt-2", "Please describe the pilot.")
    assert sales.prospect().state == "AWAITING_APPROVAL"
    return sales


# ---------------------------------------------------------------- shape and routing


def test_the_lead_is_the_only_router_and_the_only_way_to_the_outbox(sales) -> None:
    graph = sales.op.orchestrator.flow.build().compile().get_graph()
    assert {"lead", *WORK_NODES} == set(graph.nodes) - {"__start__", "__end__"}
    edges = {(e.source, e.target) for e in graph.edges}
    assert {t for s, t in edges if s == "lead"} == {*WORK_NODES, "__end__"}
    assert all((node, "lead") in edges for node in WORK_NODES)
    assert len(edges) == 1 + len(WORK_NODES) * 2 + 1  # no specialist leads to another one


def test_a_first_message_passes_all_three_specialists(sales) -> None:
    sales.write("evt-1", NEED)
    steps = path(sales, "evt-1")
    assert [s for s in steps if s in SPECIALISTS] == [
        "conversation",  # reads
        "qualification",  # asks the product agent whether the need is covered
        "product",
        "qualification",
        "product",  # recommends
        "conversation",  # writes
    ]
    assert steps[-3:] == ["policy", "outbox", "record"]
    assert len(sales.mail.sent()) == 1


def test_a_refusal_needs_one_specialist_only(sales) -> None:
    sales.write("evt-1", NEED)
    sales.write("evt-2", "Thank you, but we have decided against it.")
    assert path(sales, "evt-2") == ["conversation", "handoff"]


def test_an_event_without_work_starts_no_thread(sales) -> None:
    sales.deliver("evt-1", "weather.changed")
    sales.op.work()
    assert not (sales.settings.home / "graph.db").exists()


def test_a_repeated_event_starts_no_second_thread(sales) -> None:
    sales.write("evt-1", NEED)
    before = (threads(sales), path(sales, "evt-1"))
    sales.write("evt-1", NEED)
    assert (threads(sales), path(sales, "evt-1")) == before


def test_a_follow_up_is_its_own_thread_and_waits_for_simulated_time(sales) -> None:
    sales.write("evt-1", NEED)
    assert len(threads(sales)) == 1
    sales.clock.advance(days=2, hours=23)
    sales.op.work()
    assert len(threads(sales)) == 1
    sales.clock.advance(hours=2)
    sales.op.work()
    (new,) = [t for t in threads(sales) if t != thread_of(sales, "evt-1")]
    steps = [n for _, n in sales.op.orchestrator.flow.history(new.rsplit("/", 1)[1])]
    assert steps == ["follow_up", "conversation", "policy", "outbox", "record"]
    _, state = sales.op.orchestrator.flow.place(new)
    assert state["virtual_now"].startswith("2027-01-07")


# ---------------------------------------------------------------- specialists and context


def test_each_specialist_gets_its_context_from_the_assembler(make_harness, sales_settings) -> None:
    jobs: list[Job] = []

    class Watching(RuleBrain):
        def run(self, job: Job) -> Answer:
            jobs.append(job)
            return super().run(job)

    h = make_harness(using=sales_settings, brain=Watching())
    h.write("evt-1", NEED)
    assert {j.agent for j in jobs} == set(SPECIALISTS)
    stored = {r[0] for r in rows(h, "SELECT context_id FROM task_contexts")}
    assert {j.context.context_id for j in jobs} == stored
    _, state = h.op.orchestrator.flow.place(thread_of(h, "evt-1"))
    assert state["assembled_context"] == {"context_id": jobs[-1].context.context_id}
    assert state["qualification_result"]["result"] == "QUALIFIED"
    assert state["product_result"]["product_id"] == "delivery-harness"
    assert "template" in state["conversation_result"]["parts"]


def test_a_failing_specialist_is_tried_three_times_and_then_handed_to_a_person(
    make_harness, sales_settings
) -> None:
    class Bad(RuleBrain):
        def run(self, job: Job) -> Answer:
            if job.kind == TaskKind.QUALIFY:
                return Answer(completed({"secret": "Zanzibar"}), "test")
            return super().run(job)

    h = make_harness(using=sales_settings, brain=Bad())
    h.write("evt-1", NEED)
    assert path(h, "evt-1").count("qualification") == 3
    _, state = h.op.orchestrator.flow.place(thread_of(h, "evt-1"))
    assert state["errors"] == ["qualify: invalid answer"] * 3
    assert h.mail.sent() == []


def test_a_checkpoint_holds_no_words_no_address_and_no_secret(paused) -> None:
    home = paused.settings.home
    blob = b"".join(p.read_bytes() for p in home.glob("graph.db*"))
    assert paused.prospect().prospect_id.encode() in blob
    for private in ("acme", "Ana", "backlog", "describe the pilot", "Bearer", "whsec_"):
        assert private.encode() not in blob, private


def test_the_graph_reports_to_nobody_even_if_the_environment_asks(
    make_harness, sales_settings, monkeypatch
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    seen = []

    class Looking(RuleBrain):
        def run(self, job: Job) -> Answer:
            seen.append(tracing_is_enabled())
            return super().run(job)

    make_harness(using=sales_settings, brain=Looking()).write("evt-1", NEED)
    assert seen
    assert not any(seen)


# ---------------------------------------------------------------- policy


def test_a_denied_action_is_neither_sent_nor_offered_for_approval(
    make_harness, sales_settings
) -> None:
    unproven = {"type": "claim", "ref": "dh-c5", "text": ""}

    class Overclaiming(RuleBrain):
        def run(self, job: Job) -> Answer:
            answer = super().run(job)
            if job.kind == TaskKind.COMPOSE:
                answer.value["result"]["parts"].append(unproven)
            return answer

    h = make_harness(using=sales_settings, brain=Overclaiming())
    h.op.orchestrator._check = lambda *_: []  # policy alone has to hold
    h.write("evt-1", NEED)
    steps = path(h, "evt-1")
    assert "policy" in steps
    assert not {"approval", "outbox"} & set(steps)
    _, state = h.op.orchestrator.flow.place(thread_of(h, "evt-1"))
    assert state["policy_decision"]["decision"] == "DENY"
    assert rows(h, "SELECT COUNT(*) FROM approvals WHERE subject_kind = 'outbox'") == [(0,)]
    assert h.mail.sent() == []

    # Forge the state: "policy allowed it, go to the outbox".
    flow = h.op.orchestrator.flow
    (outbox_id,) = rows(h, "SELECT outbox_id FROM outbox")[0]
    config = _config(thread_of(h, "evt-1"))
    forged = {
        "policy_decision": {"decision": "ALLOW"},
        "approval_status": "granted",
        "next_step": "outbox",
        "pending_action": {"outbox_id": outbox_id, "kind": "message.send"},
    }
    flow._graph().update_state(config, forged, as_node="lead")
    assert flow.place(thread_of(h, "evt-1"))[0] == ("outbox",)
    flow._graph().invoke(None, config, context=Turn(WorkReport(), frozenset(), 10))
    assert h.mail.sent() == []
    assert rows(h, "SELECT state FROM outbox") == [("cancelled",)]


# ---------------------------------------------------------------- the owner's approval


def test_the_graph_pauses_and_goes_on_after_a_restart(paused) -> None:
    thread = thread_of(paused, "evt-2")
    assert paused.op.orchestrator.flow.place(thread)[0] == ("approval",)
    sent = len(paused.mail.sent())
    paused.restart()
    paused.op.work()
    assert paused.op.orchestrator.flow.place(thread)[0] == ("approval",)
    assert len(paused.mail.sent()) == sent
    assert paused.approve_all() == 1
    assert path(paused, "evt-2")[-3:] == ["approval", "outbox", "record"]
    assert len(paused.mail.sent()) == sent + 1
    assert rows(paused, "SELECT COUNT(*) FROM approvals WHERE subject_kind = 'outbox'") == [(1,)]


@pytest.mark.parametrize("said", ["granted", True, {"approved": True}])
def test_resuming_the_graph_is_not_an_approval(paused, said: Any) -> None:
    """Whoever can resume the thread still cannot approve: only the stored decision counts."""
    flow, sent = paused.op.orchestrator.flow, len(paused.mail.sent())
    config = _config(thread_of(paused, "evt-2"))
    turn = Turn(WorkReport(), frozenset(), 10)
    for _ in range(3):
        flow._graph().invoke(Command(resume=said), config, context=turn)
    assert flow.place(thread_of(paused, "evt-2"))[0] == ("approval",)
    assert len(paused.mail.sent()) == sent
    assert rows(paused, "SELECT COUNT(*) FROM approvals WHERE subject_kind = 'outbox'") == [(1,)]


def test_a_denial_ends_the_thread_without_a_message(paused) -> None:
    sent = len(paused.mail.sent())
    paused.approve_all(grant=False)
    assert paused.op.orchestrator.flow.place(thread_of(paused, "evt-2"))[0] == ()
    assert "outbox" not in path(paused, "evt-2")
    assert len(paused.mail.sent()) == sent


def test_an_approval_is_void_when_the_price_changed_after_it(paused) -> None:
    sent = len(paused.mail.sent())
    with paused.op.db.read() as conn:
        (waiting,) = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        price = paused.op.registry.catalog(conn).get("price", "dh-pilot")
    paused.op.decide(waiting.approval_id, grant=True, by=OWNER)
    change = paused.op.propose_registry_change("price", {**price, "amount": "999.00"})
    paused.op.decide(change.approval_id, grant=True, by=OWNER)
    paused.op.work()
    assert len(paused.mail.sent()) == sent
    assert (
        "content changed" in rows(paused, "SELECT last_reason FROM outbox ORDER BY seq DESC")[0][0]
    )


def test_a_newer_message_ends_the_older_pause(paused) -> None:
    old = thread_of(paused, "evt-2")
    paused.write("evt-3", "Before that: does it work with Python?")
    assert paused.op.orchestrator.flow.place(old)[0] == ()
    states = rows(
        paused, "SELECT state FROM approvals WHERE subject_kind = 'outbox' ORDER BY rowid"
    )
    assert states[0] == ("cancelled",)


# ---------------------------------------------------------------- stop


def test_a_stop_while_the_graph_runs_lets_nothing_out(make_harness, sales_settings) -> None:
    class Stopping(RuleBrain):
        def run(self, job: Job) -> Answer:
            if job.kind == TaskKind.COMPOSE:
                h.op.stop(by="test", reason="test")
            return super().run(job)

    h = make_harness(using=sales_settings, brain=Stopping())
    h.write("evt-1", NEED)
    assert path(h, "evt-1")[-1] == "conversation"
    assert h.mail.sent() == []
    h.op.resume(by=OWNER, reason="checked")
    h.op.work()
    assert len(h.mail.sent()) == 1


def test_a_final_stop_ends_a_paused_graph_for_good(make_harness, sales_settings) -> None:
    h = make_harness(using=sales_settings)
    call = OperatorEndpoint(h.op).call
    call("start_session", start_args("run-9"))
    for number, text in enumerate((NEED, "Please describe the pilot.")):
        event = event_args(f"evt-{number}", from_address="ana@acme.sim.test", text=text)
        call("deliver", event)
        h.op.work()
    (approval,) = rows(
        h, "SELECT approval_id FROM approvals WHERE state = 'pending' AND subject_kind = 'outbox'"
    )
    paused = [t for t in threads(h) if h.op.orchestrator.flow.place(t)[0] == ("approval",)]
    assert len(paused) == 1
    sent = len(h.mail.sent())
    assert call("stop", stop_args())["open_actions"] == 1
    late = event_args("a-1", "approval.decided", approval_id=approval[0], granted=True)
    call("deliver", late)
    h.restart()
    h.op.resume(by=OWNER, reason="checked")
    h.op.work()
    h.op.beat()
    # Even a direct resume of the old thread finds the action cancelled.
    turn = Turn(WorkReport(), frozenset(), 10)
    h.op.orchestrator.flow._graph().invoke(
        Command(resume="granted"), _config(paused[0]), context=turn
    )
    assert len(h.mail.sent()) == sent
    assert json.loads(json.dumps(turn.report.dispatched)) == {}


# ---------------------------------------------------------------- looking at it


def test_the_owner_can_see_where_a_thread_waits(paused, monkeypatch, capsys) -> None:
    trace_id = thread_of(paused, "evt-2").rsplit("/", 1)[1]
    paused.op.close()
    monkeypatch.setenv("FIELDLINE_HOME", str(paused.settings.home))
    monkeypatch.setenv("FIELDLINE_REGISTRY", str(paused.settings.registry_dir))
    assert cli.main(["graph", trace_id]) == 0
    shown = capsys.readouterr().out.splitlines()
    assert shown[0].endswith(trace_id)
    assert shown[-2:] == ["    approval", "next: approval"]
    paused.restart()


def test_the_documented_drawing_is_the_graph_that_runs(sales, repo_root) -> None:
    text = (repo_root / "docs" / "decisions" / "0006-langgraph.md").read_text(encoding="utf-8")
    drawn = text.split("```mermaid\n")[1].split("```")[0]
    assert drawn.strip() == sales.op.orchestrator.flow.diagram().strip()
