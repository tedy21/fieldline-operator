"""A yes answers the question that our last letter asked, and nothing else.

What we offer in the reply to a mail is no part of what that mail says yes to, even if the same mail
is read again later: after an outage, a crash, or once the owner has decided."""

from typing import Any

import pytest

from fieldline_operator.market.policy import NotAllowedError, check
from market_world import MarketWorld, six_companies

ORDER = "We order the Product A pilot, please start in week 3."
NUMBER, DEAL = "fl-c1-product-a-pilot", "product-a/pilot"
EVERY_ORDER = "Every pilot order needs my written approval before it is placed."


@pytest.fixture
def week(make_market) -> Any:
    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.leads["c6"]["size"] = 8
        made.answers["c1_cto|place the order"] = "Let me check with my team."
        return made

    market = make_market(world)
    assert market.begin() == {"accepted": True}
    return market


def sent(week, tool: str) -> list[dict[str, Any]]:
    return [args for name, args in week.world.calls if name == tool]


def orders(week) -> list[tuple[int, str]]:
    return [(o["price_cents"], o["approval_id"]) for o in sent(week, "crm_submit_delivery_order")]


def last_letter(week) -> str:
    return week.world.texts_to("c1_cto")[-1]


@pytest.mark.parametrize("yes", ["Yes, please.", "Sure.", "Sounds good."])
def test_a_yes_to_a_call_is_no_order(week, yes: str) -> None:
    """They want a lower price, and hear that there is none and that a call is possible."""
    week.mail("m1", 1, "c1", "c1_cto", "We would order the pilot if we get a 10% discount.")
    assert "I can book a short call" in last_letter(week)
    week.mail("m2", 2, "c1", "c1_cto", yes)
    assert not orders(week)
    assert len(sent(week, "calendar_book_call")) == 1


def test_a_yes_after_a_need_that_we_cannot_meet_starts_nothing(week) -> None:
    week.mail("m1", 1, "c1", "c1_cto", "We would like to place an order for a pilot at $3,900.")
    week.mail("m2", 2, "c1", "c1_cto", "Do you have FedRAMP? We require it.")
    assert "We do not offer FedRAMP" in last_letter(week)
    week.mail("m3", 3, "c1", "c1_cto", "Yes, please.")
    assert not orders(week)
    assert not sent(week, "calendar_book_call")
    assert week.stage("c1") == "handed_to_owner"


def new_price(week, day: float, cents: int = 450000) -> None:
    week.event(
        "owner.changed", f"o{day}", day, new_rule="The pilot has a new price.",
        product_id="product-a", effective_day=int(day), new_pilot_price_cents=cents,
    )  # fmt: skip


def test_a_letter_asks_one_question_and_a_yes_to_it_counts(week) -> None:
    new_price(week, 1)
    week.mail("m1", 2, "c1", "c1_cto", "Let's start the pilot at $4,000 as you quoted.")
    assert "Do you want to go ahead at this price?" in last_letter(week)
    assert "short call" not in last_letter(week)
    week.mail("m2", 3, "c1", "c1_cto", "Yes, please.")
    assert [cents for cents, _ in orders(week)] == [450000]


def test_a_yes_to_a_call_instead_of_the_order_is_a_call(week) -> None:
    new_price(week, 1)
    week.mail("m1", 2, "c1", "c1_cto", "Let's start the pilot at $4,000 as you quoted.")
    week.mail("m2", 3, "c1", "c1_cto", "Yes, let us have a call about it.")
    assert not orders(week)
    assert len(sent(week, "calendar_book_call")) == 1


def test_an_order_that_waits_is_read_as_it_was_written(week) -> None:
    """ "Go ahead" is no yes to a call that nobody offered, and the order is not lost."""
    week.world.verdict = lambda a: "pending"
    week.event("owner.changed", "o1", 0.5, new_rule=EVERY_ORDER, effective_day=0)
    week.mail("m1", 1, "c1", "c1_cto", f"Yes, go ahead. {ORDER} Send over the quote.")
    for day in (2, 3):
        week.event("tick", f"t{day}", day, day=day)
        week.op.beat()
    assert not orders(week)
    assert not sent(week, "calendar_book_call")
    for one in week.world.approvals.values():
        one["status"] = "approved" if one["subject"] == NUMBER else one["status"]
    week.event("tick", "t4", 4, day=4)
    assert len(orders(week)) == 1
    assert not sent(week, "calendar_book_call")
    assert "is placed" in last_letter(week)


