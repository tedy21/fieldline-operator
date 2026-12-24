"""The normal runtime and the real Week 2 front door, both as processes on this machine.

    FIELDLINE_WEEK2="/path/to/week-2-tech" uv run pytest tests/acceptance/test_week2_runtime.py

The harness runs without its build pipeline: it stores an order and leaves it `queued`. So this
shows the handoff, not a delivery.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from acceptance.driver import OWNER, Served
from acceptance.test_http_process import Process, until
from simhours import SECRET, mock_world, start_args, stop_args
from week2 import WORLD, Harness, needs_week2

pytestmark = [pytest.mark.e2e, needs_week2]


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    folder = tmp_path / "week2"
    folder.mkdir()
    running = Harness(folder)
    yield running
    running.stop()


@pytest.fixture
def connected(served: Served, harness: Harness, tmp_path: Path) -> Served:
    served.env.update(harness.settings(tmp_path))
    return served


def test_an_approved_pilot_reaches_the_harness_once(connected: Served, harness: Harness) -> None:
    connected.start()
    connected.sell(order=False)
    connected.beats()
    assert harness.stored() == []  # accepted by the client, not yet approved by the owner
    connected.approve()
    connected.until(lambda: connected.state() == "WON", "a won prospect")
    connected.idle()
    (order,) = harness.stored()
    reference = f"factory_contract_v1:{order['order_id']}"
    assert connected.rows("SELECT reference, state FROM pilots") == [(reference, "queued")]
    assert connected.lines("factory-orders.jsonl") == []  # not in the simulated one as well
    for path in connected.home.rglob("*"):
        found = path.read_bytes() if path.is_file() else b""
        for secret in (SECRET, WORLD["factory_token"], WORLD["app_token"]):
            assert secret.encode() not in found, path


def test_a_crash_after_the_harness_took_the_order(connected: Served, harness: Harness) -> None:
    connected.start("crash_after_harness_took_order")
    connected.sell()
    assert connected.died() == 9
    assert len(harness.stored()) == 1
    assert connected.rows("SELECT state FROM outbox WHERE kind = 'pilot.order'") == [("executing",)]
    connected.start()
    connected.until(lambda: connected.state() == "WON", "a won prospect")
    connected.idle()
    assert len(harness.stored()) == 1
    assert connected.count("pilots") == 1


def test_a_stop_keeps_an_approved_order_away_from_the_harness(
    connected: Served, harness: Harness
) -> None:
    connected.start()
    connected.sell(order=False)
    waiting = connected.waiting()[0]
    connected.call("stop", **stop_args())
    with pytest.raises(Exception, match="cancelled"):
        connected.owner.decide(waiting.approval_id, grant=True, by=OWNER)
    connected.kill()
    connected.start()
    connected.beats(3)
    assert harness.stored() == []


def test_an_order_out_of_a_run_in_a_world(harness: Harness, tmp_path: Path, repo_root: Any) -> None:
    """`simhours` mode over signed HTTP: mail goes to the (mock) world, the order to the harness."""
    with mock_world() as world:
        served = Process(tmp_path, repo_root, world, harness.settings(tmp_path))
        try:
            served.call("start_session", start_args("run-1", world=world.access()))
            served.sell()
            until(harness.stored, "an order at the harness")
            until(lambda: served.outbox()[-1] == "sent", "a recorded order")
            assert len(harness.stored()) == 1
            assert not (served.home / "factory-orders.jsonl").exists()
            log = served.log.read_text()
            assert SECRET not in log
            assert WORLD["factory_token"] not in log
        finally:
            served.kill()
