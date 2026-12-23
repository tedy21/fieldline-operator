from typing import Any

import pytest

from fieldline_operator.common import new_id
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.policy.content import is_opt_out
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part, PolicyDecision
from fieldline_operator.registry.catalog import Decision


def decide(
    h: Any, *parts: Part, address: str = "ana@acme.sim.test", **extra: Any
) -> PolicyDecision:
    contact = h.contact(address)
    kind = extra.pop("kind", ActionKind.SEND_MESSAGE)
    with h.op.db.transaction() as conn:
        return h.op.policy.decide_outbound(
            conn,
            TraceContext(new_id("trc"), "run-1"),
            OutboundRequest(kind, contact.contact_id, "i", parts, **extra),
        )


CLAIM = Part.claim("dh-c1")


@pytest.mark.parametrize(
    ("parts", "decision", "rule"),
    [
        ((CLAIM,), "ALLOW_AND_NOTIFY", "R10"),
        ((Part.template("reply-acknowledgement"), CLAIM), "ALLOW_AND_NOTIFY", "R10"),
        ((Part.claim("dh-c5"),), "DENY", "R08"),  # evidence only partial
        ((Part.claim("dh-c2"),), "DENY", "R08"),  # proven, but wording not approved
        ((Part.claim("made-up"),), "DENY", "R08"),
        ((CLAIM, Part.claim("made-up")), "DENY", "R08"),
        ((Part.free_text("See you on Tuesday"),), "REQUIRE_APPROVAL", "R09"),
        ((CLAIM, Part.free_text("See you on Tuesday")), "REQUIRE_APPROVAL", "R09"),
        ((Part.free_text("Our harness never fails"),), "DENY", "R08"),
        ((Part.free_text("It integrates with Java"),), "DENY", "R08"),
        ((Part.price("dh-pilot"),), "REQUIRE_APPROVAL", "R06"),
        ((Part.price("dh-per-change"),), "DENY", "R20"),  # unknown price
        ((Part.free_text("It costs 90 euros"),), "DENY", "R20"),
        ((Part.free_text("We can do $5"),), "DENY", "R20"),
        ((Part.discount("dh-pilot", 10),), "REQUIRE_APPROVAL", "R07"),
        ((Part.discount("dh-per-change", 10),), "DENY", "R20"),
        ((Part.discount("dh-pilot", 101),), "DENY", "R22"),
        ((Part.template("missing"),), "DENY", "R22"),
        ((Part.free_text("  "),), "DENY", "R22"),
        ((), "DENY", "R22"),
    ],
)
def test_message_decisions(h, parts: tuple[Part, ...], decision: str, rule: str) -> None:
    result = decide(h, *parts)
    assert (result.decision, result.rule_id) == (decision, rule)
    assert result.reason
    assert result.trace_id.startswith("trc_")
    assert result.required_approval == ("owner" if decision == "REQUIRE_APPROVAL" else None)


def test_discount_in_free_text_is_reported(h) -> None:
    result = decide(h, Part.free_text("I will ask about a discount"))
    assert result.decision is Decision.REQUIRE_APPROVAL
    assert "R07" in result.matched_rules


def test_pilot_orders_need_approval_and_a_real_product(h) -> None:
    order = {"kind": ActionKind.PILOT_ORDER}
    assert decide(h, **order, product_id="delivery-harness").rule_id == "R14"
    assert decide(h, **order, product_id="nope").denied


def test_real_addresses_are_refused(h) -> None:
    for address in ("ana@example.com", "ana@sim.test.example.com"):
        assert decide(h, CLAIM, address=address).rule_id == "R01"


def test_a_future_price_cannot_be_quoted_yet(h) -> None:
    assert decide(h, Part.price("dh-pilot")).needs_approval
    h.clock.advance(days=-60)
    assert decide(h, Part.price("dh-pilot")).denied


def test_an_action_without_a_rule_is_refused(h) -> None:
    with h.op.db.transaction() as conn:
        result = h.op.policy.decide_internal(conn, TraceContext("t"), "database.drop")
    assert (result.decision, result.rule_id) == (Decision.DENY, "R22")
    assert decide(h, CLAIM, kind=ActionKind.MODEL_CALL).denied


def test_a_missing_rule_is_a_refusal_not_a_permission(h) -> None:
    with h.op.db.transaction() as conn:
        conn.execute("DELETE FROM registry_entries WHERE kind = 'rule' AND entry_id = 'R10'")
    result = decide(h, CLAIM)
    assert result.denied
    assert "no rule for approved_reply" in result.reason


@pytest.mark.parametrize(
    "text",
    [
        "Unsubscribe", "please UNSUBSCRIBE me", "STOP", "stop.", "I want to opt out", "opt-out pls",
        "Please stop emailing me", "Don't contact me again", "Don\u2019t ever write to us",
        "Remove me from your list", "take us off this list", "Leave me alone", "No more emails",
        "un\u200bsubscribe", "Please take me\noff your list", "Thanks.\nStop\nAna",
        "D\u00e9sabonnez-moi", "Ne me contactez plus", "No me contacte m\u00e1s", "Bitte abmelden",
    ],
)  # fmt: skip
def test_opt_out_wording_is_recognised(text: str) -> None:
    assert is_opt_out(text)


@pytest.mark.parametrize(
    "text",
    ["Tell me more", "Can we talk on Tuesday?", "How do you stop a bad release?", "Not this month"],
)
def test_ordinary_replies_are_not_opt_outs(text: str) -> None:
    assert not is_opt_out(text)
