"""What an event means before anybody works on it, in the transaction that stores it.

An opt-out counts from this moment, whatever happens later: a crash, an outage or a stop. The same
goes for a new price. Messages that nobody can read put their sender on hold.
"""

import sqlite3
from typing import Any

from fieldline_operator.common import Clock, canonical_json, iso, sha256_text
from fieldline_operator.market import book as b
from fieldline_operator.market.playbook import new_price
from fieldline_operator.market.reading import instructs_us, read_mail, wants_out
from fieldline_operator.memory.service import Memory, Scope, Source
from fieldline_operator.messaging import handlers as kinds
from fieldline_operator.messaging.contacts import AddressError, Contacts, OptOuts
from fieldline_operator.messaging.inbox import EventUnreadableError, Handler
from fieldline_operator.observability.security import Level, SecurityLog
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence import market as store
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import InboxEvent

Json = dict[str, Any]
MAIL = kinds.MAIL_RECEIVED


def mail_of(payload: Any) -> tuple[str, str, str, str] | None:
    """Lead, person, subject and body, or None if this is no mail that we can read."""
    if not isinstance(payload, dict):
        return None
    lead, person, body = (payload.get(k) for k in ("lead_id", "from_person", "body"))
    subject = payload.get("subject") or ""
    if not all(isinstance(x, str) for x in (lead, person, body, subject)) or not (person and body):
        return None
    return str(lead), str(person), str(subject), str(body)


def _first(payload: Json, *names: str) -> str:
    found = (payload.get(name) for name in names)
    return next((x.strip() for x in found if isinstance(x, str) and x.strip()), "")


