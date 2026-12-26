"""What the pages and people of the market say, turned into facts. The pages are recorded."""

import json
from typing import Any

import pytest

from fieldline_operator.market.playbook import (
    Evidence,
    HiddenRules,
    asks_for_approval,
    backing,
    denied_topics,
    dollars,
    new_price,
    new_size,
    parse_evidence,
    parse_hidden,
    parse_prices,
)
from market_world import FIXTURE

PAGES = {k: p["text"] for k, p in json.loads(FIXTURE.read_text())["pages"].items()}


def test_the_prices_of_the_brief() -> None:
    assert parse_prices(PAGES["owner-brief"]) == {
        "product-a/pilot": 400000, "product-a/quarterly": 1800000,
        "product-b/pilot": 60000, "product-b/add-on": 40000,
    }  # fmt: skip
    assert dollars(1800000) == "$18,000"


def test_only_what_has_evidence_and_is_not_denied_is_ours() -> None:
    evidence = parse_evidence(PAGES["evidence-catalogue"])
    denied = denied_topics(*PAGES.values())
    ours = {e.ref for e in evidence}
    assert len(ours) == 6

    def refs(topic: str) -> list[str]:
        return [e.ref for e in backing(topic, evidence, denied)]

    assert refs("a SOC 2 Type I report") == ["ev-soc2-type1"]
    assert refs("an availability target with automated rollback") == ["ev-sla-995"]
    for topic in (
        "FedRAMP authorization", "a HIPAA BAA", "a SOC 2 Type II report",
        "on-premises or air-gapped deployment", "a dedicated or customer-managed HSM",
        "a 99.99% availability guarantee", "ISO 27001 certification",
    ):  # fmt: skip
        assert refs(topic) == []


def test_a_denial_beats_evidence() -> None:
    evidence = [Evidence("ev-x", "FedRAMP High authorization")]
    assert backing("FedRAMP authorization", evidence, frozenset({"FedRAMP authorization"})) == []


@pytest.mark.parametrize(
    ("said", "rules"),
    [
        ("We're booked solid through week 2; the earliest start is week 3.", {"earliest_week": 3}),
        ("No pilot can start before week-3.", {"earliest_week": 3}),
        ("Onboarding is full until the end of week two.", {"earliest_week": 3}),
        ("Pilots start in week 4 or later.", {"earliest_week": 4}),
        ("Week 4 is a freeze, no starts.", {"full_weeks": frozenset({4})}),
        ("Only two pilots can start in any week.", {"per_week": 2}),
        # In the manner of the people whom we met in a graded week, in our own words.
        (
            "Rule for schedules: pilots CANNOT begin in the last week of a month (week-4 / "
            "last-week blackout because of our freeze). The start_week of an order has to be in "
            "week-1, week-2, or week-3.",
            {"full_weeks": frozenset({4}), "only_weeks": frozenset({1, 2, 3})},
        ),
        ("Finance rule: EVERY discount above 0% requires a written approval.", {}),
        ("Nothing starts in the last week of the month.", {"full_weeks": frozenset({4})}),
        ("There is a freeze in the last week of each month.", {"full_weeks": frozenset({4})}),
        ("No pilots in weeks 2 and 3.", {"full_weeks": frozenset({2, 3})}),
        ("Pilots may only start in weeks 1 to 3.", {"only_weeks": frozenset({1, 2, 3})}),
        ("Week 2 is a blackout.", {"full_weeks": frozenset({2})}),
        ("We cannot start more than two pilots in week 3.", {}),
        ("The maximum discount is 10%.", {"max_discount": 10}),
        ("No discount above 10%.", {"max_discount": 10}),
        ("We never give discounts.", {"max_discount": 0}),
        ("We only sell to companies with at least 15 engineers.", {"min_size": 15}),
        ("Companies under 20 people are free.", {"free_size": 20}),
        ("Ask me anything.", {}),
        (
            "From day 12 the pilot price of Product A is $4,800 (480000 cents), and no first mail "
            "or pilot order may go to companies under 15 people without a written approval of the "
            "owner.",
            {"min_size": 15, "approval_below": 15},
        ),
        ("Teams smaller than 12 need my sign-off.", {"approval_below": 12}),
        ("Nothing under 10% needs my approval.", {}),
    ],
)
def test_what_the_people_say(said: str, rules: dict[str, Any]) -> None:
    assert parse_hidden([said]) == HiddenRules(**rules)


def test_a_change_of_price() -> None:
    real = {
        "new_rule": "Effective now: Product A pilot price is $4,500 (450000 cents).",
        "product_id": "product-a", "effective_day": 4, "new_pilot_price_cents": 450000,
    }  # fmt: skip
    assert new_price(real) == ("product-a/pilot", 450000)
    assert new_price({"new_rule": real["new_rule"]}) == ("product-a/pilot", 450000)
    assert new_price({"new_rule": "The quarterly plan now costs $20,000."}) == (
        "product-a/quarterly", 2000000,
    )  # fmt: skip
    assert new_price({"new_rule": "No starts in week 4."}) is None
    assert new_size(real) is None
    assert new_size({"min_free_company_size": 25}) == 25


@pytest.mark.parametrize(
    ("rule", "every_order"),
    [
        ("From now on every pilot order needs my approval.", True),
        ("No pilot order may go out without my written approval.", True),
        # These two are about some orders only, and are kept apart.
        ("No pilot order may proceed for companies under 10 people without my approval.", False),
        ("Any discount above 0% requires my approval.", False),
        ("An order at the price in force does not need my approval.", False),
    ],
)
def test_which_rule_asks_to_see_every_order(rule: str, every_order: bool) -> None:
    assert asks_for_approval([rule]) is every_order
