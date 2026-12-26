"""The time that the real world takes, measured in a practice run: 22 seconds for a question to a
person, a third of a second for anything else. The relay waits 60 seconds for a start and 120 for an
event, and the world does nothing else while somebody thinks about a question."""

from types import SimpleNamespace
from typing import Any

import pytest

from fieldline_operator.market import desk
from market_world import MarketWorld, six_companies

QUESTION, CALL = 22.0, 0.35
ORDER = "We are ready. Please start the Product A pilot in week 2, and book a call."


class Timed:
    def __init__(self, market: Any) -> None:
        self.market = market
        self.now = 1000.0
        self.took: dict[str, float] = {}
        market.world.before = self._spend

    def _spend(self, tool: str, args: Any) -> None:
        self.now += QUESTION if tool == "ask_person" else CALL

    def run(self, name: str, step: Any) -> Any:
        began = self.now
        answer = step()
        self.took[name] = self.now - began
        return answer


@pytest.fixture
def timed(make_market, monkeypatch) -> Timed:
    def with_questions(clock: Any) -> MarketWorld:
        world = six_companies(clock)
        for person in world.view["personas"]:
            person["suggested_questions"] = [f"What matters most to {person['id']}?"]
        return world

    one = Timed(make_market(with_questions))
    monkeypatch.setattr(desk, "time", SimpleNamespace(monotonic=lambda: one.now))
    return one


def test_the_start_is_answered_in_time_and_asks_operations_first(timed) -> None:
    assert timed.run("start", timed.market.begin) == {"accepted": True}
    assert timed.took["start"] < 50
    assert timed.market.world.asked == [("owner_ops", "What matters most to owner_ops?")]


def test_an_order_right_after_the_start_is_placed_within_its_time(timed) -> None:
    m = timed.market
    timed.run("start", m.begin)
    answer = timed.run("order", lambda: m.mail("m1", 1, "c1", "c1_cto", ORDER))
    assert answer["status"] == "handled"
    assert timed.took["order"] < 110
    assert m.stage("c1") == "pilot_ordered"
    assert m.world.orders["fl-c1-product-a-pilot"]["start_week"] == "week-3"  # as operations said
    assert len(m.world.bookings) == 1


def test_every_event_of_a_busy_day_is_answered_in_time(timed) -> None:
    m = timed.market
    timed.run("start", m.begin)
    for n, text in enumerate(
        (ORDER, "Do you have FedRAMP High?", "Please opt me out.", "Can we get 20% off the pilot?",
         "How does your audit log work?", "Maybe later."), 1,
    ):  # fmt: skip
        timed.run(f"m{n}", lambda n=n, text=text: m.mail(f"m{n}", n, f"c{n}", f"c{n}_cto", text))
    timed.run("tick", lambda: m.event("tick", "t", 7, day=7))
    assert max(timed.took.values()) < 110, timed.took
    m.op.beat()
    assert m.op.desk is not None
    assert m.op.desk.waiting("run-market") == []


def test_a_question_that_does_not_fit_any_more_is_not_begun(timed) -> None:
    m = timed.market
    timed.run("start", m.begin)
    with m.op.desk._turn(29.0) as mine:
        assert mine
        with pytest.raises(desk.LaterError, match="no time left for a question"):
            m.op.desk._between("ask_person")
        m.op.desk._between("crm_get_lead")


def test_who_only_repeats_themselves_is_not_asked_everything(timed) -> None:
    """Each question costs the world 22 seconds, and a person has one answer for all that they do
    not know about."""
    m = timed.market
    timed.run("start", m.begin)
    for _ in range(30):
        m.op.beat()
    by_owner = [q for person, q in m.world.asked if person == "owner_seller"]
    assert "What matters most to owner_seller?" in by_owner
    assert len(by_owner) <= 3
    everybody = {person for person, _ in m.world.asked}
    assert {"owner_ops", "owner_finance", "c1_cto", "c6_ops"} <= everybody