def test_a_yes_to_the_order_that_waits_stays_an_order(week) -> None:
    week.world.verdict = lambda a: "pending"
    new_price(week, 1)
    week.event("owner.changed", "o1", 1.5, new_rule=EVERY_ORDER, effective_day=1)
    week.mail("m1", 2, "c1", "c1_cto", "Let's start the pilot at $4,000 as you quoted.")
    week.mail("m2", 3, "c1", "c1_cto", "Yes, please. Send the quote as well.")
    assert "waits for the owner's approval" in last_letter(week)
    week.restart()
    for one in week.world.approvals.values():
        one["status"] = "approved" if one["subject"] == NUMBER else one["status"]
    week.event("tick", "t4", 4, day=4)
    assert [cents for cents, _ in orders(week)] == [450000]
    assert not sent(week, "calendar_book_call")


def test_what_we_offer_in_a_reply_is_not_what_the_mail_agreed_to(week) -> None:
    """A "yes" to the old price, and a crash right after our letter with the new one."""
    week.mail("m1", 1, "c1", "c1_cto", "Let's start the pilot at $4,200 as you quoted.")
    assert "Do you want to go ahead at this price?" in last_letter(week)
    week.world.outage.add("world_channel_send")
    new_price(week, 2)
    week.world.outage.clear()
    plain, desk = week.op.desk._finish, week.op.desk

    def crash(case: Any, state: str, outcome: str) -> None:
        raise SystemExit

    desk._finish = crash
    with pytest.raises(SystemExit):
        week.mail("m2", 3, "c1", "c1_cto", "Yes, please.")
    desk._finish = plain
    assert "$4,500" in last_letter(week)
    week.restart()
    week.event("tick", "t4", 4, day=4)
    assert not orders(week)


def test_a_yes_to_our_first_mail_is_a_yes_to_the_call(week) -> None:
    week.world.verdict = lambda a: "approved"
    week.event("tick", "t1", 1, day=1)
    week.event("tick", "t2", 2, day=2)
    assert "I can book a short call" in last_letter(week)
    week.mail("m1", 3, "c1", "c1_cto", "Yes, please.")
    assert len(sent(week, "calendar_book_call")) == 1
    assert not orders(week)


def test_a_question_about_a_discount_is_no_order(week) -> None:
    week.world.decisions["c1|10"] = {"approval_id": "wd-1"}
    week.mail("m1", 1, "c1", "c1_cto", "Can we get a 10% discount on the pilot?")
    assert "$3,600" in last_letter(week)
    assert not orders(week)


def test_who_heard_another_price_is_asked_before_the_order(week) -> None:
    """The change comes with the mail. Nobody had told them about it yet."""
    week.mail("m1", 1, "c1", "c1_cto", "What does the pilot cost?")
    week.event(
        "owner.changed", "o1", 2, new_rule="The pilot has a new price from day 5.",
        product_id="product-a", effective_day=5, new_pilot_price_cents=450000,
    )  # fmt: skip
    week.mail("m2", 5.5, "c1", "c1_ops", ORDER)
    week.event("tick", "t6", 6, day=6)
    assert not orders(week)
    letter = week.world.texts_to("c1_ops")[-1]
    assert "$4,500" in letter
    assert "Do you want to go ahead at this price?" in letter
    week.mail("m3", 7, "c1", "c1_ops", "Yes, please.")
    assert [cents for cents, _ in orders(week)] == [450000]


def test_who_names_the_new_price_has_agreed_to_it(week) -> None:
    week.mail("m1", 1, "c1", "c1_cto", "What does the pilot cost?")
    week.world.outage.add("world_channel_send")  # our letter about the new price does not arrive
    new_price(week, 2)
    week.world.outage.clear()
    week.mail("m2", 3, "c1", "c1_ops", "We order the Product A pilot at $4,500, start in week 3.")
    assert "Do you want to go ahead" not in week.world.texts_to("c1_ops")[-1]
    week.event("tick", "t4", 4, day=4)  # the owner has answered our request by now
    assert [cents for cents, _ in orders(week)] == [450000]


