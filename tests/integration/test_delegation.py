"""Agents help each other only through the orchestrator, within limits that always end."""

import json
from typing import Any

import pytest

from fieldline_operator.agents.model import Agent, Answer, Job, TaskKind, completed, needs_help
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.executor import tasks as limits
from fieldline_operator.executor.tasks import TaskLimitError
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence import workflow

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month."
)


def ask(capability: str = "technical_assessment", question: str = "Is it shown?") -> Any:
    return needs_help({"capability": capability, "question": question, "reason": "test"})


class Asking(RuleBrain):
    """The real rules, but one kind of task asks for help first, `times` times."""

    def __init__(self, kind: TaskKind, capability: str, times: int, *, vary: bool = False) -> None:
        self.kind, self.capability, self.times, self.vary = kind, capability, times, vary
        self.jobs: list[Job] = []

    def run(self, job: Job) -> Answer:
        self.jobs.append(job)
        seen = sum(j.kind == self.kind for j in self.jobs)
        if job.kind == self.kind and seen <= self.times:
            question = f"Question {seen}?" if self.vary else "Is it shown?"
            return Answer(ask(self.capability, question), "test")
        return super().run(job)


def handoffs(h: Any) -> list[tuple[str, str, str, str]]:
    with h.op.db.read() as conn:
        found = workflow.list_handoffs(conn, h.prospect().prospect_id)
    return [(x.from_agent, x.to_agent, x.type, x.detail) for x in found if x.type != "assigned"]


def test_help_travels_through_the_orchestrator_and_back(make_harness, sales_settings) -> None:
    h = make_harness(using=sales_settings)
    h.write("e1", f"{NEED} A repeated webhook must not be handled twice.")
    delegated = [x for x in handoffs(h) if x[2] in ("delegated", "result") and x[0] != x[1]]
    assert ("qualification", "product", "delegated", "technical_assessment") in delegated
    assert ("product", "qualification", "result", "technical_assessment") in delegated
    helper = next(t for t in h.tasks() if t.parent_task_id)
    parent = next(t for t in h.tasks() if t.task_id == helper.parent_task_id)
    assert (helper.agent, helper.depth, helper.state) == ("product", 1, "done")
    assert (parent.agent, parent.state) == ("qualification", "done")
    assert h.traces("handoff.delegated")
    assert h.traces("handoff.result")


def test_a_chain_of_three_agents_comes_back_in_order(sales) -> None:
    """Conversation asks Product, which asks Qualification what the prospect uses."""
    sales.write("e1", f"{NEED} A repeated webhook must not be handled twice.")
    sales.write("e2", "Would it work for our setup?")
    chain = [x[:3] for x in handoffs(sales) if "delegated" in x[2] or "result" in x[2]]
    start = chain.index(("conversation", "product", "delegated"))
    chain = [c for c in chain[start:] if "orchestrator" not in c]
    assert chain == [
        ("conversation", "product", "delegated"),
        ("product", "qualification", "delegated"),
        ("qualification", "product", "result"),
        ("product", "conversation", "result"),
    ]
    assert max(t.depth for t in sales.tasks()) == 2
    assert {t.state for t in sales.tasks()} == {"done"}


@pytest.mark.parametrize(
    ("kind", "capability", "reason"),
    [
        (TaskKind.QUALIFY, "need_summary", "this agent may not ask for it"),
        (
            TaskKind.SOLVE,
            "technical_assessment",
            "this agent may not ask for it",
        ),
        (TaskKind.QUALIFY, "send_mail", "nobody offers this"),
    ],
)
def test_a_request_outside_the_permissions_is_refused_and_explained(
    make_harness, sales_settings, kind: TaskKind, capability: str, reason: str
) -> None:
    brain = Asking(kind, capability, 1)
    h = make_harness(using=sales_settings, brain=brain)
    h.write("e1", NEED)
    assert [x[3] for x in handoffs(h) if x[2] == "refused"] == [f"{capability}: {reason}"]
    second = [j for j in brain.jobs if j.kind == kind][1]
    assert (second.help[0]["status"], second.help[0]["reason"]) == ("refused", reason)
    assert h.prospect().state == "SOLUTION_PROPOSED"  # the refusal did not end the sale


@pytest.mark.parametrize("vary", [False, True])
def test_an_agent_that_never_stops_asking_is_ended(
    make_harness, sales_settings, vary: bool
) -> None:
    brain = Asking(TaskKind.QUALIFY, "technical_assessment", 10_000, vary=vary)
    h = make_harness(using=sales_settings, brain=brain)
    h.deliver("e1", text=NEED)
    report = h.op.work()
    assert report.finished
    (qualify,) = [t for t in h.tasks() if t.kind == "qualify"]
    assert (qualify.state, qualify.last_error) == ("failed", "keeps asking for help")
    asked = sum(j.kind == TaskKind.QUALIFY for j in brain.jobs)
    assert asked == limits.MAX_HELP_ROUNDS + 2  # the rounds, one refusal, then the end
    helpers = [t for t in h.tasks() if t.parent_task_id]
    assert len(helpers) == (limits.MAX_HELP_ROUNDS if vary else 1)  # a repeat is not run again
    assert any("keeps asking for help" in n for n in h.notes())
    assert h.mail.sent() == []