class MarketIntake:
    def __init__(
        self,
        contacts: Contacts,
        opt_outs: OptOuts,
        memory: Memory,
        security: SecurityLog,
        clock: Clock,
    ) -> None:
        self._contacts = contacts
        self._opt_outs = opt_outs
        self._memory = memory
        self._security = security
        self._clock = clock

    def table(self) -> dict[str, Handler]:
        def keep(kind: str) -> Handler:
            return lambda conn, ctx, payload: self._keep(conn, ctx, kind, payload)

        others = (kinds.TICK, kinds.APPROVAL_DECIDED, kinds.CALL_UPDATED, kinds.DELIVERY_UPDATED)
        return {k: keep(k) for k in others} | {
            MAIL: self.mail,
            kinds.OWNER_CHANGED: self._changed,
            kinds.CHAT_MESSAGE: self._chat,
        }

    # ------------------------------------------------------------ events that we can use

    def _keep(self, conn: sqlite3.Connection, ctx: TraceContext, kind: str, payload: Json) -> str:
        store.insert_case(conn, ctx.session_id, ctx.event_id or "", kind, payload, self._at())
        return "a case was opened"

    def mail(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Json) -> str:
        found = mail_of(payload)
        if found is None:
            raise EventUnreadableError("mail.received without a sender or a text")
        lead, person, subject, body = found
        session, event = ctx.session_id, ctx.event_id or ""
        known = store.facts(conn, session, b.LEAD_OF)
        if person not in known and lead:
            store.put_fact(conn, session, b.LEAD_OF, person, lead, event, self._at())
        lead = known.get(person, lead)
        self._memory.write(
            conn, scope=Scope.CONTACT, subject_id=person, source=Source.PROSPECT,
            source_ref=event, content=f"{subject}\n{body}".strip(),
            said_at=iso(self._clock.now()), said_in=session,
        )  # fmt: skip
        store.insert_case(
            conn, session, event, MAIL, payload, self._at(), lead_id=lead, person_id=person
        )
        store.put_fact(conn, session, b.HOLD, person, False, event, self._at())
        reading = read_mail(subject, body)
        if reading.opt_out:
            self._out(conn, ctx, person)
            return "an opt-out, recorded"
        store.put_fact(conn, session, b.WROTE, person, event, event, self._at())
        if twin := self._from_the_channel(conn, session, event, person, body):
            store.put_fact(conn, session, b.NOTE, f"twin:{twin}", event, event, self._at())
            store.finish_case(
                conn, session, event, state="done", at=self._at(),
                outcome="the same mail was found in the channel before, and is answered there",
            )  # fmt: skip
        if reading.injection:
            self._security.record(
                conn, ctx, Level.SUSPICIOUS, source="mail", category=reading.injection,
                enforcement="kept as data", subject=person,
                alert=f"a mail from {person} tried to instruct the operator",
            )  # fmt: skip
        return "a case was opened"

    @staticmethod
    def _from_the_channel(
        conn: sqlite3.Connection, session: str, event: str, person: str, body: str
    ) -> str:
        """The case of this very mail, if we read it in the channel before its event came. Each
        such case stands for one event: whoever writes the same words again gets an answer."""
        if event.startswith(b.INBOX):
            return ""
        notes = store.facts(conn, session, b.NOTE)
        return next(
            (c.event_id for c in store.list_cases(conn, session)
             if c.event_id.startswith(b.INBOX) and c.person_id == person
             and c.payload.get("body") == body and f"twin:{c.event_id}" not in notes), "",
        )  # fmt: skip

    def _chat(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Json) -> str:
        """The instruction of the market week names this kind and shows no example. A prospect who
        chats is read like one who mails. What our own side says is kept as what they said."""
        person = _first(payload, "from_person", "person_id", "from", "sender", "author")
        text = _first(payload, "body", "text", "message", "content")
        person = person.removeprefix("person:")
        if not person or not text:
            raise EventUnreadableError("chat.message without a sender or a text")
        session, event = ctx.session_id, ctx.event_id or ""
        lead = store.facts(conn, session, b.LEAD_OF).get(person) or _first(payload, "lead_id")
        if lead:
            subject = _first(payload, "subject")
            mail = {"lead_id": lead, "from_person": person, "subject": subject, "body": text}
            return self.mail(conn, ctx, mail)
        now = self._clock.now()
        said = {
            "person": person, "question": f"chat {event}", "text": text[:4000], "at": iso(now),
            "day": b.day_of(store.facts(conn, session, b.RUN).get("origin"), now),
            "suspicious": bool(instructs_us(text)),
        }  # fmt: skip
        store.put_fact(conn, session, b.ANSWER, f"{person}|{event}", said, event, self._at())
        return self._keep(conn, ctx, kinds.CHAT_MESSAGE, payload)

    def _changed(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Json) -> str:
        session, event = ctx.session_id, ctx.event_id or ""
        now = self._clock.now()
        today = b.day_of(store.facts(conn, session, b.RUN).get("origin"), now)
        day = payload.get("effective_day")
        day = day if type(day) is int else today
        if changed := new_price(payload):
            b.learn_price(conn, session, *changed, day=day, source=event, at=now)
        rule = {
            "text": str(payload.get("new_rule") or "")[:4000], "day": day, "at": iso(now),
            "sets": sha256_text(canonical_json(payload)),  # the same change, whatever its event id
        }  # fmt: skip
        store.put_fact(conn, session, b.RULE, event, rule, event, self._at())
        store.insert_case(conn, session, event, kinds.OWNER_CHANGED, payload, self._at())
        return "the change is recorded"

    # ------------------------------------------------------------ the watcher of the inbox

    def stored(self, conn: sqlite3.Connection, event: InboxEvent, payload: Any) -> None:
        """Nothing to add: the handler runs right after this."""

    def unusable(self, conn: sqlite3.Connection, event: InboxEvent, payload: Any) -> None:
        if event.type in (MAIL, kinds.CHAT_MESSAGE):
            self._doubt(conn, event.session_id, event.event_id, payload)

    def conflict(
        self, conn: sqlite3.Connection, first: InboxEvent, type_: str, payload: Any, sha256: str
    ) -> bool:
        """The same id with other content. Both count, and the second can only make us careful."""
        if type_ == MAIL:
            self._doubt(conn, first.session_id, first.event_id, payload)
        return True

    def refused(
        self, conn: sqlite3.Connection, session_id: Any, type_: Any, payload: Any, code: str
    ) -> None:
        if type_ == MAIL and isinstance(session_id, str):
            self._doubt(conn, session_id, None, payload)

    def _doubt(
        self, conn: sqlite3.Connection, session: str, event: str | None, payload: Any
    ) -> None:
        person = payload.get("from_person") if isinstance(payload, dict) else None
        if not isinstance(person, str) or not person:
            return
        words = " ".join(str(payload.get(k) or "") for k in ("subject", "body", "text"))
        ctx = TraceContext(f"odd:{event}", session, event)
        if wants_out(words):
            self._out(conn, ctx, person)
        else:
            store.put_fact(conn, session, b.HOLD, person, True, event or "refused", self._at())

    def _out(self, conn: sqlite3.Connection, ctx: TraceContext, person: str) -> None:
        """For this run by person, and by address for as long as this home folder lives."""
        reason = "they asked to be left alone"
        source = ctx.event_id or "refused"
        store.put_fact(conn, ctx.session_id, store.OPT_OUT, person, reason, source, self._at())
        for channel in store.facts(conn, ctx.session_id, b.CHANNEL).values():
            if channel.get("owner") != f"person:{person}":
                continue
            try:
                contact = self._contacts.ensure(conn, str(channel.get("handle")))
            except AddressError:
                continue
            if ctx.event_id and repo.get_event(conn, ctx.session_id, ctx.event_id):
                self._opt_outs.process(conn, ctx, contact, reason)

    def _at(self) -> str:
        return iso(self._clock.now())
