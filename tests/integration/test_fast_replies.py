"""Somebody answers an offer before we have finished recording that it left.

Events are stored by one thread while another one sends. A reply that arrives in between used to be
read as if nothing had been offered, and an acceptance was lost without a word.
"""

from collections.abc import Callable
from typing import Any

import pytest

from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month."
)
ASK = "Please describe the pilot."
ACCEPT = "We accept the pilot on these terms."


def store(h: Any, event_id: str, text: str) -> None:
    """What the endpoint does with a mail. No agent runs."""
    h.deliver(event_id, text=text)


def once(action: Callable[[], None]) -> Callable[[], None]:
    left = [action]
    return lambda: left.pop()() if left else None


def after_recording(h: Any, action: Callable[[], None]) -> None:
    """Runs `action` when the message is `sent`, and before the sale has moved on."""
    real, act = h.op.outbox.dispatch, once(action)

    def dispatch(outbox_id: str) -> str:
        state: str = real(outbox_id)
        act()
        return state

    h.op.outbox.dispatch = dispatch


def while_sending(h: Any, action: Callable[[], None]) -> None:
    """Runs `action` when the message has left, and we do not know it yet."""
    real, act = h.mail.send, once(action)

    def send(message: Any) -> str:
        reference: str = real(message)
        act()
        return reference

    h.mail.send = send


def orders(h: Any) -> list[str]:
    with h.op.db.read() as conn:
        actions = workflow.actions_of(conn, h.prospect().prospect_id)
        items = [repo.get_outbox(conn, a.outbox_id) for a in actions]
    return [i.state for i in items if i.kind == "pilot.order"]


def notes(h: Any) -> str:
    with h.op.db.read() as conn:
        return "\n".join(message for _, _, message in repo.list_notifications(conn))


@pytest.mark.parametrize("moment", [after_recording, while_sending])
def test_a_wish_for_the_pilot_right_after_the_proposal(sales, moment) -> None:
    moment(sales, lambda: store(sales, "evt-2", ASK))
    sales.write("evt-1", NEED)
    assert sales.prospect().state == "AWAITING_APPROVAL"  # the pilot offer, which has a price


@pytest.mark.parametrize("moment", [after_recording, while_sending])
def test_an_acceptance_right_after_the_offer_is_not_lost(sales, moment) -> None:
    sales.write("evt-1", NEED)
    sales.write("evt-2", ASK)
    moment(sales, lambda: store(sales, "evt-3", ACCEPT))
    sales.approve_all()
    assert orders(sales) == ["pending"]  # and still nothing without the owner
    sales.approve_all()
    assert sales.prospect().state == "WON"


def test_an_acceptance_of_an_offer_that_may_not_have_arrived_goes_to_the_owner(sales) -> None:
    sales.write("evt-1", NEED)
    sales.write("evt-2", ASK)
    real = sales.mail.send

    def send(message: Any) -> str:
        real(message)
        store(sales, "evt-3", ACCEPT)
        raise TimeoutError

    def find(key: str) -> str | None:
        raise ConnectionError

    sales.mail.send, sales.mail.find_sent = send, find
    count = len(sales.mail.sent())
    sales.approve_all()
    sales.op.beat()
    sales.op.work()
    assert orders(sales) == []
    assert "accepted an offer whose delivery is not confirmed" in notes(sales)
    assert len(sales.mail.sent()) == count + 1  # and it is not offered a second time
