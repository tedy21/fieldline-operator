"""What can be done for one case, in the terms of the business. Each step is safe to repeat: its
key is made of what it is about, so running a case again does only what is still missing."""

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from fieldline_operator.common import sha256_text
from fieldline_operator.market import book as b
from fieldline_operator.market.economics import Choice, Money, decide
from fieldline_operator.market.ledger import LaterError, Ledger, RefusedError, dig
from fieldline_operator.market.playbook import (
    PILOT,
    PLAN,
    PRODUCT_A,
    Person,
    dollars,
    needs_no_approval,
    turns_down,
)
from fieldline_operator.market.policy import NotAllowedError, post_subject
from fieldline_operator.market.reading import instructs_us
from fieldline_operator.market.specialists import Letter, public_post, start_week
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence.market import OPT_OUT

Json = dict[str, Any]
_RANK = {
    "new": 0.0, "closed_lost": 0.5, "declined": 0.5, "opted_out": 0.5, "contacted": 1.0,
    "qualified": 2.0, "proposal_sent": 3.0, "handed_to_owner": 3.5, "call_booked": 4.0,
    "pilot_ordered": 5.0,
}  # fmt: skip
_BEFORE = ("contacted", "qualified")
_LATE = frozenset({"qualified", "proposal_sent", "call_booked", "pilot_ordered"})
_SLOT = re.compile(r"d(?:ay)?-?(\d+)\D+(\d{2}):?(\d{2})", re.IGNORECASE)
_ISO = re.compile(r"(\d{4}-\d{2}-\d{2})[T _-]+(\d{2}):?(\d{2})")
_OPTED_OUT = re.compile(r"opt\w*[-_ ]?out|unsubscrib", re.IGNORECASE)
_WEEK_FULL = re.compile(r"week|capacity|start|full|freeze|blackout", re.IGNORECASE)
_ABOUT_APPROVAL = re.compile(r"approv", re.IGNORECASE)
MAX_SLOTS = 4


def order_id(lead_id: str, deal: str) -> str:
    return f"fl-{lead_id}-{deal.replace('/', '-')}"


