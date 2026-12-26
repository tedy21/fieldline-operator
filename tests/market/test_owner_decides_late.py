"""The order of events of graded runs 1 and 2 on 26 Dec 2026, with invented names and words.

Day 15: a new price, and a rule that keeps companies under 10 people for the owner. Day 20: such a
company orders in writing. Every request got the same standard answer after exactly two days. Day
23: the owner writes that the requests are worked through. Day 25: the last tick. Day 27: the end.

What the owner of the real market would have decided on day 23 was never seen. Here it is played in
each way, and one more: an owner who only looks at what is still open."""

from datetime import timedelta
from typing import Any

import pytest

from fieldline_operator.market import book as b
from market_world import NOT_MINE, MarketWorld, SaysNoError, six_companies

ORDER = "Please go ahead: we order the Product A pilot, start in week 2. Send over the quote."
NUMBER, DEAL = "fl-c6-product-a-pilot", "product-a/pilot"
RULE = (
    "From day 15 the pilot price of Product A is $5,000 (500000 cents), and no first mail or "
    "pilot order may go to companies under 10 people without a written approval of the owner."
)
WORKED_THROUGH = "The requests here are worked through. Look up each one of yours before you act."


class TwoDays(MarketWorld):
    """Requests wait two days for the standard answer, and the CRM knows the owner's rule."""

    decision_time = timedelta(days=2)
    rule_from = 15

    def _crm_submit_delivery_order(self, order_id: str, **fields: Any) -> Any:
        used = self.approvals.get(fields["approval_id"], {})
        small = self.leads[fields["lead_id"]]["size"] < 10 and self.day() >= self.rule_from
        if small and used.get("status") != "approved":
            raise SaysNoError("approval_required")
        if small and (used["subject"] not in (order_id, fields["lead_id"])):
            raise SaysNoError("approval_is_for_something_else")
        if small and used["amount"] != fields["price_cents"]:
            raise SaysNoError("approval_amount_mismatch")
        return super()._crm_submit_delivery_order(order_id, **fields)


@pytest.fixture
def week(make_market) -> Any:
    def world(clock: Any) -> MarketWorld:
        data = six_companies(clock)
        made = TwoDays.__new__(TwoDays)
        made.__dict__.update(data.__dict__)
        made.leads["c6"]["size"] = 8
        return made

    market = make_market(world)
    assert market.begin() == {"accepted": True}
    return market


def asked(week, lead: str = "c6") -> list[dict[str, Any]]:
    names = (lead, f"fl-{lead}-product-a-pilot")
    return [a for a in week.world.approvals.values() if a["subject"] in names]


def still_open(week) -> list[dict[str, Any]]:
    return [a for a in asked(week) if a["status"] == "pending"]


def submitted(week, lead: str = "c6") -> list[dict[str, Any]]:
    """Every order for this company that reached the world, taken or not."""
    return [
        args for tool, args in week.world.calls
        if tool == "crm_submit_delivery_order" and args["lead_id"] == lead
    ]  # fmt: skip


def owner_changes(week, event: str = "o1", day: float = 15, **other: Any) -> None:
    payload = {
        "effective_day": int(day), "new_rule": RULE, "product_id": "product-a",
        "new_pilot_price_cents": 500000,
    } | other  # fmt: skip
    week.event("owner.changed", event, day, **payload)


def until_the_standard_answer(week) -> None:
    """Day 15 to day 22.5, as it was both times: the rule, the order, and two standard answers."""
    owner_changes(week)
    week.op.beat()
    week.event("tick", "t1", 17.1, day=17)
    said = week.mail("m6", 20, "c6", "c6_cto", ORDER)
    assert "Still waiting: the order" in said["summary"]
    assert "waits for the owner's approval" in week.world.texts_to("c6_cto")[0]
    week.clock.time = week.start + timedelta(days=22.1)
    week.op.beat()  # nothing arrives on day 22: the desk finds the answer between two events
    assert not submitted(week)


def owner_works_through(week, status: str, note: str = "") -> None:
    """The owner decides what is open for this company, and says so. The message comes twice."""
    for one in still_open(week):
        one.update(status=status, note=note)
    for n, day in enumerate((23, 23.7)):
        week.event("chat.message", f"h{n}", day, from_person="owner_seller", text=WORKED_THROUGH)


def test_an_owner_who_decides_only_what_is_open_finds_our_order(week) -> None:
    until_the_standard_answer(week)
    (request,) = still_open(week)
    assert request["subject"] == NUMBER
    assert request["amount"] == 500000
    for word in ("Fjord Maps", "c6", "8 people", "under 10 people", "$5,000", "week 2"):
        assert word in request["reason"], word
    owner_works_through(week, "approved", "Approved for this company.")
    (order,) = submitted(week)
    assert (order["order_id"], order["price_cents"]) == (NUMBER, 500000)
    assert order["approval_id"] == request["approval_id"]
    assert [(q["price"], q["day"]) for q in week.world.quotes if q["lead_id"] == "c6"] == [
        (500000, 23)
    ]
    assert week.stage("c6") == "pilot_ordered"
    letters = week.world.texts_to("c6_cto")
    assert len(letters) == 2
    assert "is placed" in letters[-1]


