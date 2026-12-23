import threading
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from fieldline_operator.adapters.sandbox.model import ScriptedModel
from fieldline_operator.config import ConfigError, Settings
from fieldline_operator.gateway.gateway import (
    BudgetExceededError,
    GatewayConfig,
    GatewayDisabledError,
    GatewayStoppedError,
    ModelPrice,
    ProviderFailedError,
)
from fieldline_operator.ports.model import ModelRequest, ModelResponse, ProviderRejectedError

# 1 USD per million tokens in and out: one token costs one micro-dollar.
CONFIG = GatewayConfig(
    enabled=True,
    timeout_s=5,
    models={"writer": "test-model"},
    prices={"test-model": ModelPrice(Decimal(1), Decimal(1))},
)


@pytest.fixture
def gateway_with(make_harness, settings: Settings) -> Any:
    def make(answer: Any, **config: Any) -> Any:
        provider = ScriptedModel(answer)
        chosen = replace(settings, gateway=replace(CONFIG, **config))
        return make_harness(provider=provider, using=chosen)

    return make


def answer(request: ModelRequest) -> ModelResponse:
    return ModelResponse("ok", 10, 5)


def ask(h: Any, max_output_tokens: int = 100) -> ModelResponse:
    result: ModelResponse = h.op.gateway.complete(
        "writer", "system", "prompt", max_output_tokens=max_output_tokens
    )
    return result


def committed(h: Any) -> Decimal:
    return Decimal(h.op.gateway.usage()["committed_usd"])


def test_disabled_by_default_even_with_a_provider(make_harness) -> None:
    provider = ScriptedModel(answer)
    h = make_harness(provider=provider)
    with pytest.raises(GatewayDisabledError):
        ask(h)
    assert provider.requests == []
    assert h.op.status()["models_enabled"] is False
    assert h.op.gateway.usage()["budget_usd"] == "15"
    assert h.traces("model.blocked")


def test_enabled_without_a_provider_or_a_priced_model_is_refused(
    gateway_with, make_harness
) -> None:
    for config in ({"models": {}}, {"prices": {}}):
        h = gateway_with(answer, **config)
        with pytest.raises(GatewayDisabledError):
            ask(h)
        assert h.provider.requests == []
        h.op.close()


def test_usage_is_metered(gateway_with) -> None:
    h = gateway_with(answer)
    assert ask(h).text == "ok"
    assert committed(h) == Decimal("0.000015")
    with h.op.db.read() as conn:
        row = conn.execute("SELECT * FROM model_calls").fetchone()
    assert (row["state"], row["input_tokens"], row["output_tokens"]) == ("settled", 10, 5)


def test_the_higher_of_reported_and_computed_cost_counts(gateway_with) -> None:
    h = gateway_with(lambda r: ModelResponse("ok", 10, 5, Decimal("0.5")))
    ask(h)
    assert committed(h) == Decimal("0.5")


def test_the_budget_is_checked_before_the_call_and_survives_a_restart(gateway_with) -> None:
    h = gateway_with(
        lambda r: ModelResponse("ok", 10, r.max_output_tokens), budget_usd=Decimal("0.001")
    )
    ask(h, 800)
    with pytest.raises(BudgetExceededError):
        ask(h, 800)
    h.restart()
    with pytest.raises(BudgetExceededError):
        ask(h, 800)
    assert len(h.provider.requests) == 1


def test_simultaneous_calls_cannot_overspend(gateway_with) -> None:
    """Room for three calls, eight callers at once, all inside the provider together."""
    inside = threading.Semaphore(0)

    def slow(request: ModelRequest) -> ModelResponse:
        inside.acquire(timeout=5)
        return ModelResponse("ok", 10, request.max_output_tokens)

    h = gateway_with(slow, budget_usd=Decimal("0.0035"))
    results: list[str] = []

    def caller() -> None:
        try:
            results.append(ask(h, 1000).text)
        except BudgetExceededError:
            results.append("refused")
            inside.release(8)  # only now may the accepted calls finish

    threads = [threading.Thread(target=caller) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["ok"] * 3 + ["refused"] * 5
    assert committed(h) <= Decimal("0.0035")


def test_a_zero_budget_allows_nothing(gateway_with) -> None:
    h = gateway_with(answer, budget_usd=Decimal(0))
    with pytest.raises(BudgetExceededError):
        ask(h, 1)
    assert h.provider.requests == []


def test_the_kill_switch_blocks_model_calls(gateway_with) -> None:
    h = gateway_with(answer)
    h.op.stop(by="test", reason="test")
    with pytest.raises(GatewayStoppedError):
        ask(h)
    h.restart()
    with pytest.raises(GatewayStoppedError):
        ask(h)
    assert h.provider.requests == []
    assert committed(h) == 0


def test_an_answer_that_arrives_after_a_stop_is_discarded(gateway_with) -> None:
    def stop_meanwhile(request: ModelRequest) -> ModelResponse:
        h.op.stop(by="test", reason="test")
        return answer(request)

    h = gateway_with(stop_meanwhile)
    with pytest.raises(GatewayStoppedError, match="discarded"):
        ask(h)
    assert committed(h) > 0


def test_a_timeout_counts_at_its_full_reservation(gateway_with) -> None:
    release = threading.Event()

    def hang(request: ModelRequest) -> ModelResponse:
        release.wait(10)
        return answer(request)

    h = gateway_with(hang, timeout_s=0.05)
    with pytest.raises(ProviderFailedError, match="TimeoutError"):
        ask(h, 100)
    release.set()
    assert committed(h) >= Decimal("0.0001")


def test_a_refused_request_costs_nothing_and_a_crash_is_counted(gateway_with) -> None:
    errors: list[Exception] = [ProviderRejectedError("401 sk-secret"), ConnectionError("lost")]

    def fail(request: ModelRequest) -> ModelResponse:
        raise errors.pop(0)

    h = gateway_with(fail)
    with pytest.raises(ProviderFailedError) as refused:
        ask(h)
    assert "sk-secret" not in str(refused.value)
    assert committed(h) == 0
    with pytest.raises(ProviderFailedError):
        ask(h)
    assert committed(h) > 0


def test_settings_from_the_environment() -> None:
    default = Settings.from_env({})
    assert default.gateway.enabled is False
    assert default.gateway.budget_usd == 15
    assert Settings.from_env({"FIELDLINE_BUDGET_USD": "2.5"}).gateway.budget_usd == Decimal("2.5")


@pytest.mark.parametrize(
    "env",
    [
        {"FIELDLINE_BUDGET_USD": "lots"},
        {"FIELDLINE_BUDGET_USD": "-1"},
        {"FIELDLINE_BUDGET_USD": "Infinity"},
        {"FIELDLINE_MODELS_ENABLED": "yes"},
        {"FIELDLINE_MODE": "simhours"},
        {"FIELDLINE_LOG_LEVEL": "loud"},
    ],
)
def test_unreadable_settings_are_errors(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        Settings.from_env(env)
