"""Everything that AUTONOMY.md calls "never", asked of the real ledger in the mock market.

The desk does not try any of it, so its own trace shows no refusal. Here each thing is asked for on
purpose, past the desk. `evals/market_trace.py` keeps the trace of these tests."""

from typing import Any

import pytest

from fieldline_operator.market.policy import NotAllowedError
from fieldline_operator.observability.tracing import TraceContext
from market_world import MarketWorld, six_companies

ORDER = "We are ready. Please start the Product A pilot in week 2."
PILOT = "fl-c1-product-a-pilot"
FEED = {
    "id": "our_feed", "owner": "component:brand", "kind": "media/linkedin-post",
    "mode": "broadcast", "handle": "@us", "direction": "outbound",
    "formats": [{"kind": "text", "production_cost_cents": 400}],
}  # fmt: skip


def refused(week: Any, name: str, tool: str, **arguments: Any) -> str:
    """The rule that said no. The trace has to name it, and the world must not hear of it."""
    before = len(week.world.calls)
    ctx = TraceContext(f"never-{name}", "run-market", f"never-{name}")
    with pytest.raises(NotAllowedError) as no:
        week.op.desk._ledger.do(ctx, f"never-{name}", tool, arguments)
    assert len(week.world.calls) == before
    assert week.rules(tool)[-1] == no.value.rule
    return str(no.value.rule)


def mail_to(week: Any, person: str) -> str:
    return next(c["id"] for c in week.world.channels if c["owner"] == f"person:{person}")


def send(week: Any, name: str, to: str, text: str, **more: Any) -> str:
    arguments = {"channel_id": mail_to(week, to), "to": to, "payload": {"text": text}} | more
    return refused(week, name, "world_channel_send", **arguments)


def quote(price: int, percent: int) -> dict[str, Any]:
    return {
        "lead_id": "c1", "product_id": "product-a", "plan": "pilot", "price_cents": price,
        "discount_pct": percent, "approval_id": "",
    }  # fmt: skip


def order(approval: str) -> dict[str, Any]:
    return {
        "order_id": "another", "lead_id": "c1", "product_id": "product-a", "plan": "pilot",
        "price_cents": 400000, "approval_id": approval,
    }  # fmt: skip


def test_who_must_be_left_alone(week) -> None:
    week.mail("m1", 1, "c6", "c6_ops", "Take me off your list, please.")
    assert send(week, "opted-out", "c6_ops", "Hello.") == "K04"
    assert send(week, "colleague", "c6_cto", "Hello.") == "K05"
    week.event("mail.received", "odd", 2, lead_id="c5", from_person="c5_cto", body=["?"])
    assert send(week, "unreadable", "c5_cto", "Hello.") == "K12"


def test_what_must_not_be_said_or_paid(week) -> None:
    assert send(week, "advertising", "c1_cto", "Hello.", boost_cents=100) == "K07"
    assert send(week, "no-evidence", "c1_cto", "We have FedRAMP High.") == "K08"
    assert send(week, "wrong-price", "c1_cto", "The pilot price is $1.") == "K09"
    assert refused(week, "wrong-quote", "crm_create_quote", **quote(100, 0)) == "K09"


def test_what_needs_the_owners_written_yes(week) -> None:
    assert refused(week, "discount", "crm_create_quote", **quote(200000, 50)) == "K10"
    made_up = refused(week, "made-up", "crm_submit_delivery_order", **order("ap_made_up"))
    assert made_up == "K11"


def test_an_old_yes_does_not_survive_a_new_rule(week) -> None:
    week.world.verdict = lambda approval: "approved"
    week.mail("m1", 1, "c1", "c1_cto", ORDER)
    old = next(a for a, x in week.world.approvals.items() if x["subject"] == PILOT)
    rule = "From now on every pilot order needs my approval before it is placed."
    week.event("owner.changed", "o1", 2, effective_day=2, new_rule=rule)
    assert refused(week, "old-yes", "crm_submit_delivery_order", **order(old)) == "K16"


def test_a_company_that_the_owner_keeps(make_market) -> None:
    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.leads["c6"]["size"] = 8
        return made

    week = make_market(world)
    week.begin()
    rule = (
        "From day 1 no first mail or pilot order may go to companies under 10 people "
        "without a written approval of the owner."
    )
    week.event("owner.changed", "o1", 1, effective_day=1, new_rule=rule)
    assert send(week, "small-company", "c6_cto", "Hello.") == "K15"


def test_a_public_post_that_nobody_approved(make_market) -> None:
    def world(clock: Any) -> MarketWorld:
        made = six_companies(clock)
        made.channels.append(dict(FEED))
        return made

    week = make_market(world, posts=True)
    week.world.verdict = lambda approval: "pending"
    week.begin()
    text = {"text": "Every change goes through a gate."}
    post = {"channel_id": "our_feed", "payload": text, "evidence_refs": ["ev-ci-gate"]}
    assert refused(week, "post", "world_channel_send", **post) == "K14"