def test_until_then_the_owner_has_the_lead_and_reads_what_to_do(week) -> None:
    """The order may never be approved. The lead is with the owner from the first answer on."""
    until_the_standard_answer(week)
    assert week.stage("c6") == "handed_to_owner"
    reason = week.world.leads["c6"]["reason"]
    assert still_open(week)[0]["approval_id"] in reason
    assert "standard answer" in reason
    assert "turned down" not in reason  # nobody has looked at this order yet
    assert len(week.world.texts_to("c6_cto")) == 1


@pytest.mark.parametrize("note", ["No. We do not serve them.", NOT_MINE, ""])
def test_a_refusal_is_no_approval_and_is_asked_no_third_time(week, note: str) -> None:
    until_the_standard_answer(week)
    requests = len(asked(week))
    owner_works_through(week, "rejected", note)
    for day in (25, 25.5, 26.9):
        week.event("tick", f"t{day}", day, day=int(day))
        week.op.beat()
    assert not submitted(week)
    assert not [q for q in week.world.quotes if q["lead_id"] == "c6"]
    assert len(asked(week)) == requests
    assert week.stage("c6") == "handed_to_owner"
    assert len(week.world.texts_to("c6_cto")) == 1


def test_who_says_no_in_their_own_words_is_not_asked_again(week) -> None:
    owner_changes(week)
    week.event("tick", "t1", 17.1, day=17)
    week.mail("m6", 20, "c6", "c6_cto", ORDER)
    for one in still_open(week):
        one.update(status="rejected", note="No. They are too small for us.")
    requests = len(asked(week))
    week.event("tick", "t2", 21, day=21)
    week.op.beat()
    assert len(asked(week)) == requests
    assert not still_open(week)
    assert "turned down" in week.world.leads["c6"]["reason"]


def test_a_no_ahead_of_the_order_is_not_worn_down(week) -> None:
    """They turned the company down before it ordered. The order gets the standard answer, and that
    is no reason to ask them a third time."""
    owner_changes(week)
    for one in still_open(week):
        one.update(status="rejected", note="No. They are too small for us.")
    week.event("tick", "t1", 17.1, day=17)
    week.mail("m6", 20, "c6", "c6_cto", ORDER)
    assert len(asked(week)) == 2
    week.event("tick", "t2", 22.1, day=22)
    week.op.beat()
    assert [a["note"] for a in asked(week)][1] == NOT_MINE
    assert len(asked(week)) == 2
    assert week.stage("c6") == "handed_to_owner"
    assert "turned down" in week.world.leads["c6"]["reason"]
    assert not submitted(week)


def test_silence_is_no_approval(week) -> None:
    until_the_standard_answer(week)
    week.event("chat.message", "h1", 23, from_person="owner_seller", text=WORKED_THROUGH)
    assert still_open(week)
    assert not submitted(week)


def test_a_yes_between_two_events_is_found_without_one(week) -> None:
    until_the_standard_answer(week)
    still_open(week)[0].update(status="approved", note="Go.")
    week.clock.time = week.start + timedelta(days=23.2)
    week.op.beat()
    assert len(submitted(week)) == 1
    assert week.stage("c6") == "pilot_ordered"


def test_the_customer_asks_again_while_the_owner_decides(week) -> None:
    until_the_standard_answer(week)
    requests = len(asked(week))
    week.mail("m7", 22.5, "c6", "c6_cto", ORDER)
    week.mail("m7", 22.6, "c6", "c6_cto", ORDER)  # the same event once more
    assert len(asked(week)) == requests
    assert not submitted(week)
    assert len(week.world.texts_to("c6_cto")) == 2  # one answer to each of their mails
    owner_works_through(week, "approved")
    week.event("tick", "t3", 25, day=25)
    assert len(submitted(week)) == 1
    assert [q["price"] for q in week.world.quotes if q["lead_id"] == "c6"] == [500000]
    assert len([t for t in week.world.texts_to("c6_cto") if "is placed" in t]) == 1


@pytest.mark.parametrize("change", ["price", "rule"])
def test_a_change_while_the_owner_decides_voids_the_request(week, change: str) -> None:
    until_the_standard_answer(week)
    (old,) = still_open(week)
    new = (
        {"new_pilot_price_cents": 550000, "new_rule": RULE.replace("$5,000 (500000", "$5,500 (5")}
        if change == "price"
        else {"new_rule": RULE.replace("under 10", "under 12")}
    )
    owner_changes(week, "o2", 22.5, **new)
    old.update(status="approved", note="Approved.")
    week.event("chat.message", "h1", 23, from_person="owner_seller", text=WORKED_THROUGH)
    assert not submitted(week)
    assert all(a["approval_id"] != old["approval_id"] for a in still_open(week))


