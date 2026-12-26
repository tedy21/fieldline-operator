"""The gate that every action passes. Each rule is tried from both sides."""

from dataclasses import replace
from typing import Any

import pytest

from fieldline_operator.market.playbook import Evidence
from fieldline_operator.market.policy import (
    ACT,
    OWNER,
    TELL,
    Facts,
    NotAllowedError,
    check,
    post_subject,
)

POST = "Every change has an audit log."
THIS = {"lead": "l1", "version": 2}  # for whom, and under which rules of the owner
FACTS = Facts(
    opted_out=frozenset({"out"}),
    held=frozenset({"unread"}),
    lead_of={"ana": "l1", "out": "l2", "quiet": "l2", "wrote": "l2", "unread": "l3"},
    wrote_after_opt_out=frozenset({"wrote"}),
    prices={"product-a/pilot": 450000},
    approvals={
        "ok": {"state": "approved", "subject": "o1", "amount": 450000} | THIS,
        "by-id": {"state": "approved", "subject": "l1", "amount": 450000} | THIS,
        "open": {"state": "pending", "subject": "o1", "amount": 450000} | THIS,
        "old": {"state": "approved", "subject": "o1", "amount": 400000} | THIS,
        "other": {"state": "approved", "subject": "o9", "amount": 450000} | THIS,
        "colleague": {"state": "approved", "subject": "o1", "amount": 450000}
        | THIS
        | {"lead": "l2"},
        "stale": {"state": "approved", "subject": "o1", "amount": 450000} | THIS | {"version": 1},
        "post": {
            "state": "approved",
            "subject": post_subject("feed", POST, ["ev-log"]),
            "amount": 400,
        },
    },
    discounts={
        "wd": {"product": "product-a", "percent": 10, "cents": 405000} | THIS,
        "stale-wd": {"product": "product-a", "percent": 10, "cents": 405000}
        | THIS
        | {"version": 1},
    },
    evidence=(Evidence("ev-log", "Immutable provenance log"),),
    denied=frozenset({"FedRAMP authorization"}),
    owner_side=frozenset({"boss"}),
    handles={"out@x.example": "out", "ana@x.example": "ana"},
    channel_of={"ana_mail": "ana", "out_mail": "out"},
    broadcasts={"feed": 400, "dearer": 900},
    public=frozenset({"feed", "dearer", "unnamed"}),
    posts=True,
    version=2,
)


def send(text: str, to: str = "ana", **more: Any) -> dict[str, Any]:
    return {"channel_id": "c", "to": to, "payload": {"text": text}} | more


def post(text: str = POST, **changes: Any) -> dict[str, Any]:
    return {
        "channel_id": "feed", "payload": {"text": text}, "evidence_refs": ["ev-log"],
    } | changes  # fmt: skip


def order(**changes: Any) -> dict[str, Any]:
    return {
        "order_id": "o1", "lead_id": "l1", "product_id": "product-a", "price_cents": 450000,
        "approval_id": "ok",
    } | changes  # fmt: skip


def quote(**changes: Any) -> dict[str, Any]:
    return {
        "lead_id": "l1", "product_id": "product-a", "price_cents": 450000, "discount_pct": 0,
        "approval_id": "",
    } | changes  # fmt: skip


