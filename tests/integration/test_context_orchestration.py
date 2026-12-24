"""The orchestrator and the assembler together, with scripted agents and a simulated mailbox."""

import json
from typing import Any

import pytest

from fieldline_operator.agents.brain import prompt_for
from fieldline_operator.agents.model import (
    FACT_FIELDS,
    Answer,
    BrainError,
    Job,
    completed,
    needs_help,
)
from fieldline_operator.context.assembler import verify_record
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.workflow import Prospect, Task

TEXT = "Hello, we want to buy help with our backlog, we have a budget and I decide"
QUESTION = "Does a refused release go live?"
UNKNOWN = {"status": "unknown", "value": None, "quote": None, "source": None}


class ScriptedAgents:
    """Valid answers built only from the supplied context. Remembers every job it was given."""

    def __init__(self, *, ask_first: bool = False, claim: str | None = None) -> None:
        self.jobs: list[Job] = []
        self.ask_first = ask_first
        self.claim = claim
        self.on_run: Any = None

    def run(self, job: Job) -> Answer:
        self.jobs.append(job)
        if self.on_run:
            self.on_run(job)
        return Answer(getattr(self, job.kind.value)(job), "rules")

    def read(self, job: Job) -> Any:
        return completed({"intents": ["interested"], "contact_after_days": None, "questions": []})

    def qualify(self, job: Job) -> Any:
        if self.ask_first and not job.help:
            request = {"capability": "technical_assessment", "question": QUESTION, "reason": "fit"}
            return needs_help(request)
        source = job.texts("conversation")[-1]
        values = {
            "main_problem": ("backlog", "backlog"),
            "budget": ("yes", "we have a budget"),
            "authority": ("decides", "I decide"),
            "buying_intent": ("buying", "want to buy"),
            "product_interest": ("delivery-harness", "backlog"),
        }
        facts: dict[str, Any] = dict.fromkeys(FACT_FIELDS, UNKNOWN)
        for name, (value, quote) in values.items():
            facts[name] = {"status": "fact", "value": value, "quote": quote, "source": source.id}
        return completed(
            {
                **facts,
                "technical_requirements": [],
                "missing": [],
                "result": "QUALIFIED",
                "confidence": "high",
                "reasons": ["said so"],
            }
        )

    def assess(self, job: Job) -> Any:
        return completed({"verdict": "shown", "claim_ids": ["dh-c4"], "limitations": []})

    approval: str | None = None

    def solve(self, job: Job) -> Any:
        product = next(
            json.loads(i.content) for i in job.texts("products") if i.id == "delivery-harness"
        )
        return completed(
            {
                "fits": True,
                "problem": "backlog",
                "product_id": product["id"],
                "product_approval": self.approval or product["approval_status"],
                "capabilities": [],
                "claim_ids": [i.id for i in job.texts("claims")],
                "evidence": [],
                "deliverables": product["deliverables"],
                "limitations": product["limitations"],
                "unresolved": [],
                "claims_needing_approval": product["claims_waiting_for_approval"],
                "pricing_status": "approved",
                "reason": "matches",
            }
        )

    def compose(self, job: Job) -> Any:
        solution = json.loads(job.texts("solution")[0].content)
        claims = [self.claim] if self.claim else solution["claim_ids"]
        parts = [("template", "reply-acknowledgement"), *[("claim", c) for c in claims]]
        parts.append(("product", solution["product_id"]))
        return completed(
            {
                "parts": [{"type": t, "ref": r, "text": ""} for t, r in parts],
                "answered": [],
                "passed_on": [],
            }
        )


def ana(h: Any) -> tuple[Prospect, list[Task]]:
    with h.op.db.read() as conn:
        found = workflow.find_prospect(conn, "run-1", h.contact(name=None).contact_id)
        assert found is not None
        return found, workflow.list_tasks(conn, found.prospect_id)