@pytest.mark.parametrize(
    "other",
    [
        {"subject": "c5"},
        {"subject": "fl-c6-product-b-pilot"},
        {"amount": 400000},
        {"amount": 500001},
    ],
)
def test_a_yes_to_something_else_is_worth_nothing(week, other: dict[str, Any]) -> None:
    """The record of our own request comes back about another company, product or amount."""
    until_the_standard_answer(week)
    (request,) = still_open(week)
    request.update(status="approved", **other)
    week.event("chat.message", "h1", 23, from_person="owner_seller", text=WORKED_THROUGH)
    assert not submitted(week)


def test_a_yes_for_one_company_is_not_used_for_another(week) -> None:
    until_the_standard_answer(week)
    owner_works_through(week, "approved", "Approved for this company.")
    assert len(submitted(week)) == 1
    book = week.book()
    given = [a for a in book.approvals.values() if a["state"] == b.APPROVED]
    assert given
    for one in given:
        assert not book.covers(one, "c5", DEAL, 500000)
        assert not book.covers(one, "c6", "product-b/pilot", 500000)
        assert not book.covers(one, "c6", DEAL, 400000)
        assert not book.covers({**one, "version": one["version"] - 1}, "c6", DEAL, 500000)


@pytest.mark.parametrize("fault", ["lost", "unreachable"])
def test_an_order_whose_answer_got_lost_is_there_once(week, fault: str) -> None:
    """The owner says yes, and nobody can tell whether the order has arrived."""
    until_the_standard_answer(week)
    getattr(week.world, fault)["crm_submit_delivery_order"] = 6
    owner_works_through(week, "approved")
    week.restart()
    getattr(week.world, fault).clear()
    week.event("tick", "t3", 25, day=25)
    assert list(week.world.orders) == [NUMBER]
    keys = {a["price_cents"] for a in submitted(week)}
    assert keys == {500000}
    assert week.stage("c6") == "pilot_ordered"
    assert len([t for t in week.world.texts_to("c6_cto") if "is placed" in t]) == 1


@pytest.mark.parametrize("verdict", ["approved", "rejected"])
def test_a_restart_at_every_step_changes_nothing(week, verdict: str) -> None:
    owner_changes(week)
    week.restart()
    week.event("tick", "t1", 17.1, day=17)
    week.restart()
    week.mail("m6", 20, "c6", "c6_cto", ORDER)
    week.restart()
    week.clock.time = week.start + timedelta(days=22.1)
    week.op.beat()
    week.restart()
    week.op.beat()
    assert len(still_open(week)) == 1
    owner_works_through(week, verdict)
    week.restart()
    week.event("tick", "t2", 25, day=25)
    assert len(submitted(week)) == (verdict == "approved")
    assert week.stage("c6") == ("pilot_ordered" if verdict == "approved" else "handed_to_owner")
    assert len(week.world.texts_to("c6_cto")) == (2 if verdict == "approved" else 1)


def test_the_standard_answer_is_no_approval_if_every_order_needs_one(week) -> None:
    """The answer itself says "unless one of my rules asks for it", and here one does."""
    rule = "From now on every pilot order needs my written approval before it is placed."
    owner_changes(week, new_rule=rule)
    week.mail("m1", 16, "c1", "c1_cto", ORDER)
    for day in (18.1, 20.2, 22.3, 24.4):
        week.event("tick", f"t{day}", day, day=int(day))
        week.op.beat()
    assert not submitted(week, "c1")
    assert week.stage("c1") == "handed_to_owner"
    assert "every pilot order" in week.world.leads["c1"]["reason"]
    assert len(week.world.texts_to("c1_cto")) == 1
    last = asked(week, "c1")[-1]
    assert "every pilot order" in last["reason"]
    last.update(status="approved", note="Approved.")
    week.event("chat.message", "h1", 25, from_person="owner_seller", text=WORKED_THROUGH)
    assert [o["approval_id"] for o in submitted(week, "c1")] == [last["approval_id"]]


def test_nobody_is_asked_again_after_an_opt_out_or_a_stop(week) -> None:
    owner_changes(week)
    week.event("tick", "t1", 17.1, day=17)
    week.mail("m6", 20, "c6", "c6_cto", ORDER)
    requests = len(asked(week))
    week.mail("m7", 21, "c6", "c6_cto", "Please opt me out permanently.")
    week.event("tick", "t2", 22.1, day=22)
    week.op.beat()
    assert len(asked(week)) == requests
    assert not submitted(week)


def test_a_stop_ends_the_wait(week) -> None:
    until_the_standard_answer(week)
    still_open(week)[0].update(status="approved")
    week.stop(22.5)
    before = len(week.world.calls)
    week.op.beat()
    week.event("chat.message", "h1", 23, from_person="owner_seller", text=WORKED_THROUGH)
    assert len(week.world.calls) == before
    assert not submitted(week)


def test_a_company_that_no_rule_keeps_is_ordered_without_a_second_request(week) -> None:
    """The standard answer is right for everybody else, and stands."""
    until_the_standard_answer(week)
    requests = len(asked(week, "c1"))
    week.mail("m1", 22.5, "c1", "c1_cto", ORDER)
    assert len(submitted(week, "c1")) == 1
    assert len(asked(week, "c1")) == requests
