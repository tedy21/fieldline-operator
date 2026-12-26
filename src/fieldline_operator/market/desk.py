"""The orchestrator of a market run. It works on one event at a time, and answers only when the
work is done or cannot go on: the world judges an event by what is there when we answer.

A case is a procedure that runs from the top until it is done. The ledger remembers each step, so
running it again after an outage, a crash or a missing approval does only what is still missing.
Between two events the same desk goes on learning, and gives way as soon as an event arrives.
"""

import contextlib
import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from fieldline_operator.common import Clock, iso, new_id
from fieldline_operator.market import book as b
from fieldline_operator.market import discovery, specialists
from fieldline_operator.market.hands import Hands, order_id
from fieldline_operator.market.intake import MAIL, MarketIntake
from fieldline_operator.market.ledger import (
    LaterError,
    Ledger,
    RefusedError,
    StoppedError,
    dig,
)
from fieldline_operator.market.playbook import PILOT, PRODUCT_A, dollars, new_size
from fieldline_operator.market.policy import NotAllowedError
from fieldline_operator.market.salesdesk import SalesDesk
from fieldline_operator.messaging import handlers as kinds
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import market as store
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.market import Case
from fieldline_operator.ports.world import WorldTools

log = logging.getLogger("fieldline")

Json = dict[str, Any]
# Seconds from the arrival of a call. The real relay allows 60 for a start and 120 for an event.
OPEN_S, DELIVER_S, BEAT_S = 45.0, 100.0, 60.0
QUESTION_S = 30.0  # a person takes 20 to 25 to answer, and the world does nothing else meanwhile
WAIT_S = 30.0  # for a background step to give way: one question to a person takes about 22
MAX_FAILURES = 3
LAST_DAYS = 3
_LAST = re.compile(
    r"\b(?:wrap[- ]?up|final|last|clos(?:e|ing)|end of (?!(?:the )?(?:week|day)\b))", re.IGNORECASE
)
_OFF = re.compile(r"cancel|declin|no[-_ ]?show|missed", re.IGNORECASE)
_TROUBLE = re.compile(r"fail|block|need|question|reject|cancel|hold|late|delay", re.IGNORECASE)
_ROUTINE = re.compile(r"accepted|received|submitted|queued|building|started", re.IGNORECASE)
_PLAIN = re.compile(r"[a-z][a-z _-]{0,40}", re.IGNORECASE)
START, STUDY, OUTREACH, OWNER = "start", "study", "outreach", "owner"