def notes(h: Any) -> list[str]:
    with h.op.db.read() as conn:
        return [message for _, _, message in repo.list_notifications(conn)]


def test_context_is_assembled_and_recorded_before_every_dispatch(make_harness) -> None:
    agents = ScriptedAgents(ask_first=True)
    h = make_harness(brain=agents)
    seen: list[bool] = []

    def recorded(job: Job) -> None:
        with h.op.db.read() as conn:
            records = workflow.contexts_of(conn, job.task_id)
        seen.append(records[-1].context_id == job.context.context_id and verify_record(records[-1]))

    agents.on_run = recorded
    h.deliver("evt-1", text=TEXT)
    h.op.work()
    assert [j.kind for j in agents.jobs] == [
        "read", "qualify", "assess", "qualify", "solve", "compose",
    ]  # fmt: skip
    assert seen == [True] * 6
    assembled = [json.loads(t.details_json)["context_id"] for t in h.traces("context.assembled")]
    assert assembled == [j.context.context_id for j in agents.jobs]
    answered = [t.reason for t in h.traces("task.answered")]
    assert all("from context ctx_" in reason for reason in answered)


def test_a_helper_gets_the_question_only_and_its_answer_comes_back(make_harness) -> None:
    agents = ScriptedAgents(ask_first=True)
    h = make_harness(brain=agents)
    h.deliver("evt-1", text=TEXT)
    h.op.work()
    _, _, helper, second, *_ = agents.jobs
    assert helper.input == {"question": QUESTION}
    assert "backlog, we have" not in prompt_for(helper)
    assert second.help[0]["status"] == "completed"
    assert second.help[0]["result"]["claim_ids"] == ["dh-c4"]
    assert second.context.of("help")[0].item.trusted is False


def test_a_pending_product_waits_for_the_owner_and_nothing_is_sent(make_harness) -> None:
    h = make_harness(brain=ScriptedAgents())
    h.deliver("evt-1", text=TEXT)
    h.op.work()
    assert h.mail.sent() == []
    prospect, _ = ana(h)
    assert (prospect.state, prospect.offer) == ("AWAITING_APPROVAL", "none")
    with h.op.db.read() as conn:
        (approval,) = repo.pending_approvals(conn)
        preview = h.op.outbox.preview(conn, approval.subject_id)
    assert "Limits:" in preview
    assert "Not shown on a real customer" in preview

    h.op.decide(approval.approval_id, grant=True, by="owner-dev")
    h.op.work()
    assert [m["body"] for m in h.mail.sent()] == [preview]
    assert ana(h)[0].state == "SOLUTION_PROPOSED"


def test_calling_a_pending_product_approved_is_refused(make_harness) -> None:
    agents = ScriptedAgents()
    agents.approval = "approved"
    h = make_harness(brain=agents)
    h.deliver("evt-1", text=TEXT)
    h.op.work()
    prospect, tasks = ana(h)
    assert [(t.kind, t.state) for t in tasks][-1] == ("solve", "failed")
    assert prospect.solution_json is None
    assert h.mail.sent() == []
    assert any("approval status is wrong" in n for n in notes(h))


def test_an_unapproved_claim_is_stopped_before_and_behind_the_check(make_harness) -> None:
    h = make_harness(brain=ScriptedAgents(claim="dh-c2"))
    h.deliver("evt-1", text=TEXT)
    h.op.work()
    assert ana(h)[1][-1].state == "failed"

    h.op.orchestrator._check = lambda *_: []  # even without the check, P1 policy refuses it
    h.deliver("evt-2", text=TEXT)
    h.op.work()
    with h.op.db.read() as conn:
        items = repo.outbox_in_state(conn, "cancelled")
    assert [i.last_reason for i in items] == ["claim 'dh-c2' may not be used"]
    assert h.mail.sent() == []


