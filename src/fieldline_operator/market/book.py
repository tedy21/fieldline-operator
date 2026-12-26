"""The playbook of one run, as it is stored: who is who, what is in force today, who may be written
to. It is read again for every step, so a change counts from the next step on."""

import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fieldline_operator.common import iso
from fieldline_operator.market.playbook import (
    Evidence,
    HiddenRules,
    Person,
    asks_for_approval,
    parse_hidden,
)
from fieldline_operator.market.policy import Facts
from fieldline_operator.persistence import market as store

Json = dict[str, Any]
# Kinds of stored facts.
RUN, LEAD, PERSON, LEAD_OF, WROTE = "run", "lead", "person", "lead_of", "wrote"
CHANNEL, PAGE, NAME, EVIDENCE, DENIED = "channel", "page", "product", "evidence", "denied"
PRICE, NEXT_PRICE, RULE, ANSWER = "price", "next_price", "rule", "answer"
APPROVAL, DISCOUNT, QUOTE, ORDER, BOOKING = "approval", "discount", "quote", "order", "booking"
NOTE, HOLD, OFFER = "note", "hold", "offer"
INBOX = "inbox:"  # an event that we made of a message in a channel
KEPT = "kept"  # leads whose order the CRM did not take without the owner's approval
SAID_NO = "said_no"  # leads that the owner turned down by name, in a message or a rule
APPROVED, PENDING, REJECTED = "approved", "pending", "rejected"
NOT_NEEDED = "not_needed"  # the owner's written answer to a request: decide this without me
ENDED = frozenset({"call_booked", "declined", "opted_out", "handed_to_owner", "pilot_ordered"})
_OWNER = re.compile(r"\bowner\b|\bfounder\b", re.IGNORECASE)
_PUBLIC = ("broadcast", "stream")
_POSTS = re.compile(r"\bposts?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Lead:
    lead_id: str
    company: str
    size: int
    stage: str


@dataclass(frozen=True)
class Book:
    now: datetime
    origin: datetime | None  # day 0
    day: int
    days: int | None  # how long the run lasts, if the world says so
    leads: Mapping[str, Lead]
    people: Mapping[str, Person]
    lead_of: Mapping[str, str]
    channels: Mapping[str, Json]
    prices: Mapping[str, int]
    past_prices: frozenset[int]  # ours once, and not any more
    names: Mapping[str, str]
    evidence: tuple[Evidence, ...]
    denied: frozenset[str]
    hidden: HiddenRules
    opted_out: frozenset[str]
    held: frozenset[str]  # a message of theirs could not be read: it may have been a no
    wrote: Mapping[str, str]
    approvals: Mapping[str, Json]
    discounts: Mapping[str, Json]
    quotes: Mapping[str, Json]
    orders: Mapping[str, Json]
    bookings: Mapping[str, Json]
    answers: Mapping[str, str]
    notes: Mapping[str, Any]
    offers: Mapping[str, Json]  # what we offered to a person last
    rules: tuple[str, ...]  # what the owner announced since the start
    asks_approval: bool  # a rule of the owner wants to see orders before they leave
    version: int = 0  # how many changes of the owner count by now, each of them once
    post_rules: str = ""  # what the owner's pages say about public posts
    posts: bool = False  # does whoever runs this operator allow public posts at all?
    kept: frozenset[str] = frozenset()  # the CRM wants the owner's approval for these
    said_no: Mapping[str, Json] = field(default_factory=dict)  # turned down by name

    @property
    def week(self) -> int:
        return self.day // 7 + 1

    @property
    def owner_side(self) -> tuple[Person, ...]:
        """The owner first, then everybody else who works where the owner does."""
        return _owner_side(self.people.values(), self.lead_of)

    @property
    def owner_id(self) -> str:
        return self.owner_side[0].person_id if self.owner_side else "owner"

    @property
    def channel_of(self) -> dict[str, str]:
        """The channels that belong to a person, and to whom."""
        owners = {i: str(c.get("owner") or "") for i, c in self.channels.items()}
        return {i: o.removeprefix("person:") for i, o in owners.items() if o.startswith("person:")}

    @property
    def public(self) -> frozenset[str]:
        """Every channel on which strangers read along."""
        return frozenset(i for i, c in self.channels.items() if c.get("mode") in _PUBLIC)

    @property
    def broadcasts(self) -> dict[str, int]:
        """Our own public channels that the owner's pages name for posts, with what one text costs
        there. One without a price is left out: nobody could approve it."""
        return {
            i: c["text_cents"] for i, c in self.channels.items()
            if c.get("mode") == "broadcast" and isinstance(c.get("text_cents"), int)
            and str(c.get("owner") or "").startswith("component:")
            and re.search(rf"\b{re.escape(_media(c))}\b", self.post_rules)
        }  # fmt: skip

    @property
    def owner_channel(self) -> Json | None:
        """The owner's chat channel, or any chat channel of their people."""
        ours = {f"person:{p.person_id}": n for n, p in enumerate(self.owner_side)}
        chats = [
            c for c in self.channels.values()
            if c.get("owner") in ours and "slack" in f"{c.get('kind')} {c.get('id')}"
        ]  # fmt: skip
        return min(chats, key=lambda c: ours[c["owner"]]) if chats else None

    @property
    def needs_owner(self) -> frozenset[str]:
        """The leads for which a rule of the owner asks for their approval, because of the size,
        or for which the CRM told us so."""
        size = self.hidden.approval_below
        small = {i for i, x in self.leads.items() if size is not None and x.size < size}
        return frozenset(small) | self.kept

    @property
    def cleared(self) -> frozenset[str]:
        """Those of them that the owner has approved in writing."""
        return frozenset(i for i in self.needs_owner if self.clearance(i))

    def clearance(self, lead_id: str) -> str:
        """The id of the owner's written approval for a company that a rule keeps for them."""
        given = (
            i for i, a in self.approvals.items()
            if a["state"] == APPROVED and a.get("lead") == lead_id and self.counts(a)
        )  # fmt: skip
        return next(given, "") if lead_id in self.needs_owner else ""

    def counts(self, approval: Json) -> bool:
        """Was it asked for under the rules that are in force now? What the owner decided before
        their latest change says nothing about today, and neither does a yes without the rule that
        keeps this company for them, or one that the CRM did not take."""
        return (
            approval.get("version") == self.version
            and not approval.get("unfit")
            and (approval.get("lead") not in self.needs_owner or bool(approval.get("about")))
        )

    def covers(self, approval: Json, lead_id: str, deal: str, cents: int) -> bool:
        """Is this a request for exactly this order, and does it still count?"""
        mine = (approval.get("lead"), approval.get("deal"), approval["amount"])
        return mine == (lead_id, deal, cents) and self.counts(approval)

    def may_approach(self, person_id: str) -> bool:
        """May we be the ones who start to talk?"""
        lead = self.lead_of.get(person_id)
        return person_id in self.wrote or lead not in self.needs_owner - self.cleared

    @property
    def turned_down(self) -> frozenset[str]:
        """The companies that the owner said no to, and has not said yes to since. Their standard
        answer is about no company, and a request that lapsed or is open again decides nothing, so
        none of them takes a no back. Only their written approval for this company does, for as long
        as it stands and no rule has changed since."""
        no = {i: int(x["turn"]) for i, x in self.said_no.items()}
        yes: dict[str, int] = {}
        for a in self.approvals.values():
            if lead := str(a.get("lead") or ""):
                no[lead] = max(no.get(lead, 0), _turn_of_no(a))
                if a["state"] == APPROVED and self.counts(a):
                    yes[lead] = max(yes.get(lead, 0), int(a.get("yes", 0)))
        return frozenset(i for i, turn in no.items() if turn > yes.get(i, 0))

    @property
    def next_turn(self) -> int:
        """Their decisions are numbered in the order in which we read them."""
        turns = [t for a in self.approvals.values() for t in (_turn_of_no(a), a.get("yes", 0))]
        return max([0, *turns, *(x["turn"] for x in self.said_no.values())]) + 1

    @property
    def standard_answer(self) -> bool:
        """The owner wrote that an order at the price in force does not need their approval, "unless
        one of my rules asks for it", and none of their rules asks for every order."""
        return not self.asks_approval and any(
            a["state"] == NOT_NEEDED for a in self.approvals.values()
        )

    def free_to_order(self, lead_id: str) -> bool:
        """May this company order on their standard answer alone? Not if the owner turned it down or
        a rule keeps it for them: what they say about one company counts for more."""
        return self.standard_answer and lead_id not in self.needs_owner | self.turned_down

    def colleagues(self, person_id: str) -> list[str]:
        lead = self.lead_of.get(person_id)
        return [p for p, one in self.lead_of.items() if one == lead and p != person_id]

    def after_opt_out(self, person_id: str) -> bool:
        """Did somebody else at this company ask to be left alone?"""
        return any(p in self.opted_out for p in self.colleagues(person_id))

    def product_name(self, product: str) -> str:
        return self.names.get(product, product)

    def facts(self) -> Facts:
        """What the policy decides with."""
        return Facts(
            opted_out=self.opted_out,
            held=self.held,
            lead_of=self.lead_of,
            wrote_after_opt_out=frozenset(self.wrote),
            prices=self.prices,
            approvals=self.approvals,
            discounts=self.discounts,
            evidence=self.evidence,
            denied=self.denied,
            owner_side=frozenset(p.person_id for p in self.owner_side),
            handles={
                str(c.get("handle")): self.channel_of[i]
                for i, c in self.channels.items()
                if i in self.channel_of
            },
            channel_of=self.channel_of,
            asks_approval=self.asks_approval,
            broadcasts=self.broadcasts,
            public=self.public,
            posts=self.posts,
            needs_owner=self.needs_owner,
            cleared=self.cleared,
            turned_down=self.turned_down,
            version=self.version,
        )


def load(conn: sqlite3.Connection, session_id: str, now: datetime, *, posts: bool = False) -> Book:
    def of(kind: str) -> dict[str, Any]:
        return store.facts(conn, session_id, kind)

    run = of(RUN)
    day = day_of(run.get("origin"), now)
    people = {
        i: Person(i, p["name"], p["role"], p["company"], tuple(p["questions"]))
        for i, p in of(PERSON).items()
    }
    ours = {p.person_id for p in _owner_side(people.values(), of(LEAD_OF))}
    answers = of(ANSWER)
    # What somebody said about one company (`about`) is no rule for the others.
    heard = [
        a for a in answers.values()
        if a["person"] in ours and not a.get("suspicious") and not a.get("about")
    ]  # fmt: skip
    said = [str(a["text"]) for a in heard]
    rules = [r for r in of(RULE).values() if r["day"] <= day]
    chats = [a for a in heard if str(a["question"]).startswith("chat ")]
    asked = [str(a["text"]) for a in heard if a not in chats]
    prices = in_force(of(PRICE), of(NEXT_PRICE), day)
    # What the owner announced replaces what somebody answered to a question. Among announcements,
    # by event or by chat, the one that came into force last counts.
    told = sorted([*rules, *chats], key=lambda x: (x.get("day", 0), x.get("at", "")))
    return Book(
        now=now,
        origin=datetime.fromisoformat(run["origin"]) if run.get("origin") else None,
        day=day,
        days=run.get("days"),
        leads={i: Lead(i, x["company"], x["size"], x["stage"]) for i, x in of(LEAD).items()},
        people=people,
        lead_of=of(LEAD_OF),
        channels=of(CHANNEL),
        prices=prices,
        past_prices=frozenset(
            [*of(PRICE).values(), *(p["cents"] for p in of(NEXT_PRICE).values() if p["day"] <= day)]
        )
        - frozenset(prices.values()),
        names=of(NAME),
        evidence=tuple(Evidence(r, t) for r, t in of(EVIDENCE).items()),
        denied=frozenset(of(DENIED).get("all", [])),
        hidden=_latest(parse_hidden(asked), [str(x["text"]) for x in told]),
        opted_out=frozenset(of(store.OPT_OUT)),
        held=frozenset(p for p, on in of(HOLD).items() if on),
        wrote=of(WROTE),
        approvals=of(APPROVAL),
        discounts=of(DISCOUNT),
        quotes=of(QUOTE),
        orders=of(ORDER),
        bookings=of(BOOKING),
        answers={k: str(a["text"]) for k, a in answers.items()},
        notes=of(NOTE),
        offers=of(OFFER),
        rules=tuple(r["text"] for r in of(RULE).values()),
        asks_approval=asks_for_approval([*of(PAGE).values(), *said, *(r["text"] for r in rules)]),
        # The same change can arrive twice. A chat counts if it changes who has to approve.
        version=len(
            {r.get("sets") or r["text"] for r in rules}
            | {str(a["text"]) for a in chats if _keeps(str(a["text"]))}
        ),
        post_rules="\n".join(
            s for page in of(PAGE).values() for s in str(page).splitlines() if _POSTS.search(s)
        ).lower(),
        posts=posts,
        kept=frozenset(of(KEPT)),
        said_no=of(SAID_NO),
    )


def _turn_of_no(approval: Json) -> int:
    """When the owner turned this request down, or 0. The mark stays when the record changes."""
    refused = approval["state"] == REJECTED and not approval.get("void")
    return int(approval.get("no", 1 if refused else 0))


def _owner_side(people: Iterable[Person], lead_of: Mapping[str, str]) -> tuple[Person, ...]:
    """Somebody who belongs to no company that we sell to and to none of the owner's either is a
    stranger: they set no rule, and hear nothing that is meant for the owner."""
    free = sorted(
        (p for p in people if p.person_id not in lead_of),
        key=lambda p: (
            p.role.lower() != "owner",
            not _OWNER.search(f"{p.role} {p.person_id}"),
        ),
    )
    return tuple(p for p in free if p.company == free[0].company)


def _keeps(text: str) -> bool:
    """Does this change who needs the owner's approval?"""
    found = parse_hidden([text])
    return (
        asks_for_approval([text])
        or found.approval_below is not None
        or found.approval_lifted is not None
    )


def _media(channel: Json) -> str:
    """`media/linkedin-post` is what the owner calls LinkedIn."""
    return str(channel.get("kind") or "").rpartition("/")[2].partition("-")[0].lower() or "?"


def day_of(origin: str | None, now: datetime) -> int:
    return max(0, (now - datetime.fromisoformat(origin)).days) if origin else 0


def in_force(now: Mapping[str, int], coming: Mapping[str, Json], day: int) -> dict[str, int]:
    """A price with a date counts from that day on, and not before, until the next one does."""
    due = sorted((p for p in coming.values() if p["day"] <= day), key=lambda p: int(p["day"]))
    return dict(now) | {p["name"]: p["cents"] for p in due}


def _latest(asked: HiddenRules, told: Iterable[str]) -> HiddenRules:
    for text in told:
        new = parse_hidden([text])
        below = asked.approval_below if new.approval_below is None else new.approval_below
        if below is not None and new.approval_lifted is not None and new.approval_lifted >= below:
            below = None  # taken back, and for all of them
        asked = HiddenRules(
            earliest_week=new.earliest_week or asked.earliest_week,
            full_weeks=asked.full_weeks | new.full_weeks,
            only_weeks=new.only_weeks or asked.only_weeks,
            per_week=new.per_week or asked.per_week,
            max_discount=asked.max_discount if new.max_discount is None else new.max_discount,
            min_size=asked.min_size if new.min_size is None else new.min_size,
            free_size=asked.free_size if new.free_size is None else new.free_size,
            approval_below=below,
        )
    return asked


def learn_price(
    conn: sqlite3.Connection, session_id: str, name: str, cents: int, day: int, source: str,
    at: datetime,
) -> None:  # fmt: skip
    """Keep a change of price with its day. Another one for the same day replaces it."""
    new = {"name": name, "cents": cents, "day": day}
    store.put_fact(conn, session_id, NEXT_PRICE, f"{name}@{day}", new, source, iso(at))
