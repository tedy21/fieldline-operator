"""One whole sale with the real rules, and the places where only the owner may go on."""

import pytest

from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month."
)


def order_states(h) -> list[str]:
    with h.op.db.read() as conn:
        actions = workflow.actions_of(conn, h.prospect().prospect_id)
        items = [repo.get_outbox(conn, a.outbox_id) for a in actions if a.purpose == "order"]
    return [i.state for i in items if i]


def test_a_sale_needs_the_owner_twice(sales) -> None:
    sales.write("e1", NEED)
    assert sales.prospect().state == "SOLUTION_PROPOSED"
    sales.write("e2", "Please describe the pilot.")
    assert sales.prospect().state == "AWAITING_APPROVAL"
    assert len(sales.mail.sent()) == 1  # the price waits for the owner
    assert sales.approve_all() == 1
    assert sales.prospect().state == "PILOT_PROPOSED"
    assert order_states(sales) == []  # a proposal is not an order

    sales.write("e3", "We accept the pilot on these terms.")
    assert order_states(sales) == ["pending"]  # an acceptance is not an order either
    assert sales.prospect().state == "AWAITING_APPROVAL"
    assert sales.approve_all() == 1
    assert order_states(sales) == ["sent"]
    assert sales.prospect().state == "WON"


def test_a_refused_order_is_never_placed(sales) -> None:
    sales.write("e1", NEED)
    sales.write("e2", "Please describe the pilot.")
    sales.approve_all()
    sales.write("e3", "We accept the pilot on these terms.")
    sales.approve_all(grant=False)
    assert order_states(sales) == ["cancelled"]
    assert sales.prospect().state != "WON"


@pytest.mark.parametrize(
    "text",
    [
        "We accept if you give us 20% off.",
        "We cannot accept this.",
        "We accept as long as it is free.",
    ],
)
def test_a_condition_or_a_refusal_is_not_an_acceptance(sales, text: str) -> None:
    sales.write("e1", NEED)
    sales.write("e2", "Please describe the pilot.")
    sales.approve_all()
    assert sales.prospect().offer == "pilot"  # otherwise there is nothing to accept
    sales.write("e3", text)
    assert order_states(sales) == []


def test_saying_yes_before_there_is_an_offer_orders_nothing(sales) -> None:
    sales.write("e1", f"{NEED} We accept the pilot.")
    assert order_states(sales) == []
    assert sales.prospect().state == "SOLUTION_PROPOSED"


def test_a_call_asked_for_before_qualifying_still_reaches_the_owner(sales) -> None:
    """Failure F-07: the first reply mentioned the call, and then the wish was forgotten."""
    sales.write("e1", "We have a backlog of changes for our backend service. Can we have a call?")
    assert not any("asked for a call" in n for n in sales.notes())  # not qualified yet
    sales.write("e2", "We have a budget and I decide. We want to start this month.")
    assert sum("asked for a call" in n for n in sales.notes()) == 1


def test_a_call_asked_for_after_the_proposal_reaches_the_owner(sales) -> None:
    sales.write("e1", NEED)
    sales.write("e2", "Can we have a call?")
    assert sum("asked for a call" in n for n in sales.notes()) == 1


def test_a_price_that_is_not_valid_yet_is_never_quoted(sales) -> None:
    sales.clock.advance(days=-10)  # before the approved price takes effect
    sales.write("e1", NEED)
    sales.write("e2", "Please describe the pilot.")
    assert sales.prospect().offer == "solution"
    assert not any("100.00" in m["body"] for m in sales.mail.sent())
    assert any("no pilot price is approved" in n for n in sales.notes())


def test_a_short_answer_that_p1_cannot_read_waits_for_the_owner(sales) -> None:
    """P1 holds what has too few common English words. Safe, but it costs the owner a look."""
    sales.write("e1", NEED)
    sales.write("e2", "Please describe the pilot.")
    sales.approve_all()
    sales.write("e3", "We accept.")
    assert order_states(sales) == []
    sales.op.review_hold(
        sales.contact().contact_id,
        opt_out=False,
        by="owner-dev",
        seen=sales.op.hold_code(sales.contact().contact_id),
    )
    sales.op.work()
    assert order_states(sales) == ["pending"]  # read after all, and nothing was lost