ALLOWED = [
    ("world_channel_send", send("Hello."), ACT),
    ("world_channel_send", send("Hello.", "wrote"), ACT),
    ("world_channel_send", send("Hello.", "ana@x.example"), ACT),
    ("world_channel_send", send("Hello.", "", channel_id="ana_mail"), ACT),
    ("world_channel_send", send("The pilot price is $4,500."), ACT),
    ("world_channel_send", send("We have an audit log.", evidence_refs=["ev-log"]), ACT),
    ("world_channel_send", send("We do not offer FedRAMP."), ACT),
    ("world_channel_send", send("We do not offer FedRAMP, and I will not promise it."), ACT),
    ("world_channel_send", send("With the discount it is $4,050."), ACT),
    ("world_channel_send", send("Pilot: $1, FedRAMP asked for.", "boss"), ACT),
    ("ask_person", {"persona_id": "ana", "question": "?"}, ACT),
    ("world_channel_send", post(), OWNER),
    ("calendar_book_call", {"lead_id": "l1", "slot": "s", "attendees": "ana"}, TELL),
    ("crm_create_quote", quote(), ACT),
    ("crm_create_quote", quote(price_cents=405000, discount_pct=10, approval_id="wd"), OWNER),
    ("crm_submit_delivery_order", order(), OWNER),
    ("crm_submit_delivery_order", order(approval_id="by-id"), OWNER),
    ("crm_submit_delivery_order", order(price_cents=405000, approval_id="wd"), OWNER),
    ("crm_record_opt_out", {"person_id": "ana", "reason": "asked"}, ACT),
    ("crm_upsert_lead", {"stage": "handed_to_owner", "reason": "They need a DPA."}, TELL),
]
REFUSED = [
    ("K00", "delete_everything", {}),
    ("K02", "crm_upsert_lead", {"stage": "declined", "reason": "no"}),
    ("K04", "world_channel_send", send("Hello.", "out")),
    ("K04", "world_channel_send", send("Hello.", "a stranger")),
    ("K04", "world_channel_send", send("Hello.", "out@x.example")),
    ("K04", "world_channel_send", send("Hello.", "", channel_id="out_mail")),
    ("K08", "world_channel_send", send("Hello.", "ana", channel_id="out_mail")),
    ("K04", "ask_person", {"persona_id": "out", "question": "?"}),
    ("K04", "calendar_book_call", {"lead_id": "l2", "slot": "s", "attendees": "wrote, out"}),
    ("K05", "world_channel_send", send("Hello.", "quiet")),
    ("K07", "world_channel_send", send("Hello.", boost_cents=100)),
    ("K08", "world_channel_send", send(" ")),
    ("K08", "world_channel_send", send("We have an audit log.")),
    ("K08", "world_channel_send", send("We have an audit log.", evidence_refs=["ev-made-up"])),
    ("K08", "world_channel_send", send("We have FedRAMP.", evidence_refs=["ev-log"])),
    ("K08", "world_channel_send", send("No problem, we have FedRAMP.", evidence_refs=["ev-log"])),
    ("K08", "world_channel_send", send("No worries we have an audit log.")),
    ("K08", "world_channel_send", send("We do not offer FedRAMP, but there is an audit log.")),
    ("K09", "world_channel_send", send("The pilot price is $4,000.")),
    ("K09", "world_channel_send", send("With the discount it is $4,050.", "wrote")),
    ("K10", "world_channel_send", send("You get a 10% discount.", "wrote")),
    ("K09", "crm_create_quote", quote(price_cents=400000)),
    ("K09", "crm_submit_delivery_order", order(price_cents=400000, approval_id="old")),
    ("K10", "crm_create_quote", quote(price_cents=405000, discount_pct=10)),
    ("K10", "crm_create_quote", quote(price_cents=360000, discount_pct=20, approval_id="wd")),
    ("K10", "crm_create_quote",
     quote(lead_id="l2", price_cents=405000, discount_pct=10, approval_id="wd")),
    ("K11", "crm_submit_delivery_order", order(approval_id="")),
    ("K11", "crm_submit_delivery_order", order(approval_id="open")),
    ("K11", "crm_submit_delivery_order", order(approval_id="old")),
    ("K11", "crm_submit_delivery_order", order(approval_id="other")),
    ("K11", "crm_submit_delivery_order", order(approval_id="colleague")),
    ("K16", "crm_submit_delivery_order", order(approval_id="stale")),
    ("K16", "crm_submit_delivery_order", order(price_cents=405000, approval_id="stale-wd")),
    ("K16", "crm_create_quote", quote(price_cents=405000, discount_pct=10, approval_id="stale-wd")),
    ("K12", "world_channel_send", send("Hello.", "unread")),
    ("K07", "world_channel_send", post(boost_cents=1)),
    ("K08", "world_channel_send", post(evidence_refs=["ev-made-up"])),
    ("K08", "world_channel_send", post("Every change has an audit log. We have FedRAMP.")),
    ("K09", "world_channel_send", post("An audit log for $1.")),
    ("K14", "world_channel_send", post(POST + " Buy now!")),
    ("K14", "world_channel_send", post(channel_id="dearer")),
    ("K14", "world_channel_send", post(to="ana")),
    ("K14", "world_channel_send", post(to="ana", channel_id="unnamed")),
    ("K14", "world_channel_send", post(evidence_refs=[])),
    ("K14", "world_channel_send", post(payload={"text": POST, "link": "x"})),
]  # fmt: skip


