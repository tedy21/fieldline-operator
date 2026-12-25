"""The provider against a fake transport. No request leaves this machine and no model is called."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from fieldline_operator.adapters.openrouter import OpenRouterModel
from fieldline_operator.config import ConfigError, Settings
from fieldline_operator.gateway.gateway import ModelPrice
from fieldline_operator.persistence.spend import WeeklyAllowance
from fieldline_operator.ports.model import (
    NORMAL_FINISH,
    NOT_REPORTED,
    ModelRequest,
    ModelResponse,
    ProviderRejectedError,
)

KEY = "sk-synthetic-test-key"
ASKED = ModelRequest("vendor/model", "system text", "prompt text", 500)
PRICES = {"vendor/model": ModelPrice(Decimal("0.10"), Decimal("0.50"))}
MOST = PRICES["vendor/model"].cost(len("system textprompt text") + 64, 500)
MONDAY = datetime(2026, 12, 21, tzinfo=UTC)
MODEL = {
    "FIELDLINE_MODELS_ENABLED": "true",
    "FIELDLINE_MODEL": "vendor/model",
    "FIELDLINE_MODEL_PRICE": "0.10/0.50",
    "OPENROUTER_API_KEY": KEY,
}


def body(text: Any = '{"a":1}', finish: Any = "stop", **choice: Any) -> dict[str, Any]:
    """`finish=...` (the Ellipsis) leaves the reason out."""
    reason = {} if finish is ... else {"finish_reason": finish}
    return {
        "choices": [{"message": {"role": "assistant", "content": text}, **reason, **choice}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3, "cost": 0.0025},
    }


def key(used: Any = 0, left: Any = 3, **more: Any) -> dict[str, Any]:
    return {"data": {"usage_weekly": used, "limit_remaining": left, **more}}


class Desk:
    """A provider with its own book, and a record of the calls that a model would have got."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "spend.db"
        self.key: Any = key()
        self.answer: Any = httpx.Response(200, json=body())
        self.now = MONDAY
        self.asked: list[httpx.Request] = []
        self.weekly = Decimal(3)
        self.call_max = Decimal("0.01")

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/key":
            return httpx.Response(200, json=self.key) if isinstance(self.key, dict) else self.key
        self.asked.append(request)
        return self.answer

    def ask(self, request: ModelRequest = ASKED) -> ModelResponse:
        allowance = WeeklyAllowance(self.path, self.weekly, lambda: self.now)
        return OpenRouterModel(
            "https://openrouter.ai/api/v1", KEY, prices=PRICES, allowance=allowance,
            call_max_usd=self.call_max, transport=httpx.MockTransport(self._handle),
        ).complete(request, 1)  # fmt: skip

    def booked(self) -> list[int]:
        with closing(sqlite3.connect(self.path)) as conn:
            return [r[0] for r in conn.execute("SELECT microusd FROM spend ORDER BY id")]


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def test_the_request_and_the_answer(desk: Desk) -> None:
    assert desk.ask() == ModelResponse('{"a":1}', 12, 3, Decimal("0.0025"), "stop")
    assert str(desk.asked[0].url) == "https://openrouter.ai/api/v1/chat/completions"
    sent = json.loads(desk.asked[0].content)
    assert (sent["model"], sent["max_tokens"]) == ("vendor/model", 500)
    assert [m["role"] for m in sent["messages"]] == ["system", "user"]
    assert desk.booked() == [2500]


def test_a_code_fence_around_the_answer_is_taken_off(desk: Desk) -> None:
    desk.answer = httpx.Response(200, json=body('```json\n{"a":1}\n```'))
    assert desk.ask().text == '{"a":1}'


@pytest.mark.parametrize("finish", ["length", "content_filter", "tool_calls", "error", "new-word"])
@pytest.mark.parametrize("text", ['{"a":1}', "", None])
def test_an_abnormal_end_is_passed_on_and_booked(desk: Desk, finish: str, text: Any) -> None:
    desk.answer = httpx.Response(200, json=body(text, finish))
    found = desk.ask()
    assert (found.text, found.finish_reason) == (text or "", finish)
    assert desk.booked() == [2500]


