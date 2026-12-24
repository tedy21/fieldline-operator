"""Work memory is used, not only kept: agents get it, and the owner hears about a pattern."""

import json
from typing import Any

from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.agents.model import Answer, Job, TaskKind, completed
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.memory import worklog
from fieldline_operator.memory.service import Scope
from simhours import event_args, start_args

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)


class Watching(RuleBrain):
    """The real rules. Keeps every job, and answers badly to one kind while `bad` is set."""

    def __init__(self, bad: TaskKind | None = None) -> None:
        self.bad = bad
        self.jobs: list[Job] = []

    def run(self, job: Job) -> Answer:
        self.jobs.append(job)
        if job.kind == self.bad:
            return Answer(completed({"secret": "Zanzibar"}), "test")
        return super().run(job)


def _supplied(job: Job, recipe: str) -> list[str]:
    return [i.item.content for i in job.context.items if i.recipe == recipe]


def test_a_failure_is_remembered_and_given_to_the_next_agent(make_harness, sales_settings) -> None:
    brain = Watching(bad=TaskKind.QUALIFY)
    h = make_harness(using=sales_settings, brain=brain)
    h.write("evt-1", NEED)
    h.restart()  # it is stored, not kept in the process
    brain.bad = None
    h.write("evt-2", NEED, address="bo@bolt.sim.test")

    job = next(j for j in reversed(brain.jobs) if j.kind == TaskKind.QUALIFY)
    (note,) = _supplied(job, "work")
    found = json.loads(note)
    assert (found["task"], found["failed"]) == ("qualify", 1)
    # What went wrong travels between prospects. What was written does not.
    assert "Zanzibar" not in note
    assert "ana" not in note.lower()
    others = [j for j in brain.jobs if j.kind == TaskKind.READ]
    assert all(_supplied(j, "work") == [] for j in others)


def test_the_owner_hears_about_a_pattern_once(make_harness, sales_settings) -> None:
    h = make_harness(using=sales_settings, brain=Watching(bad=TaskKind.QUALIFY))
    for number in range(4):
        h.write(f"evt-{number}", NEED, address=f"p{number}@acme.sim.test")
    told = [n for n in h.notes() if "have failed for good" in n]
    assert told == ["3 qualify tasks have failed for good"]


def test_repeated_failures_change_no_rule_and_no_registry_entry(
    make_harness, sales_settings
) -> None:
    h = make_harness(using=sales_settings, brain=Watching(bad=TaskKind.QUALIFY))

    def registry() -> Any:
        with h.op.db.read() as conn:
            catalog = h.op.registry.catalog(conn)
            return [catalog.all(k) for k in ("claim", "price", "template", "product")]

    before = registry()
    for number in range(4):
        h.write(f"evt-{number}", NEED, address=f"p{number}@acme.sim.test")
    assert registry() == before
    with h.op.db.read() as conn:
        entries = h.op.memory.current(conn, Scope.WORK, worklog.subject("qualify"))
    assert len(entries) == 1  # replaced, not piled up


def test_the_brief_of_a_run_reaches_its_agents_and_no_later_run(
    make_harness, sales_settings
) -> None:
    brain = Watching()
    h = make_harness(using=sales_settings, brain=brain)
    endpoint = OperatorEndpoint(h.op)
    for run, word, address in (("run-8", "Zanzibar", "ana"), ("run-9", "Reykjavik", "bo")):
        endpoint.call("start_session", start_args(run, brief=f"Teams in {word}."))
        event = event_args("evt-1", from_address=f"{address}@acme.sim.test", text=NEED)
        endpoint.call("deliver", event)
        h.op.work()
        h.op.end_run(by="owner-dev")
    for job in brain.jobs:
        if job.kind == TaskKind.QUALIFY:
            brief = " ".join(_supplied(job, "brief"))
            own, other = ("Zanzibar", "Reykjavik")
            if job.session_id == "run-9":
                own, other = other, own
            assert own in brief
            assert other not in brief
