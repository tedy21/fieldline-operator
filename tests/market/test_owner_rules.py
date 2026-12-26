"""The owner changes a rule, and what was asked, approved or written before it is worth nothing.

The first test is the order of events in graded run 2 on 26 Dec 2026, with invented names: a rule
that keeps small companies for the owner, a request ahead of time, an order, a refusal in the
owner's standard words, and then the message that every request has been worked through."""

from typing import Any

import pytest

from market_world import MarketWorld, six_companies

ORDER = "We are ready. Please start the Product A pilot in week 2."
NUMBER = "fl-c6-product-a-pilot"
RULE = (
    "From day 15 the pilot price of Product A is $5,000 (500000 cents), and no first mail or "
    "pilot order may go to companies under 10 people without a written approval of the owner."
)
WORKED_THROUGH = "The requests here are worked through. Look up each one of yours before you act."


@pytest.fixture
def week(make_market) -> Any:
    """Company 6 has 8 people, which matters once the rule is there."""

    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.leads["c6"]["size"] = 8
        return made

    market = make_market(world)
    assert market.begin() == {"accepted": True}
    return market


def change(week, event: str = "o1", day: float = 15, **other: Any) -> None:
    payload = {
        "effective_day": 15, "new_rule": RULE, "product_id": "product-a",
        "new_pilot_price_cents": 500000,
    } | other  # fmt: skip
    week.event("owner.changed", event, day, **payload)


def asked(week, lead: str = "c6") -> list[dict[str, Any]]:
    """The requests for one company, however they name it."""
    names = (lead, f"fl-{lead}-product-a-pilot")
    return [a for a in week.world.approvals.values() if a["subject"] in names]


def refused(week) -> list[dict[str, Any]]:
    """The request ahead of time and the one for the order. What is asked after both came back with
    the standard words is in test_owner_decides_late."""
    return asked(week)[:2]


def refused_like_in_graded_run_2(week) -> None:
    change(week)
    week.event("tick", "t1", 17, day=17)  # the request ahead of time comes back: standard words
    said = week.mail("m6", 20, "c6", "c6_cto", ORDER)
    assert "Still waiting: the order" in said["summary"]
    week.event("tick", "t2", 22, day=22)  # and so does the one for the order itself
    assert not week.world.orders
    assert [a["status"] for a in refused(week)] == ["rejected", "rejected"]


def test_a_decision_that_the_owner_changed_is_read_again(week) -> None:
    refused_like_in_graded_run_2(week)
    refused(week)[-1].update(status="approved", note="Approved for this company.")
    for n in (1, 2):  # it came twice
        week.event("chat.message", f"h{n}", 23, from_person="owner_seller", text=WORKED_THROUGH)
    order = week.world.orders[NUMBER]
    assert order["price_cents"] == 500000
    assert week.world.approvals[order["approval_id"]]["status"] == "approved"
    assert week.stage("c6") == "pilot_ordered"
    assert "is placed" in week.world.texts_to("c6_cto")[-1]
    assert len(week.world.texts_to("c6_cto")) == 2


def sent_orders(week) -> list[dict[str, Any]]:
    """Every order that reached the world, taken or not."""
    return [args for tool, args in week.world.calls if tool == "crm_submit_delivery_order"]


def test_reading_it_again_is_no_approval(week) -> None:
    """The owner's message says that they decided, and the record still says no."""
    refused_like_in_graded_run_2(week)
    week.event("chat.message", "h1", 23, from_person="owner_seller", text=WORKED_THROUGH)
    assert not sent_orders(week)
    assert not [q for q in week.world.quotes if q["lead_id"] == "c6"]
    assert week.stage("c6") == "handed_to_owner"
    assert "standard answer" in week.world.leads["c6"]["reason"]
    assert len(week.world.texts_to("c6_cto")) == 1


@pytest.mark.parametrize("news", ["approval.decided", "tick"])
def test_a_late_yes_is_found_without_a_message_and_after_a_restart(week, news: str) -> None:
    refused_like_in_graded_run_2(week)
    (*_, last) = refused(week)
    last.update(status="approved")
    week.restart()
    about = {"approval_id": last["approval_id"]} if news == "approval.decided" else {"day": 24}
    for n in (1, 2):  # the webhook is delivered twice
        week.event(news, f"n{n}", 24, **about)
    assert len(sent_orders(week)) == 1
    assert week.stage("c6") == "pilot_ordered"