@pytest.mark.parametrize("finish", [..., None, "", 7, ["stop"], {"reason": "stop"}])
def test_a_missing_or_unreadable_reason_is_never_a_normal_end(desk: Desk, finish: Any) -> None:
    desk.answer = httpx.Response(200, json=body(finish=finish))
    assert desk.ask().finish_reason == NOT_REPORTED
    assert NOT_REPORTED not in NORMAL_FINISH
    assert desk.booked() == [2500]


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 413, 422, 429])
def test_a_refusal_is_free(desk: Desk, status: int) -> None:
    desk.answer = httpx.Response(status, text=KEY)
    with pytest.raises(ProviderRejectedError) as caught:
        desk.ask()
    assert KEY not in str(caught.value)
    assert desk.booked() == [0]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500),
        httpx.Response(302, headers={"location": "https://elsewhere.test"}),
        httpx.Response(200, json={}),
        httpx.Response(200, json=body(None)),
        httpx.Response(200, json=body(None, ...)),
        httpx.Response(200, json=body(error={"code": 502})),
        httpx.Response(200, json=body() | {"usage": {}}),
    ],
)
def test_anything_else_is_booked_at_the_most_it_can_cost(desk: Desk, answer: Any) -> None:
    desk.answer = answer
    with pytest.raises(RuntimeError):
        desk.ask()
    assert desk.booked() == [MOST]


@pytest.mark.parametrize(
    "found",
    [
        httpx.Response(500),
        httpx.Response(401),
        httpx.Response(200, text="not json"),
        {},
        {"data": {"limit_remaining": 3}},
        key(None),
        key("NaN"),
        key(-1),
        key(3),
        key(2.9999),
        key(0, 0),
        key(0, 3, budgets=[{"remaining_usd": 0}]),
    ],
)
def test_without_a_known_rest_of_the_allowance_nothing_is_called(desk: Desk, found: Any) -> None:
    desk.key = found
    with pytest.raises(ProviderRejectedError):
        desk.ask()
    assert not desk.asked


def test_our_own_book_counts_when_the_provider_is_behind(desk: Desk) -> None:
    """It still says zero, but the calls so far have used the week up. A new week starts again."""
    desk.weekly = Decimal("0.0052")
    desk.ask()
    desk.ask()
    with pytest.raises(ProviderRejectedError, match="weekly"):
        desk.ask()
    assert len(desk.asked) == 2
    desk.now = MONDAY + timedelta(days=6, hours=23, minutes=59)
    with pytest.raises(ProviderRejectedError, match="weekly"):
        desk.ask()
    desk.now = MONDAY + timedelta(days=7)
    desk.ask()


def test_calls_at_the_same_time_cannot_pass_the_allowance(desk: Desk) -> None:
    desk.answer = httpx.Response(500)  # stays booked at the most
    desk.weekly = Decimal(MOST * 5) / 1_000_000

    def one(_: int) -> str:
        try:
            desk.ask()
        except (ProviderRejectedError, RuntimeError) as exc:
            return type(exc).__name__
        return "answered"

    with ThreadPoolExecutor(12) as pool:
        seen = list(pool.map(one, range(12)))
    assert seen.count("RuntimeError") == len(desk.asked) == 5


def test_one_call_has_a_limit_and_other_models_are_refused(desk: Desk) -> None:
    desk.call_max = Decimal("0.0001")
    with pytest.raises(ProviderRejectedError, match="cost that much"):
        desk.ask()
    with pytest.raises(ProviderRejectedError, match="not approved"):
        desk.ask(ModelRequest("vendor/dearer", "s", "p", 10))
    assert not desk.asked


def test_the_key_only_travels_over_tls(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="https"):
        OpenRouterModel(
            "http://openrouter.ai/api/v1", KEY, prices=PRICES, call_max_usd=Decimal(1),
            allowance=WeeklyAllowance(tmp_path / "x.db", Decimal(3)),
        )  # fmt: skip


def test_models_stay_off_until_everything_is_named() -> None:
    off = Settings.from_env({k: v for k, v in MODEL.items() if "ENABLED" not in k})
    assert not off.gateway.enabled
    for name in ("FIELDLINE_MODEL", "FIELDLINE_MODEL_PRICE", "OPENROUTER_API_KEY"):
        with pytest.raises(ConfigError):
            Settings.from_env({k: v for k, v in MODEL.items() if k != name})
    found = Settings.from_env(MODEL)
    assert found.gateway.models["qualification"] == "vendor/model"
    assert found.gateway.prices["vendor/model"].output_usd == Decimal("0.50")
    assert found.gateway.finish_reason_required  # also of an adapter that forgets to pass it on
    assert found.weekly_usd == 0  # nobody set an allowance, so nothing may be spent
    assert found.model_verdicts == "confirmed"
    assert set(found.model_tasks or ()) == {"read", "qualify"}
    assert KEY not in repr(found)


@pytest.mark.parametrize("price", ["0.1", "a/b", "-1/2", "0/0", "NaN/1", "1/2/3", "Infinity/1"])
def test_a_price_that_cannot_be_read_is_refused(price: str) -> None:
    with pytest.raises(ConfigError, match="FIELDLINE_MODEL_PRICE"):
        Settings.from_env(MODEL | {"FIELDLINE_MODEL_PRICE": price})
