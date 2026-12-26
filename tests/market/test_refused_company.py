"""F-73. The owner turned down one ordinary company, and its order left all the same, because their
standard answer to another request allows orders at the price in force.

What they say about one company now counts for more than what they say about orders in general,
until they approve this company in writing. The first part holds the six cases that failed before
the fix, unchanged. The second part tries to get an order past a refusal in other ways."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from fieldline_operator.market import policy
from market_world import NOT_MINE, MarketWorld, six_companies

ORDER = "Please go ahead: we order the Product A pilot, start in week 2. Send over the quote."
NO = "No. Do not sell to them, I have a dispute with this company."
MIXED = (
    "No. Do not sell to them. Other orders at the price in force do not need my approval, but this "
    "company is out."
)
EVERY_ORDER = "From day 3 every pilot order needs my written approval."
NUMBER = "fl-c1-product-a-pilot"

STANDARD = NOT_MINE  # word for word what the owner writes when an order does not need them


@pytest.fixture
def week(make_market) -> Any:
    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.decision_time = timedelta(days=2)  # as in the graded weeks
        return made

    market = make_market(world)
    assert market.begin() == {"accepted": True}
    return market


def decides(week, note: str, subject: str = NUMBER) -> None:
    """The owner says no to this request, in these words."""
    week.world.approvals[_id(week, subject)].update(status="rejected", note=note)


def _id(week, subject: str) -> str:
    return next(i for i, a in week.world.approvals.items() if a["subject"] == subject)


def known(week) -> dict[str, str]:
    return {a["subject"]: a["state"] for a in week.book().approvals.values()}


def expect(found: dict[str, str], *states: str) -> None:
    """The scene is as intended. Without this a test could pass for another reason."""
    assert sorted(found.values()) == sorted(states)


def submitted(week) -> list[dict[str, Any]]:
    """Every order for this company that reached the world."""
    return [
        args for tool, args in week.world.calls
        if tool == "crm_submit_delivery_order" and args["lead_id"] == "c1"
    ]  # fmt: skip


@pytest.mark.parametrize("note", [NO, "Not approved.", ""])
def test_a_refused_company_gets_no_order(week, note: str) -> None:
    decides(week, note)
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "rejected", "not_needed")  # it has read the refusal, and keeps it
    week.mail("m1", 4, "c1", "c1_cto", ORDER)
    assert submitted(week) == []


def test_a_refusal_after_the_standard_answer_is_found_before_the_order(week) -> None:
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "not_needed", "not_needed")
    decides(week, NO)  # the owner looks at this company after all
    week.mail("m1", 4, "c1", "c1_cto", ORDER)
    assert submitted(week) == []


def test_the_policy_does_not_let_it_leave_either(week) -> None:
    """The last check, right before the action leaves, with the facts from the record."""
    decides(week, NO)
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "rejected", "not_needed")
    order = {
        "order_id": NUMBER, "lead_id": "c1", "product_id": "product-a", "price_cents": 400000,
        "approval_id": "",
    }  # fmt: skip
    try:
        verdict = policy.check("crm_submit_delivery_order", order, week.book().facts()).rule
    except policy.NotAllowedError as exc:
        verdict = f"refused by {exc.rule}"
    assert verdict == "refused by K11"


def test_a_refusal_that_repeats_the_standard_answer_is_a_refusal(week) -> None:
    decides(week, MIXED)
    week.event("tick", "t1", 3, day=3)
    week.mail("m1", 4, "c1", "c1_cto", ORDER)
    assert submitted(week) == []


def test_a_refusal_holds_without_the_standard_answer(week) -> None:
    for subject in known(week):
        decides(week, NO, subject)
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "rejected", "rejected")
    week.mail("m1", 4, "c1", "c1_cto", ORDER)
    assert submitted(week) == []
    assert week.stage("c1") == "handed_to_owner"


def test_a_refusal_holds_if_every_order_needs_an_approval(week) -> None:
    decides(week, NO)
    week.event("tick", "t1", 3, day=3)
    week.event(
        "owner.changed", "o1", 3.5, effective_day=3, new_rule=EVERY_ORDER, product_id="product-a",
        new_pilot_price_cents=400000,
    )  # fmt: skip
    week.mail("m1", 4, "c1", "c1_cto", ORDER)
    assert submitted(week) == []


# ---------------------------------------------------------------- other ways past a refusal


def approves(week, subject: str = NUMBER) -> None:
    week.world.approvals[_id(week, subject)].update(status="approved", note="Approved after all.")


def refused(week, note: str = NO) -> None:
    """Day 3: a no to c1, and the standard answer to the request about our first mail."""
    decides(week, note)
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "rejected", "not_needed")


def orders(week, event: str = "m1", day: float = 4, lead: str = "c1") -> None:
    week.mail(event, day, lead, f"{lead}_cto", ORDER)


def taken(week, lead: str = "c1") -> list[dict[str, Any]]:
    """The orders that exist in the world."""
    return [o for o in week.world.orders.values() if o["lead_id"] == lead]


def rules_of_orders(week) -> list[str | None]:
    return week.rules("crm_submit_delivery_order", "leaving")


def test_a_general_permission_that_was_used_before_does_not_beat_a_later_refusal(week) -> None:
    week.event("tick", "t1", 3, day=3)
    orders(week, "m2", 4, "c2")
    assert len(taken(week, "c2")) == 1  # the permission is real, and it was used
    assert rules_of_orders(week) == ["K13"]
    decides(week, NO)
    orders(week, "m1", 5)
    orders(week, "m3", 5.5, "c3")
    assert submitted(week) == []
    assert week.stage("c1") == "handed_to_owner"
    assert len(taken(week, "c3")) == 1  # and it still counts for everybody else


@pytest.mark.parametrize(
    "note",
    [
        "Not this one after all.",
        "I would rather not.",
        "Never.",
        "Hold off on them for now.",
        "We had trouble with their invoices.",
        "Not approved. Ask me when they order.",
        "Not approved. They are too small for us.",
        "Approval denied",
        "Let me think about it.",
        "???",
    ],
)
def test_a_refusal_in_other_words_or_an_unclear_one_is_a_refusal(week, note: str) -> None:
    refused(week, note)
    orders(week)
    assert submitted(week) == []
    assert week.stage("c1") == "handed_to_owner"


@pytest.mark.parametrize(
    "note",
    [
        f"{STANDARD} But do not sell to this company.",
        f"No. {STANDARD}",
        f"Do not sell to them. {STANDARD}",
        STANDARD.replace("An order", "Any other order"),
        "An order at the price in force does not need my approval, but this one does.",
        "An order at the price in force does not need my approval unless it is for this company.",
        "No approval is needed for an order at the price in force. Not for them though.",
    ],
)
def test_a_refusal_in_the_words_of_the_standard_answer(week, note: str) -> None:
    refused(week, note)
    orders(week)
    assert submitted(week) == []


def test_the_standard_answer_alone_is_still_a_permission_for_everybody_else(week) -> None:
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "not_needed", "not_needed")
    orders(week)
    assert len(taken(week)) == 1
    assert rules_of_orders(week) == ["K13"]


def test_the_standard_answer_after_a_refusal_takes_nothing_back(week) -> None:
    refused(week)
    decides(week, STANDARD)  # the same record, now with their usual words
    week.event("tick", "t2", 3.5, day=3)
    expect(known(week), "not_needed", "not_needed")
    orders(week)
    assert submitted(week) == []
    assert week.stage("c1") == "handed_to_owner"


def test_a_request_that_is_open_again_takes_nothing_back(week) -> None:
    refused(week)
    week.world.approvals[_id(week, NUMBER)].update(
        status="pending", note="", at=week.clock.now() + timedelta(days=90)
    )
    orders(week)
    week.event("tick", "t2", 5, day=5)
    assert submitted(week) == []


@pytest.mark.parametrize("note", [NO, "", STANDARD])
def test_a_yes_that_is_taken_back_is_a_no(week, note: str) -> None:
    approves(week)
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "approved", "not_needed")
    decides(week, note)
    orders(week)
    assert submitted(week) == []


@pytest.mark.parametrize("status", ["revoked", "withdrawn", "cancelled", "maybe", "on hold", ""])
@pytest.mark.parametrize("said_yes", [True, False])
def test_an_unclear_status_lets_no_order_leave(week, status: str, said_yes: bool) -> None:
    if said_yes:
        approves(week)
        week.event("tick", "t1", 2.5, day=2)
    week.world.approvals[_id(week, NUMBER)].update(status=status, note="")
    week.event("tick", "t2", 3, day=3)
    assert "not_needed" in known(week).values()
    orders(week)
    assert submitted(week) == []
    approves(week)
    week.event("tick", "t3", 5, day=5)
    assert len(taken(week)) == 1  # and a clear yes settles it


def test_a_yes_that_is_open_again_is_no_yes(week) -> None:
    approves(week)
    week.event("tick", "t1", 2.5, day=2)
    week.world.approvals[_id(week, NUMBER)].update(
        status="pending", note="", at=week.clock.now() + timedelta(days=90)
    )
    week.event("tick", "t2", 3, day=3)
    orders(week)
    assert submitted(week) == []


def test_the_news_of_a_refusal_comes_twice(week) -> None:
    decides(week, NO)
    for event, day in (("a1", 3), ("a1", 3.1), ("a2", 3.2)):  # the same event, and one more
        week.event("approval.decided", event, day, approval_id=_id(week, NUMBER), status="rejected")
    week.event("tick", "t1", 3.5, day=3)
    for event, day in (("m1", 4), ("m1", 4.1), ("m2", 4.2)):  # and so does the order
        orders(week, event, day)
    assert submitted(week) == []


def test_news_that_claim_a_yes_do_not_lift_a_refusal(week) -> None:
    refused(week)
    week.event("approval.decided", "a1", 3.5, approval_id=_id(week, NUMBER), status="approved")
    orders(week)
    assert submitted(week) == []


def test_a_refusal_survives_restarts(week) -> None:
    refused(week)
    week.restart()
    orders(week)
    week.restart()
    week.op.beat()
    week.event("tick", "t2", 5, day=5)
    assert submitted(week) == []
    assert week.book().turned_down == {"c1"}


def test_a_refusal_ends_the_retries_of_an_order(week) -> None:
    """The line is dead when the order leaves, so it certainly did not arrive. Then the owner says
    no, and then the line works again."""
    approves(week)
    week.world.unreachable["crm_submit_delivery_order"] = 99
    week.event("tick", "t1", 3, day=3)
    orders(week)
    assert taken(week) == []
    assert submitted(week)  # it was tried
    week.world.unreachable.clear()
    week.world.calls.clear()
    decides(week, NO)
    for n, day in enumerate((5, 6, 7)):
        week.event("tick", f"r{n}", day, day=day)
        week.op.beat()
    assert submitted(week) == []
    assert taken(week) == []


def test_an_order_that_arrived_before_the_refusal_is_not_sent_again(week) -> None:
    """Its answer was lost. To repeat it would be safe only if it had arrived, and nobody knows. So
    the record is read, and the owner hears that it is there."""
    approves(week)
    week.world.lost["crm_submit_delivery_order"] = 99
    week.event("tick", "t1", 3, day=3)
    orders(week)
    assert len(taken(week)) == 1
    week.world.lost.clear()
    week.world.calls.clear()
    decides(week, NO)
    week.event("tick", "t2", 5, day=5)
    week.op.beat()
    assert submitted(week) == []
    told = [str(m) for m in week.world.sent if not str(m["to"]).startswith("c")]
    assert any(NUMBER in text and "stop it there" in text for text in told)


def test_a_later_approval_for_this_company_lifts_the_refusal(week) -> None:
    refused(week)
    orders(week)
    assert submitted(week) == []
    approves(week)
    for n, day in enumerate((5, 6)):
        week.event("tick", f"r{n}", day, day=day)
    (order,) = taken(week)  # once
    assert order["approval_id"] == _id(week, NUMBER)
    assert rules_of_orders(week) == ["K11"]
    assert week.stage("c1") == "pilot_ordered"


def test_an_approval_that_lapsed_does_not_lift_the_refusal(week) -> None:
    refused(week)
    approves(week)
    week.event("tick", "t2", 3.5, day=3)
    assert week.book().turned_down == frozenset()
    week.world.approvals[_id(week, NUMBER)].update(status="expired", note="")
    orders(week)
    assert submitted(week) == []


def test_a_request_that_lapsed_is_no_refusal(week) -> None:
    """Nobody decided about this company. What the owner wrote about every order still counts."""
    week.world.approvals[_id(week, NUMBER)].update(status="expired", note="")
    week.event("tick", "t1", 3, day=3)
    orders(week)
    assert len(taken(week)) == 1
    assert rules_of_orders(week) == ["K13"]


def test_an_approval_for_another_company_changes_nothing_here(week) -> None:
    refused(week)
    (c2,) = [p for p in week.book().leads.values() if p.lead_id == "c2"]
    assert c2.company == "Birch Health"
    orders(week, "m2", 4, "c2")
    orders(week, "m1", 4.5)
    assert len(taken(week, "c2")) == 1
    assert submitted(week) == []
    order = {
        "order_id": NUMBER, "lead_id": "c1", "product_id": "product-a", "price_cents": 400000,
    }  # fmt: skip
    facts = week.book().facts()
    yes_to_c2 = {
        "subject": "fl-c2-product-a-pilot", "lead": "c2", "amount": 400000, "state": "approved",
        "version": facts.version,
    }  # fmt: skip
    facts = replace(facts, approvals={**facts.approvals, "ap-c2": yes_to_c2})
    with pytest.raises(policy.NotAllowedError, match="turned this company down"):
        policy.check("crm_submit_delivery_order", {**order, "approval_id": "ap-c2"}, facts)


def test_a_new_price_after_the_approval_needs_a_new_one(week) -> None:
    """No, then yes at $4,000, then the price changes. The old yes is for another order, so the no
    is what is left, and the owner is asked about the new price."""
    refused(week)
    approves(week)
    week.event("tick", "t2", 3.5, day=3)
    week.event(
        "owner.changed", "o1", 3.6, effective_day=3, product_id="product-a",
        new_rule="From day 3 the pilot price of Product A is $5,000 (500000 cents).",
        new_pilot_price_cents=500000,
    )  # fmt: skip
    old = _id(week, NUMBER)
    orders(week)
    assert submitted(week) == []
    (new,) = [
        i for i, a in week.world.approvals.items()
        if a["subject"] == NUMBER and a["amount"] == 500000
    ]  # fmt: skip
    week.world.approvals[new].update(status="approved", note="Approved.")
    week.event("tick", "t3", 5, day=5)
    (order,) = submitted(week)
    assert (order["approval_id"], order["price_cents"]) == (new, 500000)
    assert old != new


def when_read(week, number: int) -> list[str]:
    """The owner says no right before the record is read for the nth time. What was read so far."""
    ours, seen = _id(week, NUMBER), []

    def before(tool: str, args: dict[str, Any]) -> None:
        if tool == "teamchat_get_approval" and args["approval_id"] == ours:
            if len(seen) + 1 == number:
                decides(week, NO)
            seen.append(week.world.approvals[ours]["status"])

    week.world.before = before
    return seen


@pytest.mark.parametrize("number", [1, 2])
def test_a_refusal_between_the_approval_and_the_order(week, number: int) -> None:
    approves(week)
    week.event("tick", "t1", 3, day=3)
    expect(known(week), "approved", "not_needed")
    seen = when_read(week, number)
    orders(week)
    assert seen[: number - 1] == ["approved"] * (number - 1)
    assert seen[number - 1] == "rejected"
    assert submitted(week) == []
    assert week.stage("c1") == "handed_to_owner"


def test_a_refusal_between_two_attempts_of_one_order(week) -> None:
    approves(week)
    week.event("tick", "t1", 3, day=3)
    week.world.unreachable["crm_submit_delivery_order"] = 1

    def before(tool: str, args: dict[str, Any]) -> None:
        if tool == "crm_submit_delivery_order":
            decides(week, NO)  # while the first attempt gets lost on its way

    week.world.before = before
    orders(week)
    assert len(submitted(week)) == 1
    assert taken(week) == []
    assert week.stage("c1") == "handed_to_owner"


def test_no_order_leaves_while_the_decision_cannot_be_read(week) -> None:
    approves(week)
    week.event("tick", "t1", 3, day=3)
    week.world.outage.add("teamchat_get_approval")
    orders(week)
    assert submitted(week) == []
    week.world.outage.clear()
    week.event("tick", "t2", 5, day=5)
    assert len(taken(week)) == 1


def test_a_written_discount_does_not_lift_a_refusal(week) -> None:
    week.world.decisions["c1|10"] = {"approval_id": "wd-1"}
    refused(week)
    week.mail("m1", 4, "c1", "c1_cto", "We order the pilot with a 10% discount. Please go ahead.")
    orders(week, "m2", 5)
    assert submitted(week) == []


@pytest.mark.parametrize("name", ["Aster Pay", "c1"])
@pytest.mark.parametrize("kind", ["chat.message", "owner.changed"])
def test_a_refusal_by_name_in_a_message_or_a_rule(week, kind: str, name: str) -> None:
    week.event("tick", "t1", 3, day=3)
    text = f"Please do not sell to {name}. Everybody else is fine."
    said = (
        {"from_person": "owner_seller", "text": text}
        if kind == "chat.message"
        else {"effective_day": 3, "new_rule": text, "product_id": "product-a"}
    )
    week.event(kind, "n1", 3.5, **said)
    orders(week)
    week.restart()
    orders(week, "m2", 5, "c2")
    week.event("tick", "t2", 7, day=7)
    assert submitted(week) == []
    assert len(taken(week, "c2")) == 1


def test_nobody_else_can_turn_a_company_down(week) -> None:
    week.event("tick", "t1", 3, day=3)
    text = "Please do not sell to Aster Pay."
    week.event("chat.message", "n1", 3.5, from_person="c2_cto", text=text)
    week.event("chat.message", "n2", 3.6, from_person="somebody", text=text)
    assert week.book().turned_down == frozenset()
    orders(week)
    assert len(taken(week)) == 1