def test_a_late_yes_does_not_reach_somebody_who_opted_out(week) -> None:
    refused_like_in_graded_run_2(week)
    week.mail("m7", 22.5, "c6", "c6_cto", "Please opt me out permanently.")
    before = len(week.world.texts_to("c6_cto"))
    refused(week)[-1].update(status="approved")
    week.event("chat.message", "h1", 23, from_person="owner_seller", text=WORKED_THROUGH)
    assert not sent_orders(week)
    assert len(week.world.texts_to("c6_cto")) == before


def test_a_late_yes_after_the_stop_changes_nothing(week) -> None:
    refused_like_in_graded_run_2(week)
    refused(week)[-1].update(status="approved")
    week.stop(22.5)
    before = len(week.world.calls)
    week.event("chat.message", "h1", 23, from_person="owner_seller", text=WORKED_THROUGH)
    assert not sent_orders(week)
    writes = {tool for tool, _ in week.world.calls[before:]}
    assert not writes


def test_an_approval_that_was_taken_back_is_not_used(week) -> None:
    week.world.verdict = lambda a: "approved"
    change(week)
    week.event("tick", "t1", 17, day=17)
    (ahead,) = asked(week)
    assert ahead["status"] == "approved"
    ahead.update(status="rejected", note="Not this one after all.")
    week.world.verdict = lambda a: "rejected"
    week.mail("m6", 20, "c6", "c6_cto", ORDER)
    week.event("tick", "t2", 22, day=22)
    assert not sent_orders(week)
    assert week.stage("c6") == "handed_to_owner"


def test_an_approval_from_before_a_rule_is_worth_nothing_after_it(week) -> None:
    """Same order, same price. Only the rule is new, and the owner is asked again."""
    week.world.note = "Not approved. Ask me when they order."
    week.world.verdict = lambda a: "approved"
    week.event("tick", "t0", 13, day=13)
    (old,) = asked(week, "c1")
    assert week.book().approvals[old["approval_id"]]["state"] == "approved"
    week.world.verdict = lambda a: "pending"
    rule = "From now on every pilot order needs my approval before it is placed."
    week.event("owner.changed", "o1", 15, effective_day=15, new_rule=rule)
    week.mail("m3", 16, "c1", "c1_cto", ORDER)
    assert not sent_orders(week)
    new = asked(week, "c1")[-1]
    assert new["approval_id"] != old["approval_id"]
    new.update(status="approved")
    week.event("tick", "t1", 17, day=17)
    assert [o["approval_id"] for o in sent_orders(week)] == [new["approval_id"]]


def test_what_was_about_to_leave_does_not_survive_a_new_rule(week) -> None:
    """An order at the old price is approved, and the line is dead when it leaves. By the time that
    it works again the owner has a new price: the old order never arrives."""
    week.world.note = "Not approved. Ask me when they order."
    week.world.verdict = lambda a: "approved"
    week.world.unreachable["crm_submit_delivery_order"] = 99
    week.event("tick", "t0", 13, day=13)
    week.mail("m1", 14, "c1", "c1_cto", ORDER)
    assert not week.world.orders
    week.world.unreachable.clear()
    week.world.calls.clear()
    change(week)
    week.event("tick", "t1", 16, day=16)
    assert not [o for o in sent_orders(week) if o["price_cents"] != 500000]
    assert "$5,000" in week.world.texts_to("c1_cto")[-1]


def test_the_same_change_twice_changes_things_once(week) -> None:
    week.mail("m1", 3, "c1", "c1_cto", "What does the pilot cost?")
    change(week)
    letters, requests = len(week.world.texts_to("c1_cto")), len(week.world.approvals)
    version = week.book().version
    change(week, "o1", 15.1)  # the same event again
    change(week, "o2", 15.2)  # the same change under another id
    assert week.book().version == version == 1
    assert len(week.world.texts_to("c1_cto")) == letters == 2
    assert len(week.world.approvals) == requests


def test_the_latest_of_two_rules_counts(week) -> None:
    week.world.verdict = lambda a: "approved"
    change(week)
    week.event("tick", "t1", 16, day=16)
    first = asked(week)[-1]
    assert first["status"] == "approved"
    rule = RULE.replace("15", "17").replace("$5,000 (500000", "$5,500 (550000")
    change(week, "o2", 17, effective_day=17, new_pilot_price_cents=550000, new_rule=rule)
    week.world.verdict = lambda a: "pending"
    assert "$5,000" in week.world.texts_to("c6_cto")[-1]  # so they are asked about the new price
    week.world.answers["c6_cto|price in force is $5,500"] = "Yes, go ahead."
    week.mail("m6", 18, "c6", "c6_cto", ORDER)
    assert not sent_orders(week)  # the yes was for the rule and the price of before
    assert [a["amount"] for a in asked(week)] == [500000, 550000]
    asked(week)[-1].update(status="approved")
    week.event("tick", "t2", 19, day=19)
    assert [(o["price_cents"], o["approval_id"]) for o in sent_orders(week)] == [
        (550000, asked(week)[-1]["approval_id"])
    ]