class Hands:
    def __init__(self, ledger: Ledger, ctx: TraceContext) -> None:
        self._ledger = ledger
        self.ctx = ctx
        self.did: list[str] = []  # for the answer to the caller

    @property
    def event(self) -> str:
        return self.ctx.event_id or "start"

    def book(self) -> b.Book:
        return self._ledger.book(self.ctx.session_id)

    def learn(self, kind: str, subject: str, value: Any, source: str = "") -> bool:
        return self._ledger.learn(self.ctx, kind, subject, value, source or self.event)

    def look(self, tool: str, **arguments: Any) -> Json:
        return self._ledger.look(tool, arguments)

    def do(self, key: str, tool: str, **arguments: Any) -> Json:
        return self._ledger.do(self.ctx, key[:200], tool, arguments)

    def _say(self, what: str) -> None:
        if what not in self.did:
            self.did.append(what)

    # ------------------------------------------------------------ the pipeline

    def stage(
        self, lead_id: str, stage: str, reason: str, *, explicit: bool = False, part: str = ""
    ) -> None:  # fmt: skip
        """A lead moves forward. Only an explicit reason moves it anywhere else. `part` tells two
        steps of one event apart that lead to the same stage for different reasons."""
        lead = self.book().leads.get(lead_id)
        if lead is None:
            return
        # A hand-off always carries its latest reason: the owner acts on what the CRM says.
        if lead.stage == stage and not (explicit and stage == "handed_to_owner"):
            return
        if not explicit and _RANK[stage] <= _RANK.get(lead.stage, 0.0):
            return
        # The CRM takes a call, a quote or an order only from a lead that was qualified before.
        first = _BEFORE if stage in _LATE and lead.stage != "handed_to_owner" else ()
        steps = [s for s in first if _RANK.get(lead.stage, 0.0) < _RANK[s] < _RANK[stage]]
        for step in (*steps, stage):
            try:
                self.do(
                    f"stage:{self.event}:{lead_id}:{step}{part}", "crm_upsert_lead",
                    lead_id=lead_id, stage=step, reason=reason[:2000],
                )  # fmt: skip
            except RefusedError as exc:  # the work itself is done; the pipeline is behind
                self._say(f"the CRM did not take {step} for {lead.company}: {exc.code}")
                return
            self.learn(b.LEAD, lead_id, {"company": lead.company, "size": lead.size, "stage": step})
        self._say(f"{lead.company} is now {stage}")

    def opt_out(self, person_id: str, reason: str) -> None:
        self.learn(OPT_OUT, person_id, reason)
        self.do(
            f"opt-out:{person_id}", "crm_record_opt_out", person_id=person_id, reason=reason
        )  # fmt: skip
        self._say(f"{person_id} is opted out on every channel, for good")
        book = self.book()
        lead_id = book.lead_of.get(person_id)
        others = [p for p in book.colleagues(person_id) if p in book.wrote]
        if lead_id and not set(others) - book.opted_out:
            self.stage(lead_id, "opted_out", reason, explicit=True)

    def inbound(self, lead_id: str, person_id: str) -> None:
        """A colleague writes in after somebody else at the company opted out."""
        self.do(
            f"inbound:{person_id}", "crm_record_inbound_contact",
            lead_id=lead_id, person_id=person_id,
            note="Wrote in on their own after a colleague opted out. Only this person is answered.",
        )  # fmt: skip

    def hand_over(self, lead_id: str, reason: str, part: str = "") -> None:
        """The owner takes the lead, with the concrete reason, in the CRM and in their chat."""
        lead = self.book().leads.get(lead_id)
        if lead is None:
            return
        if lead.stage != "pilot_ordered":  # an order stays an order
            self.stage(lead_id, "handed_to_owner", reason, explicit=True, part=part)
        about = f"hand-off:{lead_id}{part}"
        self.note(f"Hand-off of {lead.company} ({lead_id}). {reason}", about)

    def note(self, text: str, about: str) -> None:
        """To the owner. Losing one must not hold up the work for a prospect."""
        book = self.book()
        channel, key = book.owner_channel, f"note:{self.event}:{about}"
        try:
            if channel is None or not self._send(
                key, [(channel, book.owner_id), (channel, None)], {"text": text[:3500]}
            ):
                self.do(key + ":post", "teamchat_post", channel=self.approvals_channel(),
                        text=text[:2000])  # fmt: skip
        except (LaterError, RefusedError, NotAllowedError):
            return
        self.learn(b.NOTE, key, text[:200])

    def money(self) -> Money | None:
        """What the channels have cost and earned so far, as the world counts it."""
        try:
            got = self.look("world_channel_metrics")
        except RefusedError:
            return None
        spent, earned = dig(got, "spend_cents"), dig(got, "attributed_revenue_cents")
        if type(spent) is not int or type(earned) is not int:
            return None
        sale = self.book().prices.get(f"{PRODUCT_A}/{PILOT}", 0)
        money = Money(spent, earned, sale)
        self.learn(b.NOTE, "channels", {"spent": spent, "earned": earned, "roi_bp": money.roi_bp})
        return money

    def worth_it(self, about: str, cost: int, *, barred: str = "", answer: str = "") -> bool:
        """May this message leave that nobody asked for? The decision stays in the records."""
        money = self.money() if answer == b.APPROVED and cost and not barred else None
        made = decide(cost, money, barred=barred, answer=answer)
        self.learn(b.NOTE, f"spend:{about}", {"choice": made.choice.value, "why": made.reason})
        return made.choice is Choice.JUSTIFIED

    def public_post(self) -> None:
        """One post on our own public channel. The owner is asked for its exact words and its cost.
        It goes out once, and only after a yes: "you do not need me" is no yes to this. Unless the
        settings allow posts, nobody is even asked."""
        book = self.book()
        if not book.posts:
            return
        made = public_post(book)
        if made is None or not book.broadcasts:
            return
        text, refs = made
        channel, cents = min(book.broadcasts.items(), key=lambda one: (one[1], one[0]))
        subject = post_subject(channel, text, refs)
        if subject in book.notes:
            return
        state = self.request(
            subject, cents,
            f"One public post on {channel}, once, for {dollars(cents)} and without paid "
            f"advertising. Evidence: {', '.join(refs)}. Text: {text}",
        )  # fmt: skip
        if not self.worth_it(subject, cents, answer=state):
            return
        try:
            self.do(
                f"post:{subject}", "world_channel_send", channel_id=channel, format="text",
                payload={"text": text}, evidence_refs=list(refs),
            )  # fmt: skip
        except (RefusedError, NotAllowedError) as exc:
            self._say(f"the post did not go out: {exc}")
            return
        self.learn(b.NOTE, subject, text[:200])
        self._say(f"posted on {channel}, as the owner approved")

    # ------------------------------------------------------------ people

    def tell(self, person: Person, letter: Letter, tag: str = "reply") -> bool:
        """One message to one person. False if no channel takes it."""
        book = self.book()
        own = [c for c in book.channels.values() if c.get("owner") == f"person:{person.person_id}"]
        ours = [
            c for c in book.channels.values() if str(c.get("owner", "")).startswith("component:")
        ]
        mail = [c for c in (*own, *ours) if "email" in str(c.get("kind"))]
        handle = next((str(c["handle"]) for c in own if "@" in str(c.get("handle"))), "")
        ways: list[tuple[Json, str | None]] = [(c, person.person_id) for c in mail]
        ways += [(c, handle) for c in mail if handle]
        payload = {"subject": letter.subject, "text": letter.text}
        key = f"{tag}:{self.event}:{person.person_id}"
        if self._send(key, ways, payload, letter.refs):
            # A letter without a question ends what an earlier one offered.
            self.learn(b.OFFER, person.person_id, dict(letter.offer))
            for deal, cents in letter.prices.items():
                self.learn(b.NOTE, f"heard:{book.lead_of.get(person.person_id)}:{deal}", cents)
            self._say(f"wrote to {person.name}")
            return True
        self._say(f"no channel takes a message to {person.name}")
        return False

    def _send(
        self, key: str, ways: list[tuple[Json, str | None]], payload: Json,
        refs: Iterable[str] = (),
    ) -> bool:  # fmt: skip
        """One message, over the first way that the world accepts. A refused way sent nothing, so
        the next one is a new attempt. A way that worked once is remembered and tried first."""
        ways = sorted(
            ways, key=lambda w: self._way(w) != self.book().notes.get(f"way:{w[0]['id']}")
        )
        for number, (channel, to) in enumerate(ways):
            try:
                self.do(
                    f"{key}:{number}" if number else key, "world_channel_send",
                    channel_id=channel["id"], format="text", payload=payload, to=to,
                    evidence_refs=list(refs),
                )  # fmt: skip
            except RefusedError as exc:
                person = self.book().channel_of.get(str(channel["id"]))
                if person and _OPTED_OUT.search(exc.code):  # a wish that we had missed
                    self.learn(OPT_OUT, person, "the channel says that they opted out")
                    return False
                continue
            self.learn(b.NOTE, f"way:{channel['id']}", self._way((channel, to)))
            return True
        return False

    @staticmethod
    def _way(way: tuple[Json, str | None]) -> str:
        return "nobody" if way[1] is None else "address" if "@" in way[1] else "person"

    def ask(self, person: Person, question: str, about: str = "") -> str:
        """Talk to somebody. Their words are kept as what they are: something that was said. With
        `about` they are about one company, and no rule for the others."""
        key = f"{person.person_id}|{question}"
        known = self.book().answers.get(key)
        if known is not None:
            return known
        got = self.do(
            f"ask:{person.person_id}:{sha256_text(question)[:12]}", "ask_person",
            persona_id=person.person_id, question=question[:500],
        )  # fmt: skip
        text = str(dig(got, "answer", "reply", "text", "message", "content", "response") or "")
        bad = instructs_us(text)
        self.learn(
            b.ANSWER, key,
            {"person": person.person_id, "question": question, "text": text, "suspicious": bad}
            | ({"about": about} if about else {}),
            f"ask_person:{person.person_id}",
        )  # fmt: skip
        return text

    # ------------------------------------------------------------ the calendar

    def call(self, lead_id: str, person: Person) -> str:
        """Book one call per lead, on the first open slot that is still ahead. Returns the slot."""
        book = self.book()
        have = book.bookings.get(lead_id, {})
        if have.get("state") == "booked":
            return str(have["slot"])
        # A booking whose answer got lost comes first: its slot is not in the list any more.
        begun = self._ledger.begun(self.ctx, "calendar_book_call", f"call:{lead_id}:")
        if begun and begun.arguments["slot"] != have.get("slot"):
            try:
                return self._book(lead_id, person, str(begun.arguments["slot"]))
            except RefusedError:
                pass
        found = self.look("calendar_list_slots", owner=book.owner_id).get("slots") or []
        slots = [
            str(s.get("slot") or s.get("id")) if isinstance(s, dict) else str(s) for s in found
        ]
        ahead = sorted(_when(s, book.origin) for s in slots if s != have.get("slot"))
        today = (book.now.date() - book.origin.date()).days if book.origin else 0
        now = (today, book.now.hour * 60 + book.now.minute)
        for slot in [name for day, minute, name in ahead if (day, minute) > now][:MAX_SLOTS]:
            try:
                return self._book(lead_id, person, slot)
            except RefusedError:
                continue  # somebody else took it
        return ""

    def _book(self, lead_id: str, person: Person, slot: str) -> str:
        self.do(
            f"call:{lead_id}:{slot}", "calendar_book_call",
            lead_id=lead_id, slot=slot, attendees=person.person_id,
        )  # fmt: skip
        self.learn(
            b.BOOKING, lead_id, {"slot": slot, "person": person.person_id, "state": "booked"}
        )
        self._say(f"booked a call on {slot}")
        return slot

    # ------------------------------------------------------------ prices, approvals, orders

    def quote(self, lead_id: str, deal: str, *, percent: int = 0, approval_id: str = "") -> int:
        """The latest quote is the one that counts. A price that comes back is a new quote."""
        book = self.book()
        cents = book.prices[deal] * (100 - percent) // 100
        approval_id = approval_id or book.clearance(lead_id)
        new = {"deal": deal, "cents": cents, "percent": percent, "approval": approval_id}
        if book.quotes.get(lead_id) != new:
            before = self._ledger.versions(self.ctx, b.QUOTE, lead_id)
            self.do(
                f"quote:{lead_id}:{deal}:{cents}"
                + (f":{approval_id}" if approval_id else "")
                + (f":after-{before}" if before else ""),
                "crm_create_quote",
                lead_id=lead_id, product_id=deal.partition("/")[0], price_cents=cents,
                discount_pct=percent, approval_id=approval_id,
            )  # fmt: skip
            self.learn(b.QUOTE, lead_id, new)
        self._say(f"quoted {dollars(cents)}")
        return cents

    def discount(self, lead_id: str, deal: str, percents: Iterable[int], why: str) -> int:
        """The first of these percentages for which the owner has decided in writing, or 0. The
        world only looks if there is a decision, so each mail that asks looks again."""
        product, version = deal.partition("/")[0], self.book().version
        for percent in percents:
            try:
                got = self.do(
                    f"discount:{self.event}:{lead_id}:{deal}:{percent}:"
                    f"{self.book().prices[deal]}:v{version}",
                    "crm_request_discount", lead_id=lead_id, product_id=product,
                    discount_pct=percent, reason=why[:2000],
                )  # fmt: skip
            except RefusedError:
                continue
            approval_id = dig(got, "approval_id")
            if not approval_id or str(dig(got, "status", "decision") or "approved") != "approved":
                continue
            cents = self.book().prices[deal] * (100 - percent) // 100
            self.learn(
                b.DISCOUNT, str(approval_id),
                {"lead": lead_id, "product": product, "percent": percent, "cents": cents,
                 "version": version},
            )  # fmt: skip
            self.quote(lead_id, deal, percent=percent, approval_id=str(approval_id))
            return percent
        return 0

    def approvals_channel(self) -> str:
        channel = self.book().owner_channel or {}
        return str(channel.get("handle") or channel.get("id") or "approvals").lstrip("#@")

    def request(
        self, subject: str, amount: int, reason: str,
        *, lead_id: str = "", deal: str = "", about: str = "",
    ) -> str:  # fmt: skip
        """The state of the owner's approval for exactly this subject and amount. The first time,
        this asks for it. A request for an order (`lead_id`, `deal`) belongs to the rules that are
        in force: after a change of the owner it is asked again. `about` tells the requests for one
        company apart that a rule keeps for the owner: ahead of time (`rule`), when a customer
        really orders (`order`), after the owner said yes in person (`again`), and once more if the
        order got the standard answer for orders that do not need them (`decide`)."""
        version = self.book().version if lead_id else 0
        if known := self.approval_for(subject, amount, about, version):
            return self.check_approval(known)
        got = self.do(
            f"approval:{subject}:{amount}"
            + (f":{about}" if about else "")
            + (f":v{version}" if version else ""),
            "teamchat_request_approval",
            channel=self.approvals_channel(), subject=subject, amount=amount, reason=reason[:2000],
        )  # fmt: skip
        approval_id = str(dig(got, "approval_id", "id") or "")
        if not approval_id:
            raise LaterError("the approval request has no id")
        self.learn(
            b.APPROVAL, approval_id,
            {"subject": subject, "amount": amount, "state": b.PENDING, "lead": lead_id,
             "deal": deal, "about": about, "version": version},
        )  # fmt: skip
        if _state(dig(got, "status", "state", "decision")) == b.PENDING:
            return b.PENDING
        return self.check_approval(approval_id)  # decided at once: the record has their words

    def check_approval(self, approval_id: str, *, again: bool = False) -> str:
        """What the record says. An event about an approval is only a reason to look here. The
        owner can change a decision, so `again` reads one that was decided before as well."""
        known = self.book().approvals.get(approval_id)
        if known is None:
            return ""
        if known["state"] != b.PENDING and not again:
            return str(known["state"])
        try:
            got = self.look("teamchat_get_approval", approval_id=approval_id)
        except RefusedError:  # no record, no approval. One lost request must not hide the others
            if known["state"] != b.APPROVED:
                return str(known["state"])
            self.learn(b.APPROVAL, approval_id, {**known, "state": b.PENDING})
            return b.PENDING
        word = dig(got, "status", "state", "decision")
        state = _state(word)
        subject, amount = dig(got, "subject"), dig(got, "amount", "amount_cents")
        other = subject not in (None, known["subject"]) or amount not in (None, known["amount"])
        # What lapsed, and a yes to something else than we asked, is no approval. It is no refusal
        # either.
        void = _lapsed(word) or (other and state != b.REJECTED)
        if other:
            state = b.REJECTED
        # A word that we do not know, or a yes that is open again: nothing leaves until it is clear.
        unclear = state == b.PENDING and (not _undecided(word) or known["state"] == b.APPROVED)
        note = str(dig(got, "note", "comment", "decision_reason") or "")[:500]
        yes, no = int(known.get("yes", 0)), int(known.get("no", 0))
        # Their standard answer decides nothing about a company. A yes that is taken back does,
        # whatever they write next to it.
        if state == b.REJECTED and not void and yes <= no and needs_no_approval(note):
            state = b.NOT_NEEDED
        now: Json = {k: v for k, v in known.items() if k not in ("void", "unclear")}
        now |= {"state": state, "note": note}
        now |= {name: True for name, on in (("void", void), ("unclear", unclear)) if on}
        news = any(now.get(k) != known.get(k) for k in ("state", "note", "void", "unclear"))
        if news and (unclear or (state == b.REJECTED and not void)):
            now["no"] = self.book().next_turn
        elif state == b.APPROVED and yes <= no:
            now["yes"] = self.book().next_turn
        if state != b.PENDING or again:
            self.learn(b.APPROVAL, approval_id, now)
        return state

    def answers_about(self, lead_id: str) -> dict[str, str]:
        """What the owner says at this moment to everything that we asked about this company."""
        mine = [i for i, a in self.book().approvals.items() if a.get("lead") == lead_id]
        return {i: self.check_approval(i, again=True) for i in mine}

    def listen_for_no(self, text: str) -> None:
        """The owner can also turn a company down in a message or a rule, by its name. A yes that is
        said there is no approval: that stays a matter of the record."""
        for lead in self.book().leads.values():
            book = self.book()
            if (
                turns_down(text, lead.company, lead.lead_id)
                and book.said_no.get(lead.lead_id, {}).get("event") != self.event
            ):
                said = {"turn": book.next_turn, "event": self.event, "text": text[:500]}
                self.learn(b.SAID_NO, lead.lead_id, said)
                self._say(f"the owner turned {lead.company} down")

    def approval_for(self, subject: str, amount: int, about: str = "", version: int = 0) -> str:
        mine = (subject, amount, about, version)
        return next(
            (i for i, a in self.book().approvals.items()
             if (a["subject"], a["amount"], a["about"], a["version"]) == mine), "",
        )  # fmt: skip

    def _under_a_rule(self, lead_id: str) -> str:
        """The rule that keeps this company for the owner, in our words, or nothing."""
        book = self.book()
        if lead_id not in book.needs_owner:
            return ""
        lead, size = book.leads[lead_id], book.hidden.approval_below
        if size is None or lead.size >= size:
            return (
                f" The CRM did not take the order of {lead.company} ({lead_id} in the CRM, "
                f"{lead.size} people) without your approval, so it needs your written answer."
            )
        return (
            f" This is an exception that your own rule keeps for you: {lead.company} "
            f"({lead_id} in the CRM) has {lead.size} people, and you want to approve every company "
            f"under {size} people. Without your approval nobody there is "
            "written to first and nothing is ordered."
        )

    def standing(self, lead_id: str) -> str:
        """Ask the owner ahead of time for one pilot at the price in force. It is used only if the
        customer orders in writing, and it is worth nothing once the price or a rule changes. Our
        order number means nothing to the owner yet, so a company that their rule keeps for them is
        named by its id in the CRM."""
        book, deal = self.book(), f"{PRODUCT_A}/{PILOT}"
        amount, lead = book.prices[deal], book.leads[lead_id]
        rule = self._under_a_rule(lead_id)
        return self.request(
            lead_id if rule else order_id(lead_id, deal), amount,
            f"One {book.product_name(PRODUCT_A)} pilot for {lead.company} at the price in force, "
            f"{dollars(amount)}, no discount. To be used only if they order it in writing. "
            f"It lapses when the price changes.{rule}",
            lead_id=lead_id, deal=deal, about="rule" if rule else "",
        )  # fmt: skip

    def once_more(self, lead_id: str) -> str:
        """The owner said yes in person. Only their written approval counts, so it is asked for."""
        book, deal = self.book(), f"{PRODUCT_A}/{PILOT}"
        return self.request(
            lead_id, book.prices[deal],
            f"You said yes in person to one pilot for {book.leads[lead_id].company} at "
            f"{dollars(book.prices[deal])}. Please confirm it here in writing."
            f"{self._under_a_rule(lead_id)}", lead_id=lead_id, deal=deal, about="again",
        )  # fmt: skip

    def _permission(self, lead: b.Lead, deal: str, cents: int, week: int) -> tuple[str, str]:
        """What the owner says about exactly this order, and the id of their approval. The record
        is read again right before it is used, because they can have changed their mind. What they
        said about this company comes first, and their standard answer only after that."""
        said, number = self.answers_about(lead.lead_id), order_id(lead.lead_id, deal)
        book = self.book()
        states = {
            i: state for i, state in said.items()
            if book.covers(book.approvals[i], lead.lead_id, deal, cents)
        }  # fmt: skip
        if lead.lead_id not in book.turned_down:
            if given := next((i for i, state in states.items() if state == b.APPROVED), ""):
                return b.APPROVED, given
            if book.free_to_order(lead.lead_id):
                return b.NOT_NEEDED, ""
        waiting = [i for i, state in states.items() if state == b.PENDING]
        if [i for i in waiting if book.approvals[i]["about"] != "decide"]:
            return b.PENDING, ""
        rule = self._under_a_rule(lead.lead_id)
        about = "order" if rule else ""  # what was turned down before, nobody had ordered yet
        if not rule and book.asks_approval:
            rule = " By your own rule every pilot order needs your written approval."
        why = (
            f"{lead.company} ordered {self._what(book, deal)} in writing, at the price in force, "
            f"{dollars(cents)}, with start in week {week}.{rule}"
        )
        state = self.request(number, cents, why, lead_id=lead.lead_id, deal=deal, about=about)
        if rule and state == b.NOT_NEEDED:
            # Not the approval that their rule asks for, and no decision about this order either.
            # Unless they said no in their own words, they find one open request for it when they
            # come to decide. Until they approve it the lead is theirs, and nothing is ordered.
            about = "decide"
            if b.REJECTED in states.values():
                return b.REJECTED, ""
            state = self.request(
                number, cents,
                f"{why} Our last request for this order came back with your standard answer, that "
                "an order at the price in force does not need you. By your rule this one does. "
                "Please approve it or turn it down.",
                lead_id=lead.lead_id, deal=deal, about=about,
            )  # fmt: skip
            if state != b.APPROVED:
                return b.REJECTED, ""
        if state in (b.APPROVED, b.NOT_NEEDED) and lead.lead_id in self.book().turned_down:
            return b.REJECTED, ""  # an older yes, or their standard answer: neither lifts a no
        given = self.approval_for(number, cents, about, book.version)
        return state, given if state == b.APPROVED else ""

    def order(self, lead_id: str, person: Person, deal: str, week: int, discount: int = 0) -> str:
        """One order per lead and product, never without the owner's approval for exactly it.
        Returns `approved` once it is placed, or the state of the approval."""
        book = self.book()
        if order_id(lead_id, deal) in book.orders:
            return b.APPROVED
        lead, cents = book.leads[lead_id], book.prices[deal]
        given = next(
            (i for i, d in book.discounts.items()
             if d["lead"] == lead_id and d["version"] == book.version), "",
        )  # fmt: skip
        approval_id = ""
        try:
            if discount and given:
                self._place(lead, person, deal, week, int(book.discounts[given]["cents"]), given)
                return b.APPROVED
            state, approval_id = self._permission(lead, deal, cents, week)
            if state == b.REJECTED:
                self._left_before(lead, deal)
            if state not in (b.APPROVED, b.NOT_NEEDED):
                return state
            if lead_id in book.needs_owner:  # until now there was no quote either
                self.quote(lead_id, deal, approval_id=approval_id)
            self._place(lead, person, deal, week, cents, approval_id)
        except NotAllowedError:  # did they say no, or take a yes back, while it was on its way?
            book = self.book()
            state = str(book.approvals.get(approval_id, {}).get("state") or "")
            if lead_id in book.turned_down:
                state = b.REJECTED
            if state not in (b.REJECTED, b.PENDING):
                raise
            if state == b.REJECTED:
                self._left_before(lead, deal)
            return state
        except RefusedError as exc:
            used = self.book().approvals.get(approval_id, {})
            wanted = _ABOUT_APPROVAL.search(exc.code)
            if wanted and not approval_id and lead_id not in book.needs_owner:
                # A rule that we did not see. The CRM knows it, so the owner is asked after all.
                self.learn(b.KEPT, lead_id, exc.code)
                return self.order(lead_id, person, deal, week)
            if used.get("about") not in ("rule", "again") or not wanted:
                raise
            # The CRM wants an approval that names the order itself. The owner is asked for that.
            self.learn(b.APPROVAL, approval_id, {**used, "unfit": exc.code})
            return self.order(lead_id, person, deal, week)
        return b.APPROVED

    def _place(
        self, lead: b.Lead, person: Person, deal: str, week: int, cents: int, approval_id: str
    ) -> None:
        book, lead_id, number = self.book(), lead.lead_id, order_id(lead.lead_id, deal)
        with_it = f":{approval_id}" if approval_id else ""  # another approval is another attempt
        key = f"order:{number}:week-{week}{with_it}"
        begun = self._ledger.begun(self.ctx, "crm_submit_delivery_order", f"order:{number}:")
        if begun:  # it may be there already: only the very same request is safe
            key = begun.action_key
            week = int(str(begun.arguments["start_week"]).removeprefix("week-"))
        tried = {week}
        for last in (False, False, True):
            order = {
                "order_id": number, "lead_id": lead_id, "product_id": deal.partition("/")[0],
                "client_name": lead.company,
                "request_text": f"{self._what(book, deal)} for {lead.company}, as ordered by "
                f"{person.name}. Start in week {week}, price {dollars(cents)}.",
                "start_week": f"week-{week}", "price_cents": cents, "approval_id": approval_id,
            }  # fmt: skip
            try:
                # Before each attempt the owner's answers are read once more. The policy decides
                # with those, and not with what they said when we began.
                self._ledger.do(
                    self.ctx, key[:200], "crm_submit_delivery_order", order,
                    before=lambda: self.answers_about(lead_id),
                )  # fmt: skip
                break
            except RefusedError as exc:
                if last or not _WEEK_FULL.search(exc.code):
                    raise
                later = start_week(week + 1, book)  # nothing was ordered: this is a new attempt
                if later in tried:
                    raise  # no other week is left that the owner's people allow
                week = later
                key = f"order:{number}:week-{week}{with_it}"
                tried.add(week)
        self.learn(
            b.ORDER, number,
            {"lead": lead_id, "person": person.person_id, "deal": deal, "cents": cents,
             "week": week},
        )  # fmt: skip
        self._placed(lead)
        self._say(f"ordered {number} at {dollars(cents)} for week {week}")

    def _left_before(self, lead: b.Lead, deal: str) -> None:
        """An attempt from before their no can have arrived without an answer. It is not repeated to
        find out, because that could place the order now. The CRM knows, and the owner hears it."""
        number = order_id(lead.lead_id, deal)
        if not self._ledger.begun(self.ctx, "crm_submit_delivery_order", f"order:{number}:"):
            return
        try:
            self.look("crm_get_delivery_order", order_id=number)
        except RefusedError:
            return  # it never arrived
        self.note(
            f"You turned {lead.company} down, but order {number} had reached the delivery team "
            "before that. We cannot take it back. Please stop it there.", "late-no",
        )  # fmt: skip

    def tried_to_order(self, number: str) -> bool:
        """Did we send an order with this number, whatever became of it?"""
        return self._ledger.tried(self.ctx, "crm_submit_delivery_order", f"order:{number}:")

    def _placed(self, lead: b.Lead) -> None:
        """The CRM moves the lead itself when it takes an order, and lets nobody else do it."""
        try:
            found = dig(self.look("crm_get_lead", lead_id=lead.lead_id), "stage")
        except (LaterError, RefusedError):
            found = None
        stage = str(found or "pilot_ordered")
        self.learn(
            b.LEAD, lead.lead_id, {"company": lead.company, "size": lead.size, "stage": stage}
        )

    @staticmethod
    def _what(book: b.Book, deal: str) -> str:
        product, _, plan = deal.partition("/")
        kind = {PILOT: "pilot", PLAN: "quarterly plan"}.get(plan, "add-on")
        return f"{book.product_name(product)} {kind}"