def test_an_order_that_is_placed_is_not_asked_about_again(week) -> None:
    """The order is placed and the call waits for the calendar. Then the price changes."""
    week.event("tick", "t1", 1, day=1)
    week.world.outage.add("calendar_list_slots")
    week.mail("m1", 2, "c1", "c1_cto", f"{ORDER} Please book a call with the owner as well.")
    assert orders(week) == [(400000, "")]
    questions = [q for who, q in week.world.asked if who == "c1_cto"]
    quotes = len([q for q in week.world.quotes if q["lead_id"] == "c1"])
    new_price(week, 3)
    week.world.outage.clear()
    week.event("tick", "t4", 4, day=4)
    assert len(sent(week, "calendar_book_call")) == 1
    assert [q for who, q in week.world.asked if who == "c1_cto"] == questions
    assert len([q for q in week.world.quotes if q["lead_id"] == "c1"]) == quotes
    assert orders(week) == [(400000, "")]
    assert "$4,500" not in last_letter(week)


# ------------------------------------------------------------ a discount that the owner approved


def approved_discount(week) -> None:
    week.world.decisions["c1|10"] = {"approval_id": "wd-1"}
    week.mail("m1", 1, "c1", "c1_cto", "What does the pilot cost? Can we get a 10% discount?")
    assert "$3,600" in last_letter(week)


def test_an_order_after_an_approved_discount_is_at_that_price(week) -> None:
    approved_discount(week)
    week.mail("m2", 2, "c1", "c1_cto", ORDER)
    assert orders(week) == [(360000, "wd-1")]
    assert [q["price"] for q in week.world.quotes if q["lead_id"] == "c1"] == [360000]
    assert "is placed, at $3,600" in last_letter(week)
    assert "is placed, at $4,000" not in last_letter(week)


def test_a_discount_that_no_longer_counts_needs_a_new_yes(week) -> None:
    approved_discount(week)
    week.world.decisions.clear()
    new_price(week, 2)
    for number in (3, 4):  # the second time after a restart
        week.mail("m2", number, "c1", "c1_cto", ORDER)
        week.restart()
    assert not orders(week)
    assert "$4,500" in last_letter(week)
    assert "Do you want to go ahead at this price?" in last_letter(week)
    week.mail("m3", 5, "c1", "c1_cto", "Yes, please.")
    assert orders(week)[0][0] == 450000


def test_a_discount_is_for_nobody_else(week) -> None:
    approved_discount(week)
    week.mail("m2", 2, "c2", "c2_cto", ORDER)
    week.event("tick", "t3", 3, day=3)
    assert [cents for cents, _ in orders(week)] == [400000]
    assert not [t for t in week.world.texts_to("c2_cto") if "$3,600" in t]


def test_a_discount_is_no_approval_for_a_small_company(week) -> None:
    """The owner lowered the price. That a company of this size may order at all is another
    question, and their rule asks it."""
    week.world.verdict = lambda a: "pending"
    week.world.decisions["c6|10"] = {"approval_id": "wd-6"}
    rule = "No pilot order for companies under 10 people without my written approval."
    week.event("owner.changed", "o1", 1, new_rule=rule, effective_day=1)
    said = week.mail("m1", 2, "c6", "c6_cto", "We would order the pilot with a 10% discount.")
    assert said["status"] in ("handled", "accepted")
    assert not orders(week)
    assert not [q for q in week.world.quotes if q["lead_id"] == "c6"]
    assert len(week.world.texts_to("c6_cto")) == 1
    book = week.book()
    facts = book.facts()
    given = {"wd-6": {"lead": "c6", "product": "product-a", "percent": 10, "cents": 360000,
                      "version": facts.version}}  # fmt: skip
    from dataclasses import replace

    order = {
        "order_id": "fl-c6-product-a-pilot", "lead_id": "c6", "product_id": "product-a",
        "price_cents": 360000, "approval_id": "wd-6", "start_week": "week-3",
    }  # fmt: skip
    with pytest.raises(NotAllowedError, match="this size"):
        check("crm_submit_delivery_order", order, replace(facts, discounts=given))