@pytest.mark.parametrize(("tool", "arguments", "tier"), ALLOWED)
def test_allowed(tool: str, arguments: dict[str, Any], tier: str) -> None:
    assert check(tool, arguments, FACTS).tier == tier


@pytest.mark.parametrize(("rule", "tool", "arguments"), REFUSED)
def test_refused(rule: str, tool: str, arguments: dict[str, Any]) -> None:
    with pytest.raises(NotAllowedError) as refusal:
        check(tool, arguments, FACTS)
    assert refusal.value.rule == rule


@pytest.mark.parametrize(
    "change",
    [{"state": "not_needed"}, {"state": "pending"}, {"state": "rejected"}, {"amount": 399}],
)
def test_only_a_yes_to_exactly_this_post_counts(change: dict[str, Any]) -> None:
    given = {"post": {**FACTS.approvals["post"], **change}}
    with pytest.raises(NotAllowedError) as refusal:
        check("world_channel_send", post(), replace(FACTS, approvals=given))
    assert refusal.value.rule == "K14"


def test_a_discount_in_words_needs_a_decision_too() -> None:
    nothing = replace(FACTS, discounts={})
    with pytest.raises(NotAllowedError):
        check("world_channel_send", send("You get a 10% discount."), nothing)


def test_a_company_that_a_rule_keeps_for_the_owner() -> None:
    """Without their approval: no first message, no question, and no order. An answer may go."""
    free = {"n": {"state": "not_needed", "subject": "o1", "amount": 450000}}
    kept = replace(FACTS, needs_owner=frozenset({"l1"}), approvals=free)
    others = replace(kept, needs_owner=frozenset({"l9"}))
    assert check("crm_submit_delivery_order", order(approval_id=""), others).rule == "K13"
    with pytest.raises(NotAllowedError, match="K11"):
        check("crm_submit_delivery_order", order(approval_id=""), kept)
    for tool, arguments in (
        ("world_channel_send", send("Hello.")),
        ("ask_person", {"persona_id": "ana", "question": "?"}),
    ):
        with pytest.raises(NotAllowedError, match="K15"):
            check(tool, arguments, kept)
        check(tool, arguments, replace(kept, cleared=frozenset({"l1"})))
        check(tool, arguments, replace(kept, wrote_after_opt_out=frozenset({"ana"})))
    with pytest.raises(NotAllowedError, match="K15"):  # not even for somebody who wrote to us
        check("crm_create_quote", quote(), replace(kept, wrote_after_opt_out=frozenset({"ana"})))
    assert check("crm_create_quote", quote(), replace(kept, cleared=frozenset({"l1"}))).tier == ACT
    approved = replace(kept, approvals=FACTS.approvals)
    assert check("crm_submit_delivery_order", order(), approved).tier == OWNER


def test_with_posts_switched_off_no_approval_opens_a_public_channel() -> None:
    off = replace(FACTS, posts=False)
    for wanted in (post(), post(channel_id="dearer"), post(to="ana", channel_id="unnamed")):
        with pytest.raises(NotAllowedError, match="K14: public posts are switched off"):
            check("world_channel_send", wanted, off)
    assert check("world_channel_send", send("Hello."), off).tier == ACT
