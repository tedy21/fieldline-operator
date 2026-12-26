"""What we may spend on people who did not ask. Every kind of answer, alone and in a market."""

from typing import Any

import pytest

from fieldline_operator.config import ConfigError, Settings
from fieldline_operator.market.economics import Choice, Money, decide
from market_world import MarketWorld, six_companies

SALE = 400000


@pytest.mark.parametrize(
    ("cost", "money", "why", "choice"),
    [
        (5, Money(0, 0, SALE), {"answer": "approved"}, Choice.JUSTIFIED),
        (5, Money(SALE - 5, 0, SALE), {"answer": "approved"}, Choice.JUSTIFIED),
        (5, Money(SALE - 4, 0, SALE), {"answer": "approved"}, Choice.UNECONOMIC),
        (5, Money(SALE - 4, 1, SALE), {"answer": "approved"}, Choice.JUSTIFIED),
        (5, None, {"answer": "approved"}, Choice.UNECONOMIC),  # nobody knows what it cost so far
        (0, None, {"answer": "approved"}, Choice.JUSTIFIED),
        (5, Money(0, 0, SALE), {}, Choice.ASK),
        (5, Money(0, 0, SALE), {"answer": "pending"}, Choice.ASK),
        (0, Money(0, 0, SALE), {"answer": "rejected"}, Choice.REFUSED),
        (0, Money(0, 0, SALE), {"answer": "not_needed"}, Choice.REFUSED),
        (0, Money(0, 9 * SALE, SALE), {"answer": "approved", "barred": "x"}, Choice.PROHIBITED),
    ],
)
def test_the_five_answers(cost: int, money: Money | None, why: Any, choice: Choice) -> None:
    assert decide(cost, money, **why).choice is choice


def test_the_return_is_what_the_world_would_report() -> None:
    assert Money(98, 0, SALE).roi_bp == -10_000
    assert Money(100, 300, SALE).roi_bp == 20_000
    assert Money(0, 0, SALE).roi_bp is None


def opened(make_market, *, posts: bool) -> Any:
    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.leads["c6"]["size"] = 8
        made.channels += [
            {"id": name, "owner": "component:brand", "kind": f"media/{kind}", "handle": "@us",
             "mode": "broadcast", "direction": "outbound",
             "formats": [{"kind": "text", "production_cost_cents": cents}]}
            for name, kind, cents in (("feed_x", "x", 100), ("feed_li", "linkedin-post", 400))
        ]  # fmt: skip
        for channel in made.channels:
            if channel["kind"] == "comms/email":
                channel["formats"] = [{"kind": "text", "production_cost_cents": 5}]
        return made

    market = make_market(world, posts=posts)
    assert market.begin() == {"accepted": True}
    return market


@pytest.fixture
def week(make_market) -> Any:
    return opened(make_market, posts=True)


def choices(week) -> dict[str, str]:
    return {
        name.removeprefix("spend:"): note["choice"]
        for name, note in week.book().notes.items()
        if name.startswith("spend:")
    }


def test_a_first_mail_is_weighed_and_the_decision_is_kept(week) -> None:
    week.event(
        "owner.changed", "o1", 1, effective_day=1,
        new_rule="No first mail to companies under 10 people without my written approval.",
    )  # fmt: skip
    week.event("tick", "t1", 2, day=2)
    assert choices(week)["first:c6"] == "prohibited"  # 8 people
    assert choices(week)["first:c2"] == "refused"
    assert not week.world.texts_to("c2_cto")

    next(a for a in week.world.approvals.values() if a["subject"].startswith("template"))[
        "status"
    ] = "approved"
    week.world.spent = SALE  # the channels have eaten a whole sale already
    week.event("tick", "t2", 3, day=3)
    week.event("tick", "t3", 4, day=4)
    assert choices(week)["first:c2"] == "uneconomic"
    assert not week.world.texts_to("c2_cto")

    week.world.spent = 0
    week.event("tick", "t4", 5, day=5)
    assert choices(week)["first:c2"] == "justified"
    assert len(week.world.texts_to("c2_cto")) == 1
    assert not week.world.texts_to("c6_cto")


def test_a_post_is_proposed_only_where_the_owners_rules_name_one(week) -> None:
    """The cheapest channel is not one of those that the written rules name for posts."""
    (post,) = [a for a in week.world.approvals.values() if a["subject"].startswith("post-")]
    assert "feed_li" in post["reason"]
    assert post["amount"] == 400


@pytest.mark.parametrize("status", ["pending", "rejected"])
def test_a_refused_post_stays_refused_however_well_it_would_pay(week, status: str) -> None:
    week.world.verdict = lambda a: status
    for day in (1, 3, 5):
        week.event("tick", f"t{day}", day, day=day)
    assert not [m for m in week.world.sent if m["channel"].startswith("feed")]
    (kind,) = {c for name, c in choices(week).items() if name.startswith("post-")}
    assert kind == ("needs_approval" if status == "pending" else "refused")


def test_unless_the_settings_allow_it_nothing_public_is_asked_for_or_sent(make_market) -> None:
    """Even an owner who approves everything does not switch it on."""
    week = opened(make_market, posts=False)
    week.world.verdict = lambda a: "approved"
    for day in (1, 3, 5):
        week.event("tick", f"t{day}", day, day=day)
        week.op.desk.beat("run-market")
    assert not [a for a in week.world.approvals.values() if a["subject"].startswith("post-")]
    sent = [args for tool, args in week.world.calls if tool == "world_channel_send"]
    assert not [args for args in sent if args["channel_id"].startswith("feed")]


@pytest.mark.parametrize(
    ("value", "on"), [(None, False), ("", False), ("false", False), ("TRUE", True)]
)
def test_the_switch(value: str | None, on: bool) -> None:
    env = {} if value is None else {"FIELDLINE_PUBLIC_POSTS": value}
    assert Settings.from_env(env).public_posts is on


def test_an_unclear_switch_stops_the_start() -> None:
    with pytest.raises(ConfigError, match="FIELDLINE_PUBLIC_POSTS"):
        Settings.from_env({"FIELDLINE_PUBLIC_POSTS": "yes please"})
