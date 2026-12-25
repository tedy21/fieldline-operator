"""A model call that succeeds can still bring no answer. It counts as a failure: tried again with
something changed, then the rules, then the owner. And nobody who wrote last is forgotten."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from fieldline_evals.market import MockedModel
from fieldline_operator.adapters.sandbox.model import ScriptedModel
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.common import iso
from fieldline_operator.config import Settings
from fieldline_operator.gateway.gateway import GatewayConfig, ModelPrice
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.ports.model import ModelRequest, ModelResponse

SESSION = "run-1"
NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month."
)
QUESTION = "Can you prove that the same event is never handled twice?"
Change = Callable[[ModelRequest, ModelResponse, int], ModelResponse]


class Changed:
    """Good answers, except where `change` spoils one. It gets the number of the attempt."""

    def __init__(self, change: Change) -> None:
        self._good = MockedModel(RuleBrain())
        self._change = change
        self.requests: dict[str, list[ModelRequest]] = {}

    def __call__(self, request: ModelRequest) -> ModelResponse:
        data = json.loads(request.prompt)
        same = json.dumps([data["task"], data["input"], data["context"]])
        self.requests.setdefault(same, []).append(request)
        good = replace(self._good.complete(request, 1), finish_reason="end_turn")
        return self._change(request, good, len(self.requests[same]))

    def of(self, task: str) -> list[list[ModelRequest]]:
        return [r for key, r in self.requests.items() if json.loads(key)[0] == task]


@pytest.fixture
def sell(make_harness, sales_settings: Settings) -> Callable[[Change], tuple[Any, Changed]]:
    def start(change: Change) -> tuple[Any, Changed]:
        gateway = GatewayConfig(
            enabled=True,
            models=dict.fromkeys(("qualification", "product", "conversation"), "mocked"),
            prices={"mocked": ModelPrice(Decimal(3), Decimal(15))},
        )
        model = Changed(change)
        using = replace(sales_settings, gateway=gateway)
        return make_harness(using=using, provider=ScriptedModel(model)), model

    return start


def _without_questions(response: ModelResponse) -> ModelResponse:
    """Cut off inside the list of questions and closed again: valid JSON that asks nothing."""
    value = json.loads(response.text)
    if value["status"] == "completed" and "questions" in value["result"]:
        value["result"]["questions"] = []
    return replace(response, text=json.dumps(value))


def _deciders(h: Any) -> set[str]:
    return {t.reason.split(",")[0].removeprefix("decided by ") for t in h.traces("task.answered")}


@pytest.mark.parametrize("finish", ["max_tokens", "length", "MAX_TOKENS"])
@pytest.mark.parametrize("closed", [True, False], ids=["valid JSON", "broken JSON"])
def test_a_cut_off_answer_is_tried_again_with_more_room(sell, finish: str, closed: bool) -> None:
    def cut_once(request: ModelRequest, good: ModelResponse, attempt: int) -> ModelResponse:
        if attempt > 1:
            return good
        short = _without_questions(good) if closed else replace(good, text=good.text[:-20])
        return replace(short, finish_reason=finish)

    h, model = sell(cut_once)
    h.write("evt-1", NEED)
    before = len(h.mail.sent())
    h.write("evt-2", QUESTION)
    assert len(h.mail.sent()) == before + 1  # the question was not lost
    assert _deciders(h) == {"model:mocked"}
    assert {t.reason for t in h.traces("task.retry")} == {"the answer was cut off"}
    for first, second in model.of("read"):
        assert second.max_output_tokens == 2 * first.max_output_tokens
        assert json.loads(second.prompt)["previous_attempt"]["problem"] == "the answer was cut off"


@pytest.mark.parametrize(
    "finish", ["max_tokens", "refusal", "tool_use", "content_filter", "SAFETY"]
)
def test_a_model_that_never_finishes_leaves_the_work_to_the_rules(sell, finish: str) -> None:
    h, _ = sell(lambda request, good, attempt: replace(good, finish_reason=finish))
    h.write("evt-1", NEED)
    h.write("evt-2", QUESTION)
    assert _deciders(h) == {"rules"}
    assert len(h.mail.sent()) == 2
    assert Decimal(h.op.status()["budget"]["committed_usd"]) > 0  # it was charged all the same


@pytest.mark.parametrize("finish", ["end_turn", "stop", "STOP", None])
def test_a_normal_or_unreported_finish_is_accepted(sell, finish: str | None) -> None:
    h, _ = sell(lambda request, good, attempt: replace(good, finish_reason=finish))
    h.write("evt-1", NEED)
    assert _deciders(h) == {"model:mocked"}
    assert h.traces("task.retry") == []


def test_a_refused_answer_comes_back_with_what_was_wrong(sell) -> None:
    def incomplete_once(request: ModelRequest, good: ModelResponse, attempt: int) -> ModelResponse:
        value = json.loads(good.text)
        if attempt == 1 and json.loads(request.prompt)["task"] == "read":
            del value["result"]["questions"]
        return replace(good, text=json.dumps(value))

    h, model = sell(incomplete_once)
    h.write("evt-1", NEED)
    assert _deciders(h) == {"model:mocked"}
    (first, second), *_ = model.of("read")
    assert "previous_attempt" not in json.loads(first.prompt)
    told = json.loads(second.prompt)["previous_attempt"]
    # It can quote an answer, so it travels as data and never as an instruction.
    assert told == {"problem": "invalid answer: $.result fails required: questions",
                    "trusted": False}  # fmt: skip
    assert "fails required" not in second.system
    assert second.max_output_tokens == first.max_output_tokens


def test_an_interruption_is_not_blamed_on_the_agent(sell) -> None:
    h, model = sell(lambda request, good, attempt: good)
    h.deliver("evt-1", text=NEED)
    with h.op.db.transaction() as conn:
        conn.execute("UPDATE tasks SET state = 'running', attempts = 1")
    h.op.beat()
    h.op.work()
    assert all("previous_attempt" not in json.loads(r[0].prompt) for r in model.of("read"))


# ---------------------------------------------------------------- nobody is forgotten


def _late(h: Any, event_id: str, text: str) -> None:
    """Said an hour before the newest message, and arrives after it."""
    said = iso(h.clock.now() - timedelta(hours=1))
    payload = {"from_address": "ana@acme.sim.test", "text": text}
    h.op.deliver(IncomingEvent(SESSION, event_id, "message.received", payload, said))
    h.op.work()


def _write_now(h: Any, event_id: str, text: str) -> None:
    payload = {"from_address": "ana@acme.sim.test", "text": text}
    h.op.deliver(IncomingEvent(SESSION, event_id, "message.received", payload, iso(h.clock.now())))
    h.op.work()


def test_a_late_question_that_no_reply_takes_up_reaches_the_owner(sales) -> None:
    _write_now(sales, "evt-1", NEED)
    sales.clock.advance(days=1)
    _write_now(sales, "evt-3", "We went with another vendor.")
    assert sales.prospect().state == "LOST"
    _late(sales, "evt-2", QUESTION)
    assert sales.notes()[-1] == "a late message asks 1 question(s), and the sale is LOST"
    _late(sales, "evt-4", "Hello from the team.")
    assert sales.traces("message.no_reply_needed")
    assert not sales.op.beat().repaired


def test_a_message_that_led_to_nothing_is_read_again(sales, monkeypatch) -> None:
    """The safety net under faults that we do not know of: here, a reading without any effect."""
    workflow = sales.op.sales
    with monkeypatch.context() as broken:
        broken.setitem(workflow._apply, "read", lambda *args: None)
        sales.write("evt-1", NEED)
    assert sales.mail.sent() == []
    assert sales.op.heartbeat.look().state == "unhealthy"
    assert sales.op.beat().repaired == {"messages": 1}
    sales.op.work()
    assert len(sales.mail.sent()) == 1
    assert not sales.op.beat().repaired


def test_a_message_that_leads_to_nothing_twice_goes_to_the_owner_once(sales, monkeypatch) -> None:
    monkeypatch.setitem(sales.op.sales._apply, "read", lambda *args: None)
    sales.write("evt-1", NEED)
    for _ in range(4):
        sales.op.beat()
        sales.op.work()
    told = "a message was read twice and led to nothing: please answer it yourself"
    assert sales.notes().count(told) == 1
    assert [t.kind for t in sales.tasks()] == ["read", "read"]


def test_a_stopped_operator_reopens_nothing(sales, monkeypatch) -> None:
    monkeypatch.setitem(sales.op.sales._apply, "read", lambda *args: None)
    sales.write("evt-1", NEED)
    sales.op.stop(by="owner-dev", reason="test")
    assert sales.op.beat().repaired == {}
    assert len(sales.tasks()) == 1


@pytest.mark.parametrize("table", ["address_blocks", "opt_outs"])
def test_nobody_who_may_not_be_written_to_is_reopened(sales, monkeypatch, table: str) -> None:
    """A block or an opt-out can come from the restriction log, without a hold on the contact."""
    monkeypatch.setitem(sales.op.sales._apply, "read", lambda *args: None)
    sales.write("evt-1", NEED)
    assert sales.op.heartbeat.look().found["unanswered_messages"]
    contact = sales.contact()
    now = iso(sales.clock.now())
    with sales.op.db.transaction() as conn:
        if table == "opt_outs":
            repo.insert_opt_out(
                conn, address_hash=contact.address_hash, event_id=None, reason="test", at=now
            )
        else:
            repo.insert_block(conn, contact.address_hash, "ref-1", "from the log", now)
    assert not sales.op.heartbeat.look().found["unanswered_messages"]
    assert "messages" not in sales.op.beat().repaired
    assert len(sales.tasks()) == 1


def test_what_the_owner_denied_is_not_written_again_by_the_heartbeat(
    make_harness, sales_settings: Settings
) -> None:
    h = make_harness(using=replace(sales_settings, reply_review="every_reply"))
    h.write("evt-1", NEED)
    h.op.beat()
    assert h.approve_all(grant=False) == 1
    tasks = len(h.tasks())
    assert "messages" not in h.op.beat().repaired
    h.op.work()
    assert len(h.tasks()) == tasks
    assert h.mail.sent() == []
