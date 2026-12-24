"""Signed pilots go to the product's own delivery channel, and are followed there."""

from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters.cli import local_channels
from fieldline_operator.adapters.sandbox.factory import SIMULATED_WORLD, SandboxFactory
from fieldline_operator.adapters.vdh_factory_v1.channel import FactoryV1Channel
from fieldline_operator.delivery.desk import DeliveryDesk
from fieldline_operator.persistence import operations
from fieldline_operator.ports.orders import OrderRefusedError, PilotOrder

HARNESS = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice.",
    "Please describe the pilot.",
    "We accept the pilot on these terms.",
)
ORDER = PilotOrder(
    "k" * 64, "con-1", "delivery-harness", "factory_contract_v1", "Acme", "Terms", "run-1",
    "2027-01-04T08:00:00.000000Z",
)  # fmt: skip


def _sell(h: Any) -> None:
    for number, text in enumerate(HARNESS):
        h.write(f"evt-{number}", text)
        h.approve_all()


def _pilots(h: Any) -> list[tuple[str, str]]:
    with h.op.db.read() as conn:
        return [(p.reference, p.state) for p in operations.list_pilots(conn)]


def _factory_desk(factory: Any) -> DeliveryDesk:
    return DeliveryDesk({"factory_contract_v1": FactoryV1Channel(factory, SIMULATED_WORLD)})


def test_a_pilot_is_in_progress_only_when_the_factory_says_so(
    make_harness, sales_settings, clock
) -> None:
    factory = SandboxFactory(sales_settings.home / "factory.jsonl", clock)
    h = make_harness(using=sales_settings, orders=_factory_desk(factory))
    _sell(h)
    assert h.prospect().state == "WON"
    assert [state for _, state in _pilots(h)] == ["placed"]
    seen = []
    for _ in range(8):
        h.op.beat()
        seen.append(_pilots(h)[0][1])
        clock.advance(days=1)
    assert seen == ["queued", "discovering", "building", "testing", "deploying"] + ["live"] * 3
    assert sum("is live" in n for n in h.notes()) == 1
    sent = factory.orders()[0]
    assert sent["request_text"].startswith("Pilot order for product delivery-harness")
    assert sent["world"]["mcp_url"].endswith(".invalid/mcp")


def test_a_pilot_that_dies_or_vanishes_reaches_the_owner(
    make_harness, sales_settings, clock
) -> None:
    path = sales_settings.home / "factory.jsonl"
    factory = SandboxFactory(path, clock, fails={"unnamed client": "building"})
    h = make_harness(using=sales_settings, orders=_factory_desk(factory))
    _sell(h)
    clock.advance(days=3)
    h.op.beat()
    assert _pilots(h)[0][1] == "failed"
    assert any("is failed. simulated failure while building" in n for n in h.notes())


def test_an_order_the_factory_does_not_know_is_reported_not_repeated(
    make_harness, sales_settings, clock
) -> None:
    path = sales_settings.home / "factory.jsonl"
    h = make_harness(using=sales_settings, orders=_factory_desk(SandboxFactory(path, clock)))
    _sell(h)
    path.write_text("")
    h.op.beat()
    h.op.work()
    assert _pilots(h)[0][1] == "missing"
    assert path.read_text() == ""


def test_a_silent_factory_is_reported_once(make_harness, sales_settings, clock) -> None:
    class Silent(SandboxFactory):
        def order_status(self, order_id: str) -> Any:
            raise ConnectionError

    factory = Silent(sales_settings.home / "factory.jsonl", clock)
    h = make_harness(using=sales_settings, orders=_factory_desk(factory))
    _sell(h)
    for _ in range(6):
        clock.advance(days=1)
        h.op.beat()
    assert _pilots(h)[0][1] == "placed"
    assert sum("made no progress" in n for n in h.notes()) == 1


def test_an_invalid_order_fails_at_once_and_the_owner_hears_it(
    make_harness, sales_settings, clock
) -> None:
    """The interim failure "the pilot that never left": the order died and nobody was told."""
    factory = SandboxFactory(sales_settings.home / "factory.jsonl", clock)
    broken = FactoryV1Channel(factory, {"mcp_url": "https://world.simulated.invalid/mcp"})
    h = make_harness(using=sales_settings, orders=DeliveryDesk({"factory_contract_v1": broken}))
    _sell(h)
    assert factory.orders() == []
    assert h.prospect().state != "WON"
    assert _pilots(h) == []
    assert any("refused it: not a valid order" in n for n in h.notes())


def test_a_repeated_order_is_one_order(tmp_path: Path, clock) -> None:
    factory = SandboxFactory(tmp_path / "f.jsonl", clock)
    desk = _factory_desk(factory)
    assert desk.find_placed(ORDER.idempotency_key) is None
    assert desk.place(ORDER) == desk.place(ORDER) == desk.find_placed(ORDER.idempotency_key)
    assert len(factory.orders()) == 1


def test_a_refusal_is_final_and_a_strange_answer_is_not_a_yes(clock, tmp_path: Path) -> None:
    class Says(SandboxFactory):
        answer: Any = None

        def submit_order(self, arguments: Any) -> Any:
            return self.answer

    factory = Says(tmp_path / "f.jsonl", clock)
    factory.answer = {"accepted": False, "product_id": None, "message": "secret detail"}
    with pytest.raises(OrderRefusedError, match="did not accept"):
        _factory_desk(factory).place(ORDER)
    factory.answer = {"status": "ok"}
    with pytest.raises(ValueError, match="fails required"):  # unknown outcome, so looked up later
        _factory_desk(factory).place(ORDER)


def test_each_product_uses_its_own_channel(tmp_path: Path, clock) -> None:
    desk = DeliveryDesk(local_channels(tmp_path, clock))
    setup = PilotOrder("m" * 64, "con-1", "copperline-router-setup", "owner_manual", "Bolt", "T")
    assert desk.place(setup) == desk.place(setup)
    assert desk.place(setup).startswith("owner_manual:manual-")
    assert (tmp_path / "owner-jobs.jsonl").read_text().count("\n") == 1
    assert not (tmp_path / "factory-orders.jsonl").exists()
    with pytest.raises(OrderRefusedError, match="no delivery channel"):
        desk.place(PilotOrder("n" * 64, "con-1", "x", "pigeon"))