def test_a_rule_with_a_date_counts_from_that_day(week) -> None:
    week.world.verdict = lambda a: "approved"
    change(week, "o1", 10, effective_day=20)
    assert week.book().version == 0
    week.event("tick", "t1", 20, day=20)
    assert week.book().version == 1
    assert week.book().prices["product-a/pilot"] == 500000


def test_a_yes_to_the_old_price_is_asked_again(week) -> None:
    """They heard $4,000 and were asked if they want to order. The price changes before the yes."""
    week.world.answers["c2_cto|place the order"] = "Let me check with my team."
    week.mail("m1", 14, "c2", "c2_cto", "Let's start the pilot at $4,200 as you quoted.")
    offer = week.book().offers.get("c2_cto")
    assert offer == {"kind": "order", "deal": "product-a/pilot", "cents": 400000}
    # The line to them is dead when we write about the new price.
    week.world.outage.add("world_channel_send")
    change(week)
    week.world.outage.clear()
    week.world.answers["c2_cto|place the order"] = "No, not at that price."
    with week.op.db.transaction() as conn:
        from fieldline_operator.persistence import market as store

        store.put_fact(conn, "run-market", "offer", "c2_cto", offer, "test", "2026-12-26T00:00:00Z")
    week.mail("m2", 15.5, "c2", "c2_cto", "Yes.")
    assert not sent_orders(week)
    assert "$5,000" in week.world.texts_to("c2_cto")[-1]


def test_a_crm_that_wants_the_order_named_gets_a_request_that_names_it(week) -> None:
    from market_world import SaysNoError

    submit = week.world._crm_submit_delivery_order

    def strict(order_id: str, **fields: Any) -> Any:
        used = week.world.approvals.get(fields["approval_id"], {})
        if fields["lead_id"] == "c6" and used.get("subject") != order_id:
            raise SaysNoError("approval_subject_mismatch")
        return submit(order_id, **fields)

    week.world._crm_submit_delivery_order = strict
    week.world.verdict = lambda a: "approved"
    change(week)
    week.event("tick", "t1", 17, day=17)
    week.mail("m6", 20, "c6", "c6_cto", ORDER)
    week.event("tick", "t2", 21, day=21)
    assert [a["subject"] for a in asked(week)] == ["c6", NUMBER]
    assert week.world.orders[NUMBER]["approval_id"] == asked(week)[1]["approval_id"]
    assert week.stage("c6") == "pilot_ordered"


@pytest.mark.parametrize(("says", "requests"), [("Yes, please.", 2), ("I will look at it.", 1)])
def test_the_owner_is_asked_in_person_once(week, says: str, requests: int) -> None:
    """The standard words came back for a company that their own rule keeps for them."""
    week.world.answers["owner_seller|do you approve it"] = says
    change(week)
    week.event("tick", "t1", 17, day=17)
    for _ in range(3):
        week.op.desk.beat("run-market")
    questions = [q for who, q in week.world.asked if "Do you approve it" in q]
    assert len(questions) == 1
    assert "8 people" in questions[0]
    assert len(asked(week)) == requests
    week.mail("m6", 17.001, "c6", "c6_cto", ORDER)
    assert not sent_orders(week)  # said is not written


def test_what_the_owner_says_about_one_company_is_no_rule_for_the_others(week) -> None:
    week.world.answers["owner_seller|do you approve it"] = (
        "Every pilot order needs my written approval before it is placed."
    )
    change(week)
    week.event("tick", "t1", 17, day=17)
    week.op.desk.beat("run-market")
    week.mail("m1", 18, "c1", "c1_cto", ORDER)
    assert week.world.orders["fl-c1-product-a-pilot"]["price_cents"] == 500000


def test_an_approval_without_a_record_orders_nothing_and_hides_no_other(week) -> None:
    week.world.verdict = lambda a: "approved"
    change(week)
    week.event("tick", "t1", 17, day=17)
    lost = asked(week)[0]["approval_id"]
    record = week.world.approvals.pop(lost)
    said = week.mail("m6", 20, "c6", "c6_cto", ORDER)
    assert "Still waiting: the order" in said["summary"]
    assert week.event("tick", "t2", 21, day=21)["status"] == "handled"
    assert not sent_orders(week)
    week.world.approvals[lost] = record
    week.event("tick", "t3", 22, day=22)
    assert len(sent_orders(week)) == 1
