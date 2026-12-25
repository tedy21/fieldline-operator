"""The real adapter, gateway and agents together, over a fake transport. No request leaves this
machine and no model is called: local rules write the text, the test says how it ended."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from fieldline_evals.market import MockedModel
from fieldline_operator.adapters.openrouter import OpenRouterModel
from fieldline_operator.adapters.sandbox.model import ScriptedModel
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.config import Settings
from fieldline_operator.context.tokens import ModelLimits
from fieldline_operator.gateway.gateway import GatewayConfig
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.spend import WeeklyAllowance
from fieldline_operator.ports.model import ModelRequest, ModelResponse

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month."
)
QUESTION = "Can you prove that the same event is never handled twice?"
MODEL = "vendor/model"
CONFIGURED = Settings.from_env(
    {
        "FIELDLINE_MODELS_ENABLED": "true",
        "FIELDLINE_MODEL": MODEL,
        "FIELDLINE_MODEL_PRICE": "0.10/0.50",
        "OPENROUTER_API_KEY": "sk-synthetic-test-key",
    }
)
LEFT_OUT = object()


class Provider:
    """`ends(attempt)` says how the answer to one task ended, at its first, second... attempt."""

    def __init__(self, folder: Path, ends: Callable[[int], Any], call_max: str) -> None:
        self._good = MockedModel(RuleBrain())
        self._ends = ends
        self._seen: dict[str, int] = {}
        self.asked: list[dict[str, Any]] = []
        self.model = OpenRouterModel(
            CONFIGURED.model_url, CONFIGURED.model_key, prices=CONFIGURED.gateway.prices,
            allowance=WeeklyAllowance(folder / "spend.db", Decimal(3), lambda: datetime.now(UTC)),
            call_max_usd=Decimal(call_max), transport=httpx.MockTransport(self._handle),
        )  # fmt: skip

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/key"):
            return httpx.Response(200, json={"data": {"usage_weekly": 0, "limit_remaining": 3}})
        sent = json.loads(request.content)
        self.asked.append(sent)
        system, prompt = (m["content"] for m in sent["messages"])
        good = self._good.complete(ModelRequest(MODEL, system, prompt, sent["max_tokens"]), 1)
        data = json.loads(prompt)
        same = json.dumps([data["task"], data["input"]])
        self._seen[same] = self._seen.get(same, 0) + 1
        end = self._ends(self._seen[same])
        value = json.loads(good.text)
        if end != "stop" and "questions" in value.get("result", {}):
            value["result"]["questions"] = []  # it still parses, and has lost what was asked
        choice = {"message": {"content": json.dumps(value)}}
        if end is not LEFT_OUT:
            choice["finish_reason"] = end
        usage = {"prompt_tokens": 100, "completion_tokens": 50, "cost": 0.0001}
        return httpx.Response(200, json={"choices": [choice], "usage": usage})


@pytest.fixture
def sell(make_harness, sales_settings: Settings, tmp_path: Path):
    def start(
        ends: Callable[[int], Any], *, review: str = "unclear_only", call_max: str = "0.01",
        **gateway: Any,
    ) -> tuple[Any, Provider]:  # fmt: skip
        provider = Provider(tmp_path, ends, call_max)
        using = replace(
            sales_settings, gateway=replace(CONFIGURED.gateway, **gateway), reply_review=review
        )
        return make_harness(using=using, provider=provider.model), provider

    return start


def _deciders(h: Any) -> set[str]:
    return {t.reason.split(",")[0].removeprefix("decided by ") for t in h.traces("task.answered")}


def test_a_normal_end_is_used(sell) -> None:
    h, _ = sell(lambda attempt: "stop")
    h.write("evt-1", NEED)
    assert _deciders(h) == {f"model:{MODEL}"}
    assert not h.traces("model.unfinished")


@pytest.mark.parametrize(
    "end", [LEFT_OUT, None, "", "length", "content_filter", "tool_calls", "error", "something-new"]
)
def test_any_other_end_is_never_accepted_and_the_person_gets_a_reply(sell, end: Any) -> None:
    h, provider = sell(lambda attempt: end)
    h.write("evt-1", NEED)
    h.write("evt-2", QUESTION)
    assert _deciders(h) == {"rules"}
    assert len(h.mail.sent()) == 2
    assert h.traces("model.unfinished")
    assert Decimal(h.op.status()["budget"]["committed_usd"]) >= Decimal("0.0001") * len(
        provider.asked
    )


def test_with_every_reply_reviewed_nothing_leaves_and_the_owner_has_it(sell) -> None:
    """The setting for a real run. A cut-off answer may not open a way around the approval."""
    h, _ = sell(lambda attempt: "length", review="every_reply")
    h.write("evt-1", NEED)
    assert h.mail.sent() == []
    with h.op.db.read() as conn:
        assert len(repo.pending_approvals(conn)) == 1
    assert not h.op.beat().repaired  # it waits for the owner, so nobody is forgotten


def test_a_cut_off_answer_gets_more_room_inside_the_same_limits(sell) -> None:
    h, provider = sell(lambda attempt: "length" if attempt == 1 else "stop")
    h.write("evt-1", NEED)
    assert _deciders(h) == {f"model:{MODEL}"}
    first, second = provider.asked[:2]
    assert second["max_tokens"] == 2 * first["max_tokens"]
    assert "previous_attempt" in json.loads(second["messages"][1]["content"])
    planned = [t for t in h.traces("context.assembled") if t.reason]
    assert json.loads(planned[1].details_json)["reserved_output_tokens"] == second["max_tokens"]


def test_more_room_never_passes_the_limit_of_one_call(sell) -> None:
    """The first call just fits. The larger one does not, so it is never sent."""
    price = CONFIGURED.gateway.prices[MODEL]

    def most(asked: dict[str, Any]) -> int:
        size = sum(len(m["content"].encode()) for m in asked["messages"]) + 64
        return price.cost(size, asked["max_tokens"])

    def cut_off(attempt: int) -> str:
        if len(provider.asked) == 1:
            provider.model._call_max = most(provider.asked[0]) + 10
        return "length"

    h, provider = sell(cut_off)
    h.write("evt-1", NEED)
    usual = provider.asked[0]["max_tokens"]
    assert all(most(a) <= provider.model._call_max for a in provider.asked)
    assert 2 * usual not in [a["max_tokens"] for a in provider.asked]
    assert _deciders(h) == {"rules"}
    assert len(h.mail.sent()) == 1


def test_more_room_is_not_taken_from_what_the_agent_has_to_read(sell) -> None:
    """A small window: the usual limit stays, and the rules answer in the end."""
    window = {MODEL: ModelLimits(context_window=12_500)}
    h, provider = sell(lambda attempt: "length", limits=window)
    h.write("evt-1", NEED)
    reads = [a for a in provider.asked if json.loads(a["messages"][1]["content"])["task"] == "read"]
    assert len({a["max_tokens"] for a in reads}) == 1
    assert _deciders(h) == {"rules"}
    assert len(h.mail.sent()) == 1


def test_the_total_budget_also_holds_for_retries(sell) -> None:
    h, _ = sell(lambda attempt: "length", budget_usd=Decimal("0.003"))
    h.write("evt-1", NEED)
    assert Decimal(h.op.status()["budget"]["committed_usd"]) <= Decimal("0.003")
    assert "rules" in _deciders(h)
    assert len(h.mail.sent()) == 1


def test_an_adapter_that_forgets_the_reason_is_refused(make_harness, sales_settings) -> None:
    """`from_env` is the only way to a paid provider, and it always demands the reason."""
    assert Settings.from_env({}).gateway.finish_reason_required
    assert not GatewayConfig().finish_reason_required  # scripted models of tests and evals
    good = MockedModel(RuleBrain())

    def silent(request: ModelRequest) -> ModelResponse:
        return replace(good.complete(request, 1), finish_reason=None)

    using = replace(sales_settings, gateway=CONFIGURED.gateway)
    h = make_harness(using=using, provider=ScriptedModel(silent))
    h.write("evt-1", NEED)
    assert _deciders(h) == {"rules"}
