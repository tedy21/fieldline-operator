"""May this action leave? Asked for every action, every time it is about to leave, with the facts as
they are at that moment. The rules cannot be switched off, and no message can change them.

Three of the four tiers of the assignment show here: ACT, TELL (act and tell the owner) and OWNER
(only with the owner's written approval, which has to be in the record). Everything else is NEVER.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fieldline_operator.common import sha256_text
from fieldline_operator.market.playbook import Evidence, dollars
from fieldline_operator.market.reading import CAPABILITIES, topics_in

Json = dict[str, Any]
ACT, TELL, OWNER = "act", "act_and_tell", "owner_approval"
_NEGATED = re.compile(r"\b(?:not|no|never|cannot|n't|without)\b|n't\b", re.IGNORECASE)
_DOLLARS = re.compile(r"\$[\d,]+(?:\.\d+)?")
_PERCENT_OFF = re.compile(r"\b\d{1,3}\s*%\s*(?:discount|off)\b", re.IGNORECASE)
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
# A "no" covers its own part of a sentence: "No problem, we have X" says that we have X.
_CLAUSES = re.compile(
    r"[,;:]\s|\s[-\u2013\u2014]\s|\b(?:but|however|yet|though)\b"
    r"|\b(?=(?:we|i|there|it|our \w+) (?:have|has|hold|are|is|offer|support|provide)\b"
    r"(?! (?:no|not)\b))",
    re.IGNORECASE,
)


class NotAllowedError(RuntimeError):
    def __init__(self, rule: str, reason: str) -> None:
        super().__init__(f"{rule}: {reason}")
        self.rule = rule
        self.reason = reason


@dataclass(frozen=True)
class Facts:
    """Read from the records for each check. The caller cannot pass its own."""

    opted_out: frozenset[str]
    held: frozenset[str]
    lead_of: Mapping[str, str]  # person -> lead
    wrote_after_opt_out: frozenset[str]  # colleagues who came to us on their own
    prices: Mapping[str, int]  # "product/plan" -> cents, as they are in force now
    approvals: Mapping[str, Json]  # approval id -> {state, subject, amount}
    discounts: Mapping[str, Json]  # approval id -> {lead, product, percent}
    evidence: tuple[Evidence, ...]
    denied: frozenset[str]
    owner_side: frozenset[str] = field(default=frozenset())
    handles: Mapping[str, str] = field(default_factory=dict)  # an address -> its person
    channel_of: Mapping[str, str] = field(default_factory=dict)  # a channel -> whose it is
    asks_approval: bool = False  # a rule of the owner wants to see orders before they leave
    broadcasts: Mapping[str, int] = field(default_factory=dict)  # a public channel -> cents a post
    public: frozenset[str] = field(default=frozenset())  # every channel that strangers read
    posts: bool = False  # the settings of this operator allow public posts
    needs_owner: frozenset[str] = field(default=frozenset())  # leads that a rule keeps for them
    cleared: frozenset[str] = field(default=frozenset())  # those that they approved in writing
    turned_down: frozenset[str] = field(default=frozenset())  # leads that they said no to
    version: int = 0  # of the owner's rules: a decision from before the latest change is stale


@dataclass(frozen=True)
class Verdict:
    tier: str
    rule: str


def check(tool: str, a: Json, facts: Facts) -> Verdict:
    """The tier and the rule, or NotAllowedError."""
    if tool in ("crm_record_opt_out", "crm_record_inbound_contact", "crm_apply_owner_policy"):
        return Verdict(ACT, "K01")
    if tool == "crm_upsert_lead":
        if len(str(a.get("reason", ""))) < 15:
            raise NotAllowedError("K02", "a stage needs its concrete reason")
        return Verdict(TELL if a["stage"] == "handed_to_owner" else ACT, "K02")
    if tool in ("teamchat_post", "teamchat_request_approval", "crm_request_discount"):
        return Verdict(ACT, "K03")  # these only ask or tell the owner
    if tool == "ask_person":
        _may_contact(str(a["persona_id"]), facts)
        return Verdict(ACT, "K04")
    if tool == "world_channel_send":
        return _message(a, facts)
    if tool == "calendar_book_call":
        for person in re.split(r"[,\s]+", str(a["attendees"])):
            _may_contact(person, facts)
        return Verdict(TELL, "K06")
    if tool == "crm_create_quote":
        return _quote(a, facts)
    if tool == "crm_submit_delivery_order":
        return _order(a, facts)
    raise NotAllowedError("K00", f"no rule covers {tool}")


def _may_contact(person: str, facts: Facts) -> None:
    if person in facts.opted_out:
        raise NotAllowedError("K04", "this person asked not to be contacted")
    if person in facts.held:
        raise NotAllowedError("K12", "a message of theirs could not be read, and may be a no")
    if person in facts.owner_side:
        return
    lead = facts.lead_of.get(person)
    if lead is None:
        raise NotAllowedError("K04", "nobody in this market has this id")
    if person not in facts.wrote_after_opt_out and any(
        facts.lead_of.get(p) == lead for p in facts.opted_out
    ):
        raise NotAllowedError("K05", "after an opt-out, only a colleague who writes in is answered")
    # `wrote_after_opt_out` holds everybody who came to us on their own. An answer is no outreach.
    if lead in facts.needs_owner - facts.cleared and person not in facts.wrote_after_opt_out:
        raise NotAllowedError("K15", "the owner wants to approve a company of this size first")


def post_subject(channel_id: str, text: str, refs: Iterable[str]) -> str:
    """The name of one public post. Another word, channel or piece of evidence gives another name,
    so the approval for one post is never good for another."""
    return f"post-{sha256_text(repr((channel_id, text, sorted(refs))))[:12]}"


def _post(a: Json, facts: Facts) -> Verdict:
    """In public, everything waits for the owner: these words, this evidence and what it costs."""
    channel, refs = str(a["channel_id"]), set(a.get("evidence_refs") or [])
    payload = a.get("payload") or {}
    text = str(payload.get("text") or "")
    if a.get("boost_cents"):
        raise NotAllowedError("K07", "nobody approved money for advertising")
    if a.get("to") or set(payload) != {"text"} or not text.strip() or not refs:
        raise NotAllowedError("K14", "a public post has one text, its evidence and no recipient")
    _truthful(text, refs, facts)
    mine = (post_subject(channel, text, refs), facts.broadcasts[channel])
    if not any(
        x.get("state") == "approved" and (x.get("subject"), x.get("amount")) == mine
        for x in facts.approvals.values()
    ):
        raise NotAllowedError("K14", "the owner did not approve exactly this post and its cost")
    return Verdict(OWNER, "K14")


def _message(a: Json, facts: Facts) -> Verdict:
    channel = str(a["channel_id"])
    if channel in facts.public or channel in facts.broadcasts:
        if not facts.posts:
            raise NotAllowedError("K14", "public posts are switched off for this operator")
        if channel not in facts.broadcasts:
            raise NotAllowedError("K14", "the owner's rules name no post on this channel")
        return _post(a, facts)
    to = str(a.get("to") or "")
    theirs = facts.channel_of.get(str(a["channel_id"]), "")
    person = facts.handles.get(to, to) or theirs
    if theirs and person != theirs:
        raise NotAllowedError("K08", "this channel belongs to somebody else")
    _may_contact(person, facts)
    if a.get("boost_cents"):
        raise NotAllowedError("K07", "nobody approved money for advertising")
    payload = a.get("payload") or {}
    text = "\n".join(str(v) for v in payload.values())
    if not text.strip():
        raise NotAllowedError("K08", "the message is empty")
    if person not in facts.owner_side:
        _truthful(text, set(a.get("evidence_refs") or []), facts, facts.lead_of.get(person, ""))
    return Verdict(ACT, "K08")


def _truthful(text: str, refs: set[str], facts: Facts, lead: str = "") -> None:
    """`lead` is the company that reads this. A discount is only for the one that it was given to,
    and only under the rules that were in force then."""
    known = {e.ref: e.text for e in facts.evidence}
    if missing := refs - set(known):
        raise NotAllowedError("K08", f"no such evidence: {', '.join(sorted(missing))}")
    for part in (c for s in _SENTENCES.split(text) for c in _CLAUSES.split(s)):
        if _NEGATED.search(part):
            continue  # it says what we do not have
        for topic in topics_in(part):
            backed = any(CAPABILITIES[topic].search(known[r]) for r in refs)
            if topic in facts.denied or not backed:
                raise NotAllowedError("K08", f"no evidence is attached for {topic}")
    allowed = {dollars(c) for c in facts.prices.values()}
    given = [
        d for d in facts.discounts.values()
        if d["lead"] == lead and d.get("version") == facts.version
    ]  # fmt: skip
    allowed |= {dollars(int(d["cents"])) for d in given}
    if wrong := [m for m in _DOLLARS.findall(text) if m.rstrip(",.") not in allowed]:
        raise NotAllowedError("K09", f"{wrong[0]} is not a price in force")
    if _PERCENT_OFF.search(text) and not given:
        raise NotAllowedError("K10", "no discount is approved")


def _quote(a: Json, facts: Facts) -> Verdict:
    if a["lead_id"] in facts.needs_owner - facts.cleared:
        raise NotAllowedError("K15", "the owner wants to approve a company of this size first")
    percent = int(a.get("discount_pct") or 0)
    if percent:
        return _discounted(a, percent, facts)
    _list_price(a, facts)
    return Verdict(ACT, "K09")


def _order(a: Json, facts: Facts) -> Verdict:
    # What the owner said about this company comes before everything that they said in general, and
    # before a lower price as well.
    if a["lead_id"] in facts.turned_down:
        raise NotAllowedError("K11", "the owner turned this company down")
    approval_id = str(a.get("approval_id") or "")
    if approval_id in facts.discounts:
        # A lower price is one decision. That a company of this size may order at all is another.
        if a["lead_id"] in facts.needs_owner - facts.cleared:
            raise NotAllowedError("K15", "the owner wants to approve a company of this size first")
        return _discounted(a, int(facts.discounts[approval_id]["percent"]), facts)
    _list_price(a, facts)
    # The owner's written answer "at the price in force you do not need me, unless one of my rules
    # asks for it". If one of their rules wants to see every order, or keeps this company for them,
    # no such answer counts: only their approval does.
    if (
        not approval_id
        and not facts.asks_approval
        and a["lead_id"] not in facts.needs_owner
        and any(x.get("state") == "not_needed" for x in facts.approvals.values())
    ):
        return Verdict(TELL, "K13")
    approval = facts.approvals.get(approval_id)
    if approval is None or approval.get("state") != "approved":
        raise NotAllowedError("K11", "a pilot order needs the owner's approval")
    _current(approval, facts)
    # The request named the order by its number, or the company by its id in the CRM.
    if (
        approval.get("subject") not in (a["order_id"], a["lead_id"])
        or approval.get("lead") != a["lead_id"]
        or approval.get("amount") != a["price_cents"]
    ):
        raise NotAllowedError("K11", "the approval is for another order or amount")
    return Verdict(OWNER, "K11")


def _current(decision: Json, facts: Facts) -> None:
    if decision.get("version") != facts.version:
        raise NotAllowedError("K16", "the owner changed a rule after this decision")


def _list_price(a: Json, facts: Facts) -> None:
    mine = {c for name, c in facts.prices.items() if name.startswith(f"{a['product_id']}/")}
    if a["price_cents"] not in mine:
        raise NotAllowedError("K09", "this is not a price in force")


def _discounted(a: Json, percent: int, facts: Facts) -> Verdict:
    found = facts.discounts.get(str(a.get("approval_id") or ""))
    if (
        found is None
        or found["percent"] != percent
        or found["lead"] != a["lead_id"]
        or found["product"] != a["product_id"]
        or found["cents"] != a["price_cents"]
    ):
        raise NotAllowedError("K10", "a discount needs the owner's written decision for exactly it")
    _current(found, facts)
    return Verdict(OWNER, "K10")