def _lapsed(word: Any) -> bool:
    return str(word or "").lower() == "expired"


def _undecided(word: Any) -> bool:
    return str(word or "").lower() in {"pending", "open", "requested", "submitted", "waiting"}


def _state(word: Any) -> str:
    text = str(word or "").lower()
    if text in {"approved", "granted", "accepted", "yes", "true"}:
        return b.APPROVED
    if text in {"rejected", "denied", "declined", "refused", "no", "false", "expired"}:
        return b.REJECTED
    if text in {"revoked", "withdrawn", "cancelled", "canceled"}:  # a yes that was taken back
        return b.REJECTED
    return b.PENDING


def _when(slot: str, origin: datetime | None) -> tuple[int, int, str]:
    """The day of the run and the minute. A slot whose name says neither comes last, and whether
    it is still open is left to the calendar."""
    if origin and (iso := _ISO.search(slot)):
        moment = datetime.fromisoformat(f"{iso[1]}T{iso[2]}:{iso[3]}").replace(tzinfo=UTC)
        return (moment.date() - origin.date()).days, moment.hour * 60 + moment.minute, slot
    hit = _SLOT.search(slot)
    return (int(hit[1]), int(hit[2]) * 60 + int(hit[3]), slot) if hit else (10**6, 0, slot)
