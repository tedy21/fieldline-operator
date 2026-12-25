"""A `deliver` call may be refused or repeated. What it carried still counts as a message."""

from typing import Any

import pytest

from fieldline_operator.adapters.simhours.endpoint import CallRefusedError, OperatorEndpoint
from fieldline_operator.messaging.contacts import address_hash
from fieldline_operator.persistence import repositories as repo
from simhours import event_args, start_args

ANA, BO = "ana@acme.sim.test", "bo@beta.sim.test"
STOP = "Please opt me out"


@pytest.fixture
def call(sales) -> Any:
    endpoint = OperatorEndpoint(sales.op)
    endpoint.call("start_session", start_args("run-9"))
    for number, address in enumerate((ANA, BO)):
        mail = event_args(f"evt-{number}", from_address=address, from_name="x", text="Tell me more")
        assert endpoint.call("deliver", mail)["status"] == "accepted"
    return endpoint.call


def standing(sales) -> tuple[bool, bool, int]:
    """Is Ana suspended, is Bo, and how many pauses are open."""
    with sales.op.db.read() as conn:
        ana, bo = (
            repo.is_on_hold(conn, address_hash(a)) or repo.is_opted_out(conn, address_hash(a))
            for a in (ANA, BO)
        )
        return ana, bo, len(repo.open_pauses(conn))


def test_an_identical_repeat_changes_nothing(call, sales) -> None:
    before = standing(sales)
    first = event_args("evt-0", from_address=ANA, from_name="x", text="Tell me more")
    assert call("deliver", first) == call("deliver", first)
    assert standing(sales) == before == (False, False, 0)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"from_address": ANA, "text": STOP}, (True, False, 0)),
        ({"from_address": ANA, "body": STOP}, (True, False, 0)),
        ({"from_address": BO, "text": STOP}, (True, True, 0)),
        ({"text": STOP}, (True, False, 1)),
    ],
)
def test_a_used_id_with_other_content(call, sales, changes: Any, expected: Any) -> None:
    """The caller gets the first answer, as the contract says. The content is not ignored."""
    for _ in range(2):
        assert call("deliver", event_args("evt-0", **changes))["status"] == "accepted"
    assert standing(sales) == expected
    with sales.op.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM odd_events").fetchone()[0] == 1


@pytest.mark.parametrize(
    ("broken", "expected"),
    [
        ({"virtual_now": "yesterday"}, (True, False, 0)),
        ({"event_id": 7}, (True, False, 0)),
        ({"event_id": ""}, (True, False, 0)),
        ({"payload": [{"from": ANA, "text": STOP}]}, (True, False, 0)),
        ({"payload": STOP}, (False, False, 1)),
        ({"payload": {"text": STOP}, "virtual_now": None}, (False, False, 1)),
        ({"kind": 5}, (True, False, 0)),
        ({"kind": "tick", "virtual_now": "x", "payload": {}}, (False, False, 0)),
    ],
)
def test_a_call_outside_the_contract(call, sales, broken: Any, expected: Any) -> None:
    good = event_args("evt-9", from_address=ANA, from_name="x", text=STOP)
    for _ in range(2):
        with pytest.raises(CallRefusedError):
            call("deliver", {**good, **broken})
    assert standing(sales) == expected
