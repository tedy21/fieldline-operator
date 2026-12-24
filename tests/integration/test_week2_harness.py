"""Pilot orders against the real Week 2 harness, through the operator's own client.

    FIELDLINE_WEEK2="/path/to/week-2-tech" uv run pytest tests/integration/test_week2_harness.py

The same with the operator as a process of its own: tests/acceptance/test_week2_runtime.py.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from fieldline_operator.adapters.vdh_factory_v1 import contract
from fieldline_operator.adapters.vdh_factory_v1.channel import FactoryV1Channel
from fieldline_operator.adapters.wire import NoAnswerError
from fieldline_operator.delivery.desk import DeliveryDesk
from fieldline_operator.persistence import operations
from fieldline_operator.ports.orders import OrderRefusedError, PilotOrder
from simhours import signed, tool_call
from week2 import PYTHON, WEEK2, WORLD, Harness, Recorded, needs_week2

pytestmark = needs_week2

SALE = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice.",
    "Please describe the pilot.",
    "We accept the pilot on these terms.",
)
ORDER = PilotOrder(
    "k" * 64, "con-1", "delivery-harness", "factory_contract_v1", "Acme", "Terms", "run-1",
    "2027-01-04T08:00:00.000000Z",
)  # fmt: skip


@pytest.fixture
def harness(tmp_path: Path) -> Any:
    running = Harness(tmp_path)
    yield running
    running.stop()


@pytest.fixture
def client(harness: Harness) -> Recorded:
    return Recorded(harness.url)


@pytest.fixture
def selling(make_harness: Any, sales_settings: Any, client: Recorded) -> Any:
    desk = DeliveryDesk({"factory_contract_v1": FactoryV1Channel(client, WORLD)})
    h = make_harness(using=sales_settings, orders=desk)
    for number, text in enumerate(SALE):
        if number:
            h.approve_all()
        h.clock.advance(hours=1)
        h.write(f"evt-{number}", text)
    return h


def _pilots(h: Any) -> list[tuple[str, str]]:
    with h.op.db.read() as conn:
        return [(p.reference, p.state) for p in operations.list_pilots(conn)]


def _order_states(h: Any) -> list[str]:
    with h.op.db.read() as conn:
        rows = conn.execute("SELECT state FROM outbox WHERE kind = 'pilot.order'")
        return [r["state"] for r in rows]


def test_the_harness_gets_an_order_only_after_the_owner_said_yes(selling, harness, client) -> None:
    selling.op.beat()
    assert _order_states(selling) == ["pending"]
    assert client.calls == []
    selling.approve_all()
    (order,) = harness.stored()
    assert selling.prospect().state == "WON"
    assert (order["kind"], order["state"], order["run_id"]) == ("new_product", "queued", "run-1")
    assert json.loads(order["request_json"])["request_text"].startswith("Pilot order for product")
    selling.op.beat()
    assert _pilots(selling) == [(f"factory_contract_v1:{order['order_id']}", "queued")]


def test_the_harness_never_hears_of_a_refused_or_withdrawn_order(selling, harness, client) -> None:
    selling.deliver("evt-9", text="The budget was cancelled.")
    selling.approve_all()
    selling.op.beat()
    assert _order_states(selling) == ["cancelled"]
    assert client.calls == []


def test_a_lost_answer_is_looked_up_and_not_ordered_again(selling, harness, client) -> None:
    client.lose_answers = 1
    selling.approve_all()
    selling.op.beat()
    selling.op.work()
    assert client.calls.count("submit_order") == 1
    assert "order_status" in client.calls
    assert len(harness.stored()) == 1
    assert _order_states(selling) == ["sent"]
    assert selling.prospect().state == "WON"


def test_a_harness_that_is_down_leaves_the_order_open_and_then_gets_it_once(
    selling, harness
) -> None:
    harness.stop()
    selling.approve_all()
    assert _order_states(selling) == ["uncertain"]  # it waits, however long that takes
    assert selling.prospect().state != "WON"
    for _ in range(5):  # more often than a message is tried
        selling.clock.advance(hours=1)
        selling.op.beat()
        selling.op.work()
    assert _order_states(selling) == ["uncertain"]
    harness.start()
    for _ in range(3):
        selling.clock.advance(hours=1)
        selling.op.beat()
        selling.op.work()
    assert len(harness.stored()) == 1
    assert _order_states(selling) == ["sent"]


def test_the_same_order_twice_is_one_order_there(harness, client) -> None:
    channel = FactoryV1Channel(client, WORLD)
    assert channel.find_placed(ORDER.idempotency_key) is None  # its real "unknown" answer
    assert channel.place(ORDER) == channel.place(ORDER)
    harness.stop()
    harness.start()
    assert channel.find_placed(ORDER.idempotency_key) == channel.order_id(ORDER.idempotency_key)
    assert len(harness.stored()) == 1


def test_our_copy_of_the_contract_agrees_with_the_harness(harness, client) -> None:
    """Both ways: what we send is what it takes, and it refuses what we would refuse."""
    script = (
        "import json; from vdh.frontdoor.contract import SubmitOrder, OrderStatusOut;"
        "print(json.dumps([SubmitOrder.model_json_schema(), OrderStatusOut.model_json_schema()]))"
    )
    out = subprocess.run(  # noqa: S603 - fixed arguments
        [PYTHON, "-c", script], cwd=harness.empty, check=True, capture_output=True,
        env={"PYTHONPATH": str(WEEK2 / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
    )  # fmt: skip
    order, status = json.loads(out.stdout)
    assert set(order["properties"]) == set(contract.SUBMIT_ORDER["properties"])
    assert set(order["required"]) == set(contract.SUBMIT_ORDER["required"])
    world = contract.SUBMIT_ORDER["properties"]["world"]
    assert set(order["$defs"]["World"]["required"]) == set(world["required"])
    assert status["properties"]["state"]["enum"] == contract.STATES
    assert set(status["properties"]) == set(contract.ORDER_STATUS_RESULT["properties"])
    poor = {"mcp_url": "x"}
    with pytest.raises(OrderRefusedError):
        FactoryV1Channel(client, poor).place(ORDER)
    assert client.calls == []  # refused here, before it left
    arguments = {
        "order_id": "o", "run_id": "r", "kind": "new_product", "client_name": "c",
        "request_text": "t", "world": poor, "virtual_now": "now",
    }  # fmt: skip
    body = tool_call("submit_order", arguments)
    said = httpx.post(harness.url, content=body, headers=signed(body)).json()["result"]
    assert said["isError"]  # and there
    assert "factory_token" in json.dumps(said)
    with pytest.raises(NoAnswerError):  # which our client does not take for "nothing happened"
        client.submit_order(arguments)
    assert harness.stored() == []


def test_an_unsigned_order_is_refused_there(harness) -> None:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    answer = httpx.post(f"http://127.0.0.1:{harness.port}/mcp", json=body)
    assert answer.status_code == 401