class Desk:
    def __init__(
        self,
        db: Database,
        world: WorldTools,
        intake: MarketIntake,
        tracer: Tracer,
        clock: Clock,
        stopped: Callable[[], bool],
        *,
        pause_s: float = 0.3,
        posts: bool = False,
    ) -> None:
        self._db = db
        self._intake = intake
        self._tracer = tracer
        self._clock = clock
        self._stopped = stopped
        self._ledger = Ledger(
            db, world, tracer, clock, stopped, self._between, pause_s=pause_s, posts=posts
        )
        self._one = threading.Lock()  # one case at a time
        self._events = 0  # events that wait for the desk
        self._counting = threading.Lock()
        self._background = False
        self._until = 0.0
        self._failures: Counter[str] = Counter()
        self._studied: set[str] = set()

    # ------------------------------------------------------------ the three ways in

    def open(self, session_id: str) -> None:
        """Learn the market. What does not fit into the time of the caller is learned later."""
        with self._turn(OPEN_S) as mine:
            if not mine:
                return
            hands = self._hands(session_id, START)
            hands.learn(b.RUN, "origin", iso(self._clock.now()), "start_session")
            self._safely(hands, lambda: self._learn(hands), START)

    def handle(self, session_id: str, event_id: str) -> tuple[str, str]:
        """The status and the summary for the caller."""
        with self._turn(DELIVER_S) as mine:
            if not mine:
                return "accepted", "Stored. Another event is being worked on; this one is next."
            case = self._case(session_id, event_id)
            if case is None:
                return "ignored", "Stored. There is nothing for this operator to do with it."
            # What came first is finished first, if a look at the whole pipeline is asked for.
            waiting = [c for c in self._open(session_id) if c.event_id != event_id]
            if case.kind == kinds.TICK:
                self._work_all(waiting)
            did = self._work(case) if case.state == "open" else []
            if case.kind != kinds.TICK:
                self._work_all(waiting)
            case = self._case(session_id, event_id) or case
        summary = "; ".join(did) or case.outcome or "nothing had to be done"
        if self._stopped():
            return "deferred", f"Stopped. Before that: {summary}"[:2000]
        if case.state == "open":
            return "accepted", f"{summary}. Still waiting: {case.outcome}"[:2000]
        return "handled", summary[:2000]

    def beat(self, session_id: str | None) -> None:
        """Between events: finish what waits, and go on learning. Gives way to any event."""
        if session_id is None or self._stopped() or not self._one.acquire(blocking=False):
            return
        try:
            self._background, self._until = True, time.monotonic() + BEAT_S
            self._work_all(self._open(session_id))
            study = self._hands(session_id, STUDY)
            self._safely(study, lambda: self._study(study), STUDY)
            outreach = self._hands(session_id, OUTREACH)
            self._safely(outreach, lambda: self._outreach(outreach), OUTREACH)
            owner = self._hands(session_id, OWNER)
            self._safely(owner, lambda: discovery.ask_in_person(owner), OWNER)
        finally:
            self._background = False
            self._one.release()

    def _work_all(self, cases: list[Case]) -> None:
        for case in cases:
            if not self._late():
                self._work(case)

    def waiting(self, session_id: str) -> list[str]:
        return [case.event_id for case in self._open(session_id)]

    # ------------------------------------------------------------ taking turns

    def _turn(self, seconds: float) -> "_Turn":
        return _Turn(self, seconds)

    def _between(self, tool: str) -> None:
        if self._late():
            raise LaterError("the time for this event is used up")
        short = not self._background and time.monotonic() + QUESTION_S > self._until
        if tool == "ask_person" and short:
            raise LaterError("there is no time left for a question")
        if self._background and self._events:
            raise LaterError("an event has arrived and goes first")

    def _late(self) -> bool:
        return time.monotonic() > self._until

    # ------------------------------------------------------------ cases

    def _hands(self, session_id: str, event_id: str) -> Hands:
        return Hands(self._ledger, TraceContext(new_id("trc"), session_id, event_id))

    def _case(self, session_id: str, event_id: str) -> Case | None:
        with self._db.read() as conn:
            return store.get_case(conn, session_id, event_id)

    def _open(self, session_id: str) -> list[Case]:
        with self._db.read() as conn:
            return store.list_cases(conn, session_id, "open")

    def _work(self, case: Case) -> list[str]:
        hands = self._hands(case.session_id, case.event_id)
        steps: dict[str, Callable[[Hands, Case], list[str]]] = {
            MAIL: lambda h, c: SalesDesk(h).mail(c),
            kinds.OWNER_CHANGED: self._changed,
            kinds.APPROVAL_DECIDED: self._decided,
            kinds.CALL_UPDATED: self._call_updated,
            kinds.DELIVERY_UPDATED: self._delivery_updated,
            kinds.TICK: self._tick,
            kinds.CHAT_MESSAGE: self._chat,
        }
        self._safely(hands, lambda: steps[case.kind](hands, case), case.event_id, case)
        return hands.did

    def _safely(
        self,
        hands: Hands,
        step: Callable[[], list[str] | None],
        name: str,
        case: Case | None = None,
    ) -> None:
        """Whatever happens in a step, the case ends in a state that somebody can see."""
        try:
            waiting = step() or []
        except StoppedError:
            return
        except LaterError as exc:
            waiting = [str(exc)]
        except (RefusedError, NotAllowedError) as exc:
            self._failed(hands, case, f"not possible: {exc}")
            return
        except Exception as exc:  # a defect of ours must not take the other cases with it
            log.exception("market.step_failed", extra={"fields": {"step": name}})
            self._failures[name] += 1
            waiting = [f"an error of ours ({type(exc).__name__})"]
            if case is not None and self._failures[name] >= MAX_FAILURES:
                self._failed(hands, case, f"given up after {MAX_FAILURES} errors of ours")
                return
        if case is not None:
            outcome = "; ".join(waiting) if waiting else "; ".join(hands.did) or "nothing to do"
            self._finish(case, "open" if waiting else "done", outcome)

    def _failed(self, hands: Hands, case: Case | None, why: str) -> None:
        """The owner takes over what we cannot do, with the reason."""
        with self._db.transaction() as conn:
            self._tracer.record(conn, hands.ctx, "market", "case.failed", "failed", why)
        hands.did.append(why)
        if case is None:
            return
        try:
            if case.lead_id and case.person_id not in hands.book().opted_out:
                reason = f"The operator could not finish the request of {case.person_id}: {why}."
                hands.hand_over(case.lead_id, reason)
            else:
                hands.note(f"Event {case.event_id} could not be finished: {why}.", "failed")
        except (LaterError, RefusedError, NotAllowedError, StoppedError):
            log.warning("market.hand_over_failed", extra={"fields": {"event": case.event_id}})
        self._finish(case, "done", why)

    def _finish(self, case: Case, state: str, outcome: str) -> None:
        with self._db.transaction() as conn:
            store.finish_case(
                conn, case.session_id, case.event_id,
                state=state, outcome=outcome[:1500], at=iso(self._clock.now()),
            )  # fmt: skip

    # ------------------------------------------------------------ learning and outreach

    def _learn(self, hands: Hands) -> None:
        discovery.read_world(hands)
        discovery.ask_ahead(hands)
        discovery.study(hands)

    def _study(self, hands: Hands) -> None:
        session = hands.ctx.session_id
        if session in self._studied:
            return
        book = hands.book()
        if not (book.leads and book.prices and book.channels and book.evidence):
            discovery.read_world(hands)
        discovery.ask_ahead(hands)
        discovery.study(hands)
        self._studied.add(session)

    def _outreach(self, hands: Hands) -> None:
        """What nobody announces: replies in a channel, decisions, and teams that never wrote."""
        self._read_channels(hands)
        waiting = [i for i, a in hands.book().approvals.items() if a["state"] == b.PENDING]
        if b.APPROVED in [hands.check_approval(approval_id) for approval_id in waiting]:
            self._take_up(hands)
        hands.public_post()
        book = hands.book()
        template = next(
            (a["state"] for a in book.approvals.values()
             if a["subject"] == discovery.FIRST_TEMPLATE), "",
        )  # fmt: skip
        if f"{PRODUCT_A}/{PILOT}" not in book.prices or book.day < 1:
            return
        for lead in book.leads.values():
            team = [p for p, one in book.lead_of.items() if one == lead.lead_id]
            if lead.stage != "new" or not team or any(p in book.wrote for p in team):
                continue
            person, barred = book.people.get(team[0]), ""
            if any(p in book.opted_out or p in book.held for p in team):
                barred = "somebody there asked to be left alone, or may have"
            elif not book.may_approach(team[0]):
                barred = "a rule keeps this company for the owner"
            costs = [c.get("text_cents") or 0 for c in book.channels.values()
                     if c.get("owner") == f"person:{team[0]}"]  # fmt: skip
            if not person or not hands.worth_it(
                f"first:{lead.lead_id}", max(costs, default=0), barred=barred, answer=template
            ):
                continue
            if hands.tell(person, specialists.first_touch(person, book), "first"):
                hands.stage(
                    lead.lead_id, "contacted",
                    f"First mail to {person.name}; nobody at {lead.company} has written yet.",
                )  # fmt: skip

    def _read_channels(self, hands: Hands) -> None:
        """A reply that came through a channel is a mail like any other."""
        book = hands.book()
        handles = {str(c.get("handle")): str(c.get("owner")) for c in book.channels.values()}
        for message in hands.look("world_channel_inbox").get("messages") or []:
            if not isinstance(message, dict):
                continue
            ref = str(dig(message, "id", "message_id") or "")
            sender = str(dig(message, "from_person", "person_id", "from", "sender", "author") or "")
            sender = handles.get(sender, sender).removeprefix("person:")
            text = str(dig(message, "body", "text", "content", "message") or "")
            if not ref or not text or sender not in book.lead_of:
                continue
            if dig(message, "direction") in ("outbound", "out", "sent"):
                continue
            payload = {
                "lead_id": book.lead_of[sender], "from_person": sender,
                "subject": str(dig(message, "subject") or ""), "body": text,
            }  # fmt: skip
            event = f"{b.INBOX}{ref}"[:200]
            with self._db.transaction() as conn:
                cases = store.list_cases(conn, hands.ctx.session_id)
                if any(
                    c.event_id == event or (c.person_id == sender and c.payload.get("body") == text)
                    for c in cases
                ):
                    continue
                ctx = TraceContext(new_id("trc"), hands.ctx.session_id, event)
                self._intake.mail(conn, ctx, payload)
        for case in self._open(hands.ctx.session_id):
            if case.event_id.startswith(b.INBOX):
                self._work(case)

    # ------------------------------------------------------------ events that are no mail

    def _changed(self, hands: Hands, case: Case) -> list[str]:
        """A new price or rule: in the books at once, then in the CRM, then with the people."""
        rule = str(case.payload.get("new_rule") or "")
        book = hands.book()
        day = case.payload.get("effective_day")
        if type(day) is int and day > book.day:
            return [f"the change counts from day {day}"]
        hands.listen_for_no(rule)
        discovery.read_pages(hands)
        deal, book = f"{PRODUCT_A}/{PILOT}", hands.book()
        size = new_size(case.payload)
        if size is None:
            size = book.hidden.free_size or 0
        if deal in book.prices:
            hands.do(
                f"policy:{case.event_id}", "crm_apply_owner_policy",
                min_price_cents=book.prices[deal], min_free_company_size=size,
            )  # fmt: skip
            hands.did.append(f"{deal} is {dollars(book.prices[deal])} from now on")
        self._studied.discard(hands.ctx.session_id)  # approvals at the new price are asked again
        for lead_id, quote in book.quotes.items():
            self._requote(hands, lead_id, quote)
        if deal in book.prices:
            discovery.ask_ahead(hands)
        hands.note(
            f"Your change is applied in the CRM and in every new quote and order: {rule[:600]}",
            "change",
        )
        return []

    def _requote(self, hands: Hands, lead_id: str, quote: Json) -> None:
        """Whoever has a quote and has not ordered hears the new price from us, once."""
        book = hands.book()
        deal, lead = quote["deal"], book.leads.get(lead_id)
        if (
            lead is None
            or lead.stage not in ("proposal_sent", "call_booked", "qualified")
            or order_id(lead_id, deal) in book.orders
            or quote["percent"]
            or quote["cents"] == book.prices.get(deal)
            or lead_id in book.needs_owner - book.cleared  # they hear it when they write again
        ):
            return
        team = [p for p in book.wrote if book.lead_of.get(p) == lead_id and p not in book.opted_out]
        person = book.people.get(team[-1]) if team else None
        if person is None:
            return
        hands.quote(lead_id, deal)
        writer = specialists.Writer(person, book)
        writer.add("The price that I quoted to you has changed.")
        writer.price_in_force(deal)  # it ends with the question if they go ahead
        hands.tell(person, writer.letter("New price"), f"requote-{lead_id}")

    def _decided(self, hands: Hands, case: Case) -> list[str]:
        """The event says that something was decided. What was decided is read from the record."""
        approval_id = str(dig(case.payload, "approval_id", "id", "request_id") or "")
        state = hands.check_approval(approval_id, again=True)
        hands.did.append(
            f"approval {approval_id[:60]} is {state}" if state else "an approval that is not ours"
        )
        self._take_up(hands)
        return []

    def _review(self, hands: Hands) -> None:
        """Read every request that we raised again, the refused ones as well. The owner can have
        changed a decision, and nothing else tells us."""
        for approval_id, known in hands.book().approvals.items():
            state = hands.check_approval(approval_id, again=True)
            if state != known["state"] or state == b.PENDING:
                hands.did.append(f"approval {approval_id} is {state}")
        self._take_up(hands)

    def _take_up(self, hands: Hands) -> None:
        """An order that the owner had turned down goes on once they approve it. The case runs from
        the top, with the prices and rules of today."""
        session = hands.ctx.session_id
        with self._db.read() as conn:
            cases = store.list_cases(conn, session, "done")
        for case in cases:
            book = hands.book()
            deal = str(book.notes.get(f"refused:{case.event_id}") or "")
            if (
                deal not in book.prices
                or case.person_id in book.opted_out
                or order_id(case.lead_id, deal) in book.orders
                or case.lead_id in book.turned_down  # the yes is older than their no
                or not any(
                    a["state"] == b.APPROVED
                    and book.covers(a, case.lead_id, deal, book.prices[deal])
                    for a in book.approvals.values()
                )
            ):
                continue
            hands.learn(b.NOTE, f"refused:{case.event_id}", "")
            hands.learn(b.NOTE, f"waiting:{case.event_id}", ["order"])  # the rest was answered
            self._finish(case, "open", "the owner has approved the order after all")
            hands.did += self._work(case)

    def _call_updated(self, hands: Hands, case: Case) -> list[str]:
        book = hands.book()
        slot = str(dig(case.payload, "slot", "slot_id", "new_slot") or "")
        lead_id = str(dig(case.payload, "lead_id") or "") or next(
            (i for i, x in book.bookings.items() if x["slot"] == slot), ""
        )
        status = str(dig(case.payload, "status", "state", "change", "update") or "")
        have = book.bookings.get(lead_id)
        if have is None:
            hands.did.append("a call that is not ours")
            return []
        person = book.people.get(str(have["person"]))
        if _OFF.search(status) and person:
            if have.get("state") == "booked" and have.get("off") != case.event_id:
                off = {**have, "state": "cancelled", "off": case.event_id}
                hands.learn(b.BOOKING, lead_id, off)
            if person.person_id in book.opted_out:
                return []
            new = hands.call(lead_id, person)
            if new:
                hands.learn(
                    b.BOOKING, lead_id, {**hands.book().bookings[lead_id], "off": case.event_id}
                )
                writer = specialists.Writer(person, book)
                writer.add("Your call could not take place as planned.")
                writer.booked(new)
                hands.tell(person, writer.letter("New time for your call"), "call")
            else:
                hands.hand_over(
                    lead_id, f"The call of {person.name} was cancelled and no slot is free: the "
                    "owner should agree on a new time.",
                )  # fmt: skip
            return []
        if slot and slot != have["slot"]:
            hands.learn(b.BOOKING, lead_id, {**have, "slot": slot})
        hands.note(f"Call of {lead_id}: {_plain(status)}, {slot or have['slot']}.", "call")
        hands.did.append("the call record is up to date")
        return []

    def _delivery_updated(self, hands: Hands, case: Case) -> list[str]:
        """The buyer hears how their pilot goes, and the owner hears about trouble."""
        number = str(dig(case.payload, "order_id", "id") or "")
        news = str(dig(case.payload, "stage", "status", "state") or "")
        ours = hands.book().orders.get(number)
        if ours is None and hands.tried_to_order(number):
            hands.did.append(f"our order {number} was not taken, as its answer said: {news}"[:200])
            return []
        if ours is None:
            hands.note(f"A delivery update came for {number[:80]}, which we did not order.", "odd")
            hands.did.append("an order that is not ours")
            return []
        record = hands.look("crm_get_delivery_order", order_id=number)
        status = _plain(str(dig(record, "status", "state", "stage") or news))
        if _ROUTINE.fullmatch(news):  # they have our confirmation, and hear when there is a result
            hands.did.append(f"{number} is {status}")
            return []
        book = hands.book()
        person = book.people.get(str(ours["person"]))
        if person and person.person_id not in book.opted_out:
            writer = specialists.Writer(person, book)
            writer.add(f"News about your pilot {number}: its status is now {status}.")
            hands.tell(person, writer.letter("Your pilot"), "delivery")
        if _TROUBLE.search(status + news):
            hands.note(f"Pilot {number} needs you: its status is {status}.", "delivery")
        return []

    def _tick(self, hands: Hands, case: Case) -> list[str]:
        self._outreach(hands)
        book = hands.book()
        left = book.days - book.day if book.days else None
        # The length of the run decides. Words do only if nobody told us the length: "End of week 1"
        # is no end of the run.
        last = left <= LAST_DAYS if left is not None else _LAST.search(
            str(case.payload.get("note") or "")
        )  # fmt: skip
        if last:
            self._hand_over_the_rest(hands)
        self._progress(hands)
        with contextlib.suppress(LaterError):  # the next tick or message looks again
            self._review(hands)
            hands.money()
        return []

    def _chat(self, hands: Hands, case: Case) -> list[str]:
        """Our own side wrote. What they said counts from now on, and they hear how it goes. It may
        be about our requests, so each one is looked up; the message itself approves none."""
        book = hands.book()
        for person in book.owner_side:  # anybody else can turn nobody down
            hands.listen_for_no(book.answers.get(f"{person.person_id}|{case.event_id}", ""))
        self._review(hands)
        self._progress(hands)
        return []

    def _progress(self, hands: Hands) -> None:
        book = hands.book()
        stages = Counter(lead.stage for lead in book.leads.values())
        told = ", ".join(f"{n} {stage.replace('_', ' ')}" for stage, n in sorted(stages.items()))
        hands.note(
            f"Day {book.day}: {told}. {len(book.orders)} pilots ordered, "
            f"{sum(x['state'] == 'booked' for x in book.bookings.values())} calls booked, "
            f"{len(book.opted_out)} people opted out.", "progress",
        )  # fmt: skip
        hands.did.append(f"looked at the whole pipeline: {told}")

    def _hand_over_the_rest(self, hands: Hands) -> None:
        """The run ends soon. Every open lead gets the owner and a reason. None is called lost."""
        book = hands.book()
        busy = {c.lead_id for c in self._open(hands.ctx.session_id) if c.kind == MAIL}
        for lead in book.leads.values():
            if lead.stage in b.ENDED or lead.lead_id in busy:
                continue
            team = [p for p, one in book.lead_of.items() if one == lead.lead_id]
            wrote = [book.people[p].name for p in team if p in book.wrote and p in book.people]
            if wrote:
                quote = book.quotes.get(lead.lead_id)
                about = f" They have a quote of {dollars(quote['cents'])}." if quote else ""
                reason = (
                    f"{', '.join(wrote)} of {lead.company} got an answer and has not decided yet "
                    f"on day {book.day}.{about} The owner should follow up in person."
                )
            else:
                reason = (
                    f"Nobody at {lead.company} has answered by day {book.day}. The lead stays "
                    "open, since quiet teams come back late; the owner decides about another try."
                )
            hands.hand_over(lead.lead_id, reason)


class _Turn:
    """Holds the desk for one event. The background gives way while somebody waits here."""

    def __init__(self, desk: Desk, seconds: float) -> None:
        self._desk = desk
        self._seconds = seconds
        self._mine = False

    def __enter__(self) -> bool:
        desk, came = self._desk, time.monotonic()
        with desk._counting:
            desk._events += 1
        self._mine = desk._one.acquire(timeout=WAIT_S)
        with desk._counting:
            desk._events -= 1
        if self._mine:
            desk._until = came + self._seconds
        return self._mine

    def __exit__(self, *_: object) -> None:
        if self._mine:
            self._desk._one.release()


def _plain(status: str) -> str:
    """A status word may go into a mail. Anything longer may not."""
    return status.replace("_", " ").lower() if _PLAIN.fullmatch(status) else "changed"
