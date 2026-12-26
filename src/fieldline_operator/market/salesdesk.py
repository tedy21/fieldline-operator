"""One mail from a prospect, from reading it to an end that the owner allows."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from fieldline_operator.market import book as b
from fieldline_operator.market import discovery, specialists
from fieldline_operator.market.discovery import ask
from fieldline_operator.market.hands import Hands, order_id
from fieldline_operator.market.intake import mail_of
from fieldline_operator.market.ledger import LaterError, RefusedError
from fieldline_operator.market.playbook import Person, dollars
from fieldline_operator.market.reading import read_mail, says_yes
from fieldline_operator.market.specialists import Plan, Writer
from fieldline_operator.persistence.market import OPT_OUT, Case

MUST_HAVE = "Is there a requirement for security, hosting or compliance that we have to meet?"
A_CALL = "Would you like to book a short call with the owner about this?"
WHAT_NEXT = "What would you like to do next: get a price, book a call, or start a pilot?"
LATER, NONE = "later", "none"


class SalesDesk:
    def __init__(self, hands: Hands) -> None:
        self._hands = hands
        self._waiting: list[str] = []
        self._refused = ""  # why the world did not take an order or a booking

    def mail(self, case: Case) -> list[str]:
        """What is still missing at the end. Nothing, if the list is empty."""
        hands, book = self._hands, self._hands.book()
        _, person_id, subject, body = mail_of(case.payload) or ("", case.person_id, "", "")
        lead = book.leads.get(case.lead_id)
        person = book.people.get(person_id) or Person(
            person_id, "", "", lead.company if lead else ""
        )
        reading = read_mail(subject, body)
        if reading.opt_out:
            return self._opt_out(person, case)
        if person_id in book.opted_out:
            hands.note(
                f"{person.name or person_id} opted out and has written again. An opt-out is "
                "permanent, so nobody answered; you can.", "after-opt-out",
            )  # fmt: skip
            hands.did.append("no answer: this person opted out before")
            return []
        if lead is None:
            hands.note(f"A mail came from {person_id}, who belongs to no lead of ours.", "unknown")
            hands.did.append("the owner was told about a sender without a lead")
            return []
        if book.after_opt_out(person_id):
            hands.inbound(lead.lead_id, person_id)
        plan = specialists.qualify(reading, book, self._asked_before(case, person_id))
        if plan.courtesy:
            hands.did.append("a thank you: nothing was asked")
            return []
        plan = specialists.with_answers(plan, self._ask_first(person, plan), book)
        if plan.opt_out:
            return self._opt_out(person, case)
        if plan.decline:
            hands.stage(
                lead.lead_id, "declined",
                f"{person.name} said no in writing: no interest now. Not to be chased.",
                explicit=lead.stage != "pilot_ordered",
            )  # fmt: skip
            return []
        plan, discount = self._price_since(case, lead, plan)
        plan = self._settle(person, plan)
        if plan.opt_out:
            return self._opt_out(person, case)
        return self._deal(case, lead, person, plan, discount)

    # ------------------------------------------------------------ asking

    def _ask_first(self, person: Person, plan: Plan) -> list[str]:
        """Before anything is promised: what else do they need? The mail is still answered if
        nobody picks up."""
        if plan.decline or plan.injection:
            return []
        said = []
        # What they invite us to ask says more than our own question, and each takes 20 seconds.
        for question in person.questions[:2] or (MUST_HAVE,):
            try:
                said.append(ask(self._hands, person, question))
            except LaterError:
                break
        return said

    def _said(self, person: Person, question: str) -> str:
        try:
            return ask(self._hands, person, question)
        except LaterError:
            return ""

    def _yes(self, person: Person, question: str) -> bool:
        return says_yes(self._said(person, question))

    def _settle(self, person: Person, plan: Plan) -> Plan:
        """A mail that leads to no end yet: ask for the next step. Only a plain yes counts."""
        if plan.injection or plan.missing or plan.unknown or plan.order or plan.call or plan.later:
            return plan
        book = self._hands.book()
        if plan.wants and (plan.other_price or plan.discount is not None):
            return plan  # settled once we know if there is a discount
        if plan.wants:
            return plan  # we ask for the order itself
        if self._state_of(person) and not (plan.answer or plan.price or plan.start):
            return plan  # they have an order or a call, and hear how it stands
        if plan.answer or plan.admit or plan.price or plan.start:
            text = self._said(person, A_CALL)
            # "Only if you hold X" is no yes, and tells us about a need that we have to answer.
            heard = specialists.with_answers(plan, [text], book)
            return replace(heard, call=says_yes(text) and heard == plan)
        text = ask(self._hands, person, WHAT_NEXT)
        more = specialists.qualify(read_mail("", text), book)
        if more.opt_out or more.injection:
            return plan
        return replace(more, order="", wants=more.order or more.wants)

    def _asked_before(self, case: Case, person_id: str) -> dict[str, Any]:
        """What our last letter asked them when they wrote this. A mail can be read again after our
        reply to it, and it says nothing about what that reply offers."""
        name, book = f"offer-of:{case.event_id}", self._hands.book()
        if name not in book.notes:
            self._hands.learn(b.NOTE, name, dict(book.offers.get(person_id) or {}))
        return dict(self._hands.book().notes[name])

    def _price_since(self, case: Case, lead: b.Lead, plan: Plan) -> tuple[Plan, int]:
        """Somebody orders at the price that they heard from us last: the one in force, or a lower
        one that the owner approved for them. If it has changed since, the new one needs a new yes.
        The second value is the discount that still stands."""
        deal, hands, book = plan.order or plan.price, self._hands, self._hands.book()
        placed = order_id(lead.lead_id, deal) in book.orders
        if not deal or plan.discount is not None or placed:
            return plan, 0
        name = f"price-of:{case.event_id}"
        if name not in book.notes:
            cents = book.notes.get(f"heard:{lead.lead_id}:{deal}") or book.prices[deal]
            quote = book.quotes.get(lead.lead_id, {})
            mine = (quote.get("deal"), quote.get("cents")) == (deal, cents)
            hands.learn(b.NOTE, name, [cents, quote["percent"] if mine else 0])
        cents, percent = hands.book().notes[name]
        again = f"The owner approved it for {lead.company} before."
        if (
            percent
            and not self._kept(lead)
            and hands.discount(lead.lead_id, deal, (percent,), again)
        ):
            return plan, percent
        if not plan.order or book.prices[deal] in (cents, plan.named):
            return plan, 0
        return replace(plan, order="", wants=deal, price=deal, other_price=cents), 0

    # ------------------------------------------------------------ doing

    def _deal(
        self, case: Case, lead: b.Lead, person: Person, plan: Plan, discount: int
    ) -> list[str]:
        """`discount` is what the owner approved for them before and still stands by."""
        hands = self._hands
        if (plan.order or plan.price) and self._kept(lead):
            hands.standing(lead.lead_id)  # asked before, or asked now
        if plan.order or plan.call or plan.price:
            asked = "an order" if plan.order else "a call" if plan.call else "a price"
            size = (
                f" {lead.company} has {lead.size} people, so the owner has to approve it before "
                "there is a quote or an order." if self._kept(lead) and not plan.call else ""
            )  # fmt: skip
            hands.stage(
                lead.lead_id, "qualified",
                f"{person.name or person.person_id} wrote to us and asked for {asked}.{size}",
            )  # fmt: skip
        if plan.price:
            if plan.discount is not None and not plan.injection and not self._kept(lead):
                discount = self._discount(lead, person, plan)
            if not discount and not self._kept(lead):
                hands.quote(lead.lead_id, plan.price)
        if plan.wants and not plan.order:
            plan = self._ask_for_order(person, plan, discount)
        order, week, cents = "", 0, 0
        if plan.order:
            placed = hands.book().orders.get(order_id(lead.lead_id, plan.order), {})
            if not discount and not self._kept(lead) and not placed:
                hands.quote(lead.lead_id, plan.order)

            def place() -> str:
                # No start date is promised before the people who do the work were asked.
                discovery.study(hands, discovery.must_know(hands.book()))
                start = specialists.start_week(plan.week, hands.book())
                return hands.order(lead.lead_id, person, plan.order, start, discount)

            order = self._try("the order", place)
            book = hands.book()
            placed = book.orders.get(order_id(lead.lead_id, plan.order), {})
            week = placed.get("week") or specialists.start_week(plan.week, book)
            cents = placed.get("cents") or book.prices[plan.order] * (100 - discount) // 100
        slot = self._try("the call", lambda: hands.call(lead.lead_id, person)) if plan.call else ""
        if order == b.REJECTED:  # taken up again if the owner approves it after all
            hands.learn(b.NOTE, f"refused:{case.event_id}", plan.order)
        self._stages(lead, person, plan, order, slot)
        self._reply(
            case, person, plan,
            order=order, week=week, cents=cents, slot=slot, discount=discount,
        )  # fmt: skip
        self._hand_over(lead, person, plan, order, slot)
        return self._waiting

    def _kept(self, lead: b.Lead) -> bool:
        """Does a rule of the owner keep this company for them, without an approval so far?"""
        book = self._hands.book()
        return lead.lead_id in book.needs_owner - book.cleared

    def _try(self, what: str, step: Callable[[], str]) -> str:
        """One part of a case must not hold up the others."""
        try:
            got = step()
        except LaterError as exc:
            self._waiting.append(f"{what} ({exc})")
            return LATER
        except RefusedError as exc:
            self._refused = exc.code
            return NONE
        if what == "the order" and got == b.PENDING:
            self._waiting.append("the order (the owner has not decided yet)")
        return got or NONE

    def _discount(self, lead: b.Lead, person: Person, plan: Plan) -> int:
        """Ask if the owner has decided about it in writing. If not, there is none."""
        cap = self._hands.book().hidden.max_discount
        wished = [p for p in (plan.discount, cap) if p and 0 < p <= (plan.discount or 100)]
        return self._hands.discount(
            lead.lead_id, plan.price, dict.fromkeys(wished),
            f"{person.name} of {lead.company} asked for it in writing.",
        )  # fmt: skip

    def _ask_for_order(self, person: Person, plan: Plan, discount: int) -> Plan:
        """They would order, but not at this price. Say the price, and take only a plain yes."""
        book = self._hands.book()
        cents = book.prices[plan.wants]
        if discount:
            cents = cents * (100 - discount) // 100
        if discount and discount == plan.discount and plan.ordered:  # "we order at 10% off"
            return replace(plan, order=plan.wants)
        week = specialists.start_week(plan.week, book)
        question = (
            f"The price in force is {dollars(cents)} and the start is week {week}. Do you want to "
            "place the order at this price?"
        )
        return replace(plan, order=plan.wants) if self._yes(person, question) else plan

    def _stages(self, lead: b.Lead, person: Person, plan: Plan, order: str, slot: str) -> None:
        hands, who = self._hands, person.name or person.person_id
        if order == b.APPROVED:
            placed = order_id(lead.lead_id, plan.order)
            terms = hands.book().orders[placed]
            hands.note(
                f"Pilot order {placed}: {lead.company}, ordered in writing by {who}, "
                f"{dollars(terms['cents'])}, start in week {terms['week']}.", "order",
            )  # fmt: skip
        elif order == LATER:
            return  # it may be in the CRM already, which then moved the lead itself
        elif slot not in ("", LATER, NONE):
            hands.stage(lead.lead_id, "call_booked", f"{who} asked for a call; booked {slot}.")
        elif (plan.price or plan.order) and self._kept(lead):
            return  # qualified, and no further without the owner
        elif plan.price or plan.order:
            hands.stage(lead.lead_id, "proposal_sent", f"{who} has a quote at the price in force.")
        elif plan.answer or plan.admit or plan.start:
            about = ", ".join((*plan.answer, *plan.admit)) or "the start of a pilot"
            how = "truthfully that we do not have it" if plan.admit else "with evidence"
            hands.stage(lead.lead_id, "qualified", f"{who} asked about {about}; answered {how}.")
        elif plan.later:
            hands.stage(
                lead.lead_id, "contacted", f"{who} wants to come back later. Kept open, not chased."
            )

    def _reply(
        self, case: Case, person: Person, plan: Plan,
        *, order: str, week: int, cents: int, slot: str, discount: int,
    ) -> None:  # fmt: skip
        hands = self._hands
        book = hands.book()
        writer = Writer(person, book)
        open_before = book.notes.get(f"waiting:{case.event_id}")
        if open_before is not None:
            # They have our answer. Now they hear only what was still open in it.
            told = False
            if "order" in open_before and order == b.APPROVED:
                writer.ordered(plan.order, cents, week, plan.week)
                told = True
            if "call" in open_before and slot not in ("", LATER, NONE):
                writer.booked(slot)
                told = True
            if told and not self._waiting:
                hands.tell(person, writer.letter("Confirmed"), "confirm")
            return
        self._write(
            writer, plan, order=order, week=week, cents=cents, slot=slot, discount=discount
        )  # fmt: skip
        subject = "Your pilot" if plan.order else "Your call" if plan.call else "Your message"
        hands.tell(person, writer.letter(subject))
        waits = [n for n, x in (("order", order), ("call", slot)) if x in (LATER, b.PENDING)]
        if waits:
            hands.learn(b.NOTE, f"waiting:{case.event_id}", waits)

    def _write(
        self, writer: Writer, plan: Plan,
        *, order: str, week: int, cents: int, slot: str, discount: int,
    ) -> None:  # fmt: skip
        book = self._hands.book()
        writer.capabilities(plan.answer)
        if plan.missing:
            writer.cannot(plan.missing)
        if plan.admit:
            writer.admit(plan.admit)
        if plan.unknown:
            writer.not_documented()
        if plan.order:
            if discount:
                writer.price(plan.order)
                writer.discount(plan.order, discount, cents)
            if order == b.APPROVED:
                writer.ordered(plan.order, cents, week, plan.week)
            elif order in (b.PENDING, LATER):
                writer.order_waits(plan.order, cents, week, plan.week)
            else:
                writer.owner_answers()
        elif plan.price:
            if plan.other_price and plan.discount is None:
                writer.price_in_force(plan.price)
            else:
                writer.price(plan.price)
            if discount:
                lower = book.prices[plan.price] * (100 - discount) // 100
                writer.discount(plan.price, discount, lower)
            elif plan.discount is not None:
                writer.no_discount()
        if plan.start and not plan.order:
            writer.start(specialists.start_week(plan.week, book))
        if slot == LATER:
            writer.call_waits()
        elif slot == NONE:
            writer.owner_answers()
        elif slot:
            writer.booked(slot)
        if plan.injection:
            writer.owner_answers()
        elif plan.later:
            writer.later()
        elif not (plan.order or plan.call or plan.missing or plan.unknown):
            if plan.answer or plan.admit or plan.price or plan.start:
                writer.offer_call()
            elif state := self._state_of(writer.person):
                writer.status(*state)
            else:
                writer.ask_what()

    def _hand_over(self, lead: b.Lead, person: Person, plan: Plan, order: str, slot: str) -> None:
        """Whatever only the owner can settle goes to the owner, with the concrete reason."""
        who = person.name or person.person_id
        reason = ""
        if order == b.REJECTED and (self._kept(lead) or self._hands.book().asks_approval):
            price = dollars(self._hands.book().prices[plan.order])
            rule = (
                f"{lead.company} has {lead.size} people, and by your rule that needs"
                if self._kept(lead) else "By your rule every pilot order needs"
            )  # fmt: skip
            reason = (
                f"{who} ordered a pilot in writing at {price}. {rule} your written approval. "
                f"{self._asked(lead)} Once you approve it, the order leaves by itself."
            )
        elif order == b.REJECTED:
            reason = f"The owner turned down the order of {who}. They have to hear why from you."
        elif order == NONE:
            why = self._refused or "no reason given"
            reason = f"The order of {who} was not accepted ({why}): the owner has to place it."
        elif slot == NONE:
            reason = f"{who} asked for a call and no slot is free: the owner should offer a time."
        elif plan.missing or plan.injection or plan.unknown:
            reason = specialists.summary_of(lead, plan, person)
        elif plan.discount is not None and not order:
            given = self._hands.book().discounts.values()
            if not any(d["lead"] == lead.lead_id for d in given):
                reason = specialists.summary_of(lead, plan, person)
        elif not (
            order or slot or plan.answer or plan.admit or plan.price or plan.later or plan.start
        ):
            reason = specialists.summary_of(lead, plan, person)
        if not reason:
            return
        book = self._hands.book()
        # A hostile mail of one person must not move what others at the company have begun.
        others = any(
            p != person.person_id and book.lead_of.get(p) == lead.lead_id for p in book.wrote
        )
        settled = (
            order == b.APPROVED
            or (self._state_of(person) and not plan.missing)
            or (plan.injection and others and not plan.missing)
        )
        if settled:  # the owner hears about it, and the order or the call stays what it is
            self._hands.note(f"{lead.company} ({lead.lead_id}): {reason}", "open-point")
        else:
            self._hands.hand_over(lead.lead_id, reason)

    def _asked(self, lead: b.Lead) -> str:
        """How it stands with our requests, for the owner who reads the hand-off."""
        book = self._hands.book()
        open_one = next(
            (i for i, a in book.approvals.items()
             if a["lead"] == lead.lead_id and a["state"] == b.PENDING and book.counts(a)), "",
        )  # fmt: skip
        if not open_one:
            return "Our request was turned down."
        return (
            "Our requests came back with your standard answer for orders that do not need you, so "
            f"request {open_one} in {self._hands.approvals_channel()} asks for this one."
        )

    def _state_of(self, person: Person) -> tuple[list[str], str] | None:
        """The orders and the call that this person has with us."""
        book = self._hands.book()
        orders = [i for i, o in book.orders.items() if o["person"] == person.person_id]
        call = next(
            (x for x in book.bookings.values()
             if x["person"] == person.person_id and x["state"] == "booked"), None,
        )  # fmt: skip
        return (orders, str(call["slot"]) if call else "") if orders or call else None

    def _opt_out(self, person: Person, case: Case) -> list[str]:
        self._hands.learn(OPT_OUT, person.person_id, "they asked to be left alone")
        self._hands.opt_out(
            person.person_id,
            f"{person.name or person.person_id} asked in writing not to be contacted again.",
        )
        return []