def test_no_agent_runs_when_its_context_does_not_fit(make_harness) -> None:
    agents = ScriptedAgents()
    h = make_harness(brain=agents)
    h.deliver("evt-1", text="Hello, please read this. " * 2000)
    h.op.work()
    assert agents.jobs == []
    _, (task,) = ana(h)
    assert (task.state, task.attempts) == ("failed", 1)
    assert any("no context: required conversation" in n for n in notes(h))
    assert h.mail.sent() == []


def test_an_agent_is_told_what_was_left_out(make_harness) -> None:
    agents = ScriptedAgents()
    h = make_harness(brain=agents)
    for n in range(4):
        h.deliver(f"evt-{n}", text=f"{TEXT} " + "and we like long stories " * 230)
    h.op.work()
    qualify = [j for j in agents.jobs if j.kind == "qualify"][-1]
    left_out = json.loads(prompt_for(qualify))["left_out"]
    assert left_out == [{"recipe": i.recipe, "id": i.id} for i in qualify.context.dropped]
    assert left_out


def test_an_opt_out_ends_the_work_before_the_next_dispatch(make_harness) -> None:
    agents = ScriptedAgents()
    h = make_harness(brain=agents)
    h.deliver("evt-1", text=TEXT)
    h.deliver("evt-2", text="Please unsubscribe me")
    h.op.work()
    assert agents.jobs == []
    prospect, tasks = ana(h)
    assert prospect.state == "OPTED_OUT"
    assert {t.state for t in tasks} == {"cancelled"}


def test_an_opt_out_while_an_agent_thinks_discards_the_answer(make_harness) -> None:
    agents = ScriptedAgents()
    h = make_harness(brain=agents)

    def leave(job: Job) -> None:
        if job.kind == "compose":
            h.deliver("evt-2", text="Please unsubscribe me")

    agents.on_run = leave
    h.deliver("evt-1", text=TEXT)
    h.op.work()
    prospect, _ = ana(h)
    assert prospect.state == "OPTED_OUT"
    assert h.mail.sent() == []
    assert h.traces("task.answered")[-1].result == "discarded"


def test_a_crash_after_assembly_builds_a_fresh_record_after_restart(make_harness) -> None:
    agents = ScriptedAgents()
    h = make_harness(brain=agents)

    def crash(job: Job) -> None:
        raise KeyboardInterrupt  # not an agent error: it ends the whole loop

    agents.on_run = crash
    h.deliver("evt-1", text=TEXT)
    with pytest.raises(KeyboardInterrupt):
        h.op.work()
    agents.on_run = None
    h.restart()
    h.op.work()
    prospect, tasks = ana(h)
    with h.op.db.read() as conn:
        records = workflow.contexts_of(conn, tasks[0].task_id)
    assert [r.attempt for r in records] == [1, 2]
    assert all(verify_record(r) for r in records)
    assert records[0].context_id != records[1].context_id
    assert prospect.state == "AWAITING_APPROVAL"
    assert [t.kind for t in tasks] == ["read", "qualify", "solve", "compose"]


def test_an_assembler_error_costs_a_task_not_the_operator(make_harness, monkeypatch) -> None:
    h = make_harness(brain=ScriptedAgents())

    def broken(*_: Any) -> None:
        raise RuntimeError("bug in a reader")

    monkeypatch.setattr(h.op.context, "message", broken)
    h.deliver("evt-1", text=TEXT)
    report = h.op.work()
    assert report.finished
    assert ana(h)[1][0].state == "failed"
    assert h.mail.sent() == []


def test_when_no_agent_can_answer_the_owner_is_told(make_harness) -> None:
    class Silent:
        def run(self, job: Job) -> Answer:
            raise BrainError("nobody can answer")

    h = make_harness(brain=Silent())
    h.deliver("evt-1", text=TEXT)
    h.op.work()
    assert ana(h)[1][0].state == "failed"
    assert any("conversation agent could not read" in n for n in notes(h))
    assert h.mail.sent() == []