class TestLimitsOfTheBoard:
    """Straight on the task board: these limits hold whatever the agents' permissions say."""

    EVERYTHING = ("technical_assessment", "need_summary")

    def add(self, h: Any, conn: Any, kind: TaskKind, key: str, parent: Any = None) -> Any:
        task_input = {"question": key} if kind != TaskKind.SOLVE else {}
        ctx = TraceContext(f"trc-{key.split('/')[0]}", "run-1")
        prospect = self.prospect_id
        return h.op.orchestrator._board.add(
            conn, ctx, prospect, kind, task_input, dedup_key=key, parent=parent
        )

    @pytest.fixture
    def h(self, sales) -> Any:
        sales.deliver("e1", text=NEED)
        self.prospect_id = sales.prospect().prospect_id
        return sales

    def refused(self, h: Any, conn: Any, task: Any, capability: str) -> str:
        assert workflow.claim_task(conn, task.task_id, h.op._now())  # only a running task can ask
        h.op.orchestrator._board.delegate(
            conn, task, ask(capability)["requests"], list(self.EVERYTHING)
        )
        again = workflow.get_task(conn, task.task_id)
        return str(json.loads(again.help_json)[-1]["reason"])

    def test_no_agent_can_ask_itself_or_someone_who_waits_for_it(self, h) -> None:
        with h.op.db.transaction() as conn:
            assess = self.add(h, conn, TaskKind.ASSESS, "a")
            assert "circular" in self.refused(h, conn, assess, "technical_assessment")
            need = self.add(h, conn, TaskKind.SUMMARISE_NEED, "a/b", assess)
            assert need.agent == Agent.QUALIFICATION
            assert "circular" in self.refused(h, conn, need, "technical_assessment")

    def test_depth_is_limited(self, h) -> None:
        with h.op.db.transaction() as conn:
            task = self.add(h, conn, TaskKind.SUMMARISE_NEED, "d")
            for level in range(limits.MAX_DEPTH):
                task = self.add(h, conn, TaskKind.SUMMARISE_NEED, f"d/{level}", task)
            assert task.depth == limits.MAX_DEPTH
            assert "too many levels" in self.refused(h, conn, task, "technical_assessment")

    def test_tasks_per_trigger_are_limited(self, h) -> None:
        with h.op.db.transaction() as conn:
            first = self.add(h, conn, TaskKind.SUMMARISE_NEED, "t")
            for number in range(limits.MAX_TASKS_PER_TRIGGER - 1):
                self.add(h, conn, TaskKind.SUMMARISE_NEED, f"t/{number}")
            with pytest.raises(TaskLimitError):
                self.add(h, conn, TaskKind.SUMMARISE_NEED, "t/more")
            assert "too many tasks" in self.refused(h, conn, first, "technical_assessment")

    def test_tasks_per_prospect_are_limited(self, h) -> None:
        with h.op.db.transaction() as conn:
            already = len(workflow.list_tasks(conn, self.prospect_id))
            for made in range(limits.MAX_TASKS_PER_PROSPECT - already):
                self.add(h, conn, TaskKind.SUMMARISE_NEED, f"{made // 5}/{made}")
            with pytest.raises(TaskLimitError):
                self.add(h, conn, TaskKind.SUMMARISE_NEED, "new-trigger/more")

    def test_a_repeated_key_creates_nothing(self, h) -> None:
        with h.op.db.transaction() as conn:
            assert self.add(h, conn, TaskKind.ASSESS, "same") is not None
            assert self.add(h, conn, TaskKind.ASSESS, "same") is None


def test_a_failed_helper_is_reported_and_the_question_goes_to_the_owner(
    make_harness, sales_settings
) -> None:
    class BrokenProduct(RuleBrain):
        def run(self, job: Job) -> Answer:
            if job.kind == TaskKind.ASSESS:
                return Answer(completed({"verdict": "certainly"}), "test")
            return super().run(job)

    h = make_harness(using=sales_settings, brain=BrokenProduct())
    h.write("e1", f"{NEED} Does a refused release go live?")
    helper = next(t for t in h.tasks() if t.parent_task_id)
    assert (helper.state, helper.attempts) == ("failed", 3)
    assert ("product", "conversation", "failure", "technical_assessment") in handoffs(h)
    assert any("no approved answer" in n for n in h.notes())
    assert "I have passed your question to the owner" in h.mail.sent()[0]["body"]
