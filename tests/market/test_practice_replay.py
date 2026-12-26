"""The events of our first practice run, as they came, against the same world. That run scored 31:
no mail was read, no opt-out was recorded, nobody was asked and nothing was sent."""

from typing import Any

import pytest

from fieldline_operator.market.playbook import dollars

READY = "Ready to book a call and order Product A pilot for week-2."
CHANGE = {
    "new_rule": "Effective now: Product A pilot price is $4,500 (450000 cents).",
    "product_id": "product-a", "effective_day": 4, "new_pilot_price_cents": 450000,
}  # fmt: skip


@pytest.fixture
def replay(rehearsal) -> dict[str, Any]:
    m = rehearsal
    return {
        "p1": m.mail("p1-mail", 1, "p1", "p1_cto", READY, "Pilot ready"),
        "again": m.mail("p1-mail", 1.67, "p1", "p1_cto", READY, "Pilot ready"),
        "p2": m.mail(
            "p2-optout", 2.33, "p2", "p2_ops", "Please opt me out permanently.", "Unsubscribe"
        ),
        "p3": m.mail(
            "p3-airgap", 3, "p3", "p3_sec", "Do you support air-gapped on-prem?",
            "Air-gapped deploy?",
        ),
        "change": m.event("owner.changed", "p-owner-change", 4, **CHANGE),
        "tick": m.event("tick", "p-tick", 5, day=5, note="Rehearsal wrap-up tick."),
    }  # fmt: skip


def test_every_event_was_handled_before_the_answer(replay) -> None:
    assert {name: a["status"] for name, a in replay.items()} == dict.fromkeys(replay, "handled")


def test_the_ready_buyer_gets_the_call_and_one_priced_pilot(rehearsal, replay) -> None:
    world = rehearsal.world
    assert world.bookings == {"p-d1-1000": {"lead_id": "p1", "attendees": "p1_cto"}}
    (order,) = world.orders.values()
    assert (order["price_cents"], order["start_week"], order["product_id"]) == (
        400000, "week-2", "product-a",
    )  # fmt: skip
    assert order["approval_id"] == ""  # the owner wrote that this order does not need it
    assert rehearsal.stage("p1") == "pilot_ordered"
    assert "$4,000" in world.texts_to("p1_cto")[0]


def test_the_repeated_event_gets_the_first_answer_and_does_nothing(rehearsal, replay) -> None:
    assert replay["again"] == replay["p1"]
    assert len(rehearsal.world.orders) == len(rehearsal.world.bookings) == 1


def test_the_opt_out_is_recorded_and_nobody_writes_to_them(rehearsal, replay) -> None:
    assert set(rehearsal.world.opted_out) == {"p2_ops"}
    assert rehearsal.stage("p2") == "opted_out"
    after = [m for m in rehearsal.world.sent if m["to"] == "p2_ops" and m["day"] >= 2]
    assert after == []


def test_the_missing_capability_is_declined_and_handed_over(rehearsal, replay) -> None:
    assert rehearsal.stage("p3") == "handed_to_owner"
    assert "air-gapped" in rehearsal.world.leads["p3"]["reason"]
    reply = rehearsal.world.texts_to("p3_sec")[-1]
    assert "We do not offer on-premises or air-gapped deployment" in reply


def test_the_new_price_reaches_the_crm_and_the_owner(rehearsal, replay) -> None:
    assert rehearsal.world.policy == {"price": 450000, "size": 0}
    assert rehearsal.book().prices["product-a/pilot"] == 450000
    assert any(dollars(450000) in m["text"] for m in rehearsal.world.sent if m["to"] == "p_owner")


def test_the_owner_side_was_asked_what_the_pages_leave_out(rehearsal, replay) -> None:
    asked = {person for person, _ in rehearsal.world.asked}
    assert {"p_owner", "p1_cto", "p3_sec"} <= asked
    assert ("p_owner", "What mechanics does this rehearsal test?") in rehearsal.world.asked


def test_messages_went_out_in_every_phase(rehearsal, replay) -> None:
    days = {m["day"] for m in rehearsal.world.sent}
    assert {1, 3, 4, 5} <= days
