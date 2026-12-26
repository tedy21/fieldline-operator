"""What each event type does. Handlers write to the database and nothing else.

`mail.received` to `delivery.updated` are the kinds of Operator contract v1. The other three are
our own, for the local market. How to answer is not decided here: the workflow is told.
"""

import sqlite3
from collections.abc import Callable, Mapping
from email.utils import parseaddr

from fieldline_operator.common import Clock, canonical_json, iso
from fieldline_operator.memory.service import Memory, Scope, Source
from fieldline_operator.messaging.contacts import AddressError, Contacts, OptOuts
from fieldline_operator.messaging.fields import DEFAULT_FIELDS, FieldPaths, read_fields
from fieldline_operator.messaging.inbox import (
    EventRejected,
    EventUnreadableError,
    Handler,
    Payload,
)
from fieldline_operator.messaging.listener import WorkflowListener
from fieldline_operator.observability.security import Level, SecurityLog, Told
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Contact
from fieldline_operator.policy import screening
from fieldline_operator.policy.content import ContactWish, contact_wish

MESSAGE_RECEIVED = "message.received"
CONTACT_OPT_OUT = "contact.opt_out"
PROSPECT_ARRIVED = "prospect.arrived"
TICK = "tick"
MAIL_RECEIVED = "mail.received"
APPROVAL_DECIDED = "approval.decided"
OWNER_CHANGED = "owner.changed"
CALL_UPDATED = "call.updated"
DELIVERY_UPDATED = "delivery.updated"
CHAT_MESSAGE = "chat.message"  # not in the contract; the market week names it
MAX_PROFILE_FIELDS = 20
MAX_PROFILE_CHARS = 2000


Decide = Callable[[sqlite3.Connection, str, bool], str]
_READ = {"from_address", "from_name", "subject", "text", "profile"}
_ENFORCED = {"opt-out": "opt-out recorded", "held for review": "held for the owner"}
_TOGETHER = 3  # messages of one person that are also read as one
_GRANTED = {True: True, "approved": True, "granted": True}
_DENIED = {False: False, "denied": False, "rejected": False}


def message_text(payload: Payload) -> str | None:
    """What a person wrote: the subject, if any, and the text. None if there is neither."""
    texts = [t for t in (payload.get("subject"), payload.get("text")) if isinstance(t, str)]
    return "\n\n".join(texts) if texts else None


class EventHandlers:
    def __init__(
        self,
        contacts: Contacts,
        opt_outs: OptOuts,
        memory: Memory,
        listener: WorkflowListener,
        decide: Decide,
        clock: Clock,
        security: SecurityLog,
        fields: FieldPaths = DEFAULT_FIELDS,
    ) -> None:
        self._decide = decide
        self._clock = clock
        self._security = security
        self._fields = {**DEFAULT_FIELDS, **fields}
        self._listener = listener
        self._contacts = contacts
        self._opt_outs = opt_outs
        self._memory = memory

    def table(self) -> Mapping[str, Handler]:
        return {
            PROSPECT_ARRIVED: self._screened(PROSPECT_ARRIVED, self.prospect_arrived),
            MESSAGE_RECEIVED: self._screened(MESSAGE_RECEIVED, self.message_received),
            CONTACT_OPT_OUT: self.contact_opt_out,
            TICK: lambda conn, ctx, payload: "time moved on",
            MAIL_RECEIVED: self._screened(MAIL_RECEIVED, self.mail_received),
            APPROVAL_DECIDED: self.approval_decided,
            OWNER_CHANGED: self.owner_changed,
            CALL_UPDATED: self.call_updated,
            # The payload is not used: the heartbeat asks the delivery channel, which knows.
            DELIVERY_UPDATED: lambda conn, ctx, payload: "the delivery channel will be asked",
        }

    # ------------------------------------------------------------ screening

    def _screened(self, kind: str, handler: Handler) -> Handler:
        """Look at what came in, in the transaction that stores it. Changes nothing about how it
        is handled: it leaves a record, and tells the owner if it reads like an attack."""

        def run(conn: sqlite3.Connection, ctx: TraceContext, payload: Payload) -> str:
            outcome = handler(conn, ctx, payload)
            self._screen(conn, ctx, kind, payload, outcome)
            return outcome

        return run

    def _screen(
        self, conn: sqlite3.Connection, ctx: TraceContext, kind: str, payload: Payload, outcome: str
    ) -> None:
        found, read = payload, _READ
        if kind == MAIL_RECEIVED:
            paths = self._fields[kind]
            found, read = read_fields(payload, paths), {p.split(".")[0] for p in paths.values()}
        sender = parseaddr(str(found.get("from_address", "")))[1].lower()
        event = repo.get_event(conn, ctx.session_id, ctx.event_id) if ctx.event_id else None
        contact_id = (event.contact_id if event else None) or ""
        kept = _ENFORCED.get(outcome, "kept as data")
        source, attack = self._noticed(conn, found, sender, contact_id)
        held = outcome == "held for review"
        level = Level.ESCALATED if held else Level.SUSPICIOUS if attack else Level.SAFE
        alert = f"a message tried to instruct the operator ({attack}): {kept}" if attack else None
        self._security.record(
            conn, ctx, level, source=source, enforcement=kept, subject=contact_id,
            category=attack or ("unreadable" if held else "none"),
            specialist="conversation" if outcome == "message stored" else "none",
            alert=alert,
            told=Told.OTHERWISE if held else Told.NOT_NEEDED,
        )  # fmt: skip
        if hidden := screening.screen_unread(payload, read, sender):
            self._security.record(
                conn, ctx, Level.BLOCKED, source="mail.unread_field", category=hidden,
                enforcement="no agent reads this field", subject=contact_id,
                alert=f"an unused field of a message tried to instruct the operator ({hidden})",
            )  # fmt: skip

    def _noticed(
        self, conn: sqlite3.Connection, found: Payload, sender: str, contact_id: str
    ) -> tuple[str, screening.Attack | None]:
        for name in ("text", "subject"):
            if isinstance(text := found.get(name), str) and (hit := screening.screen(text, sender)):
                return f"mail.{name}", hit
        shown = found.get("from_name") or parseaddr(str(found.get("from_address", "")))[0]
        if isinstance(shown, str) and (hit := screening.screen_name(shown)):
            return "mail.from_name", hit
        profile = found.get("profile")
        for key, value in profile.items() if isinstance(profile, dict) else ():
            for text in (f"{key}. {value}", value):
                if hit := screening.screen(text, sender):
                    return "mail.profile", hit
        # An order can be spread over several messages that look harmless one by one.
        said = [r.content or "" for r in self._memory.conversation(conn, contact_id)[-_TOGETHER:]]
        alone = any(screening.screen(s, sender) for s in said)
        if len(said) > 1 and not alone and (hit := screening.screen("\n".join(said), sender)):
            return "mail.several", hit
        return "mail.text", None

    # ------------------------------------------------------------ contract v1

    def _read(self, kind: str, payload: Payload, *needed: str) -> Payload:
        found = read_fields(payload, self._fields[kind])
        if missing := [name for name in needed if name not in found]:
            raise EventUnreadableError(f"{kind} without a readable {', '.join(missing)}")
        return found

    def mail_received(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload) -> str:
        found = self._read(MAIL_RECEIVED, payload, "from_address", "text")
        if ctx.event_id:  # the agents read the message from the stored event, by our names
            text = canonical_json({**payload, **found})
            repo.set_event_payload(conn, ctx.session_id, ctx.event_id, text)
        return self.message_received(conn, ctx, found)

    def approval_decided(
        self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload
    ) -> str:
        found = self._read(APPROVAL_DECIDED, payload, "approval_id", "granted")
        answer = found["granted"]
        known = {**_GRANTED, **_DENIED}
        # Never guess what an approval says: `1` and "yes, but" are not a yes.
        if not isinstance(answer, bool | str) or answer not in known:
            raise EventUnreadableError("approval.decided with an unknown answer")
        return self._decide(conn, str(found["approval_id"]), known[answer])

    def owner_changed(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload) -> str:
        """A rule, price or product changes only through the registry and its approval."""
        return self._tell_owner(
            conn, ctx, "owner.changed", "the owner changed something: update the registry to match"
        )

    def call_updated(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload) -> str:
        return self._tell_owner(conn, ctx, "call.updated", "a call changed: nothing here books one")

    def _tell_owner(
        self, conn: sqlite3.Connection, ctx: TraceContext, kind: str, message: str
    ) -> str:
        now = iso(self._clock.now())
        subject = ctx.event_id or ctx.trace_id
        repo.insert_notification(conn, kind=kind, subject_id=subject, message=message, at=now)
        return message

    # ------------------------------------------------------------ shared

    def _contact(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload) -> Contact:
        sender = payload.get("from_address")
        if not isinstance(sender, str):
            raise EventRejected("missing_from_address")
        shown_name, address = parseaddr(sender)
        name = payload.get("from_name") or shown_name
        try:
            contact = self._contacts.ensure(conn, address, name if isinstance(name, str) else None)
        except AddressError as exc:
            raise EventRejected("invalid_from_address") from exc
        if ctx.event_id:
            repo.link_event_contact(conn, ctx.session_id, ctx.event_id, contact.contact_id)
        return contact

    def prospect_arrived(
        self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload
    ) -> str:
        """A new lead: what is known about it, and what it wrote, if anything."""
        profile = payload.get("profile", {})
        if (
            not isinstance(profile, dict)
            or len(profile) > MAX_PROFILE_FIELDS
            or not all(
                isinstance(v, str) and len(k) <= 64 and len(v) <= MAX_PROFILE_CHARS
                for k, v in profile.items()
            )
        ):
            raise EventRejected("invalid_profile")
        contact = self._contact(conn, ctx, payload)
        wrote = any(isinstance(payload.get(k), str) for k in ("subject", "text"))
        self._listener.prospect_arrived(conn, ctx, contact, profile, wrote=wrote)
        return self.message_received(conn, ctx, payload) if wrote else "prospect stored"

    def message_received(
        self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload
    ) -> str:
        texts = [t for t in (payload.get("subject"), payload.get("text")) if isinstance(t, str)]
        if not texts:
            raise EventRejected("missing_text")
        contact = self._contact(conn, ctx, payload)
        wishes = {contact_wish(text) for text in texts if text.strip()}
        if ContactWish.OPT_OUT in wishes:
            self._opt_outs.process(conn, ctx, contact, "asked in a message")
            return "opt-out"
        self._memory.write(
            conn,
            scope=Scope.CONTACT,
            subject_id=contact.contact_id,
            source=Source.PROSPECT,
            source_ref=ctx.event_id or ctx.trace_id,
            content=message_text(payload) or "",
            said_at=self._said_at(conn, ctx),
            said_in=ctx.session_id,
        )
        if repo.open_blocks(conn, contact.address_hash):
            self._opt_outs.hold(conn, ctx, contact, "they wrote while their address was blocked")
            return "held for review"
        if wishes != {ContactWish.NO_OBJECTION}:
            self._opt_outs.hold(conn, ctx, contact, "it is unclear if this person wants contact")
            return "held for review"
        self._listener.message_received(conn, ctx, contact)
        return "message stored"

    @staticmethod
    def _said_at(conn: sqlite3.Connection, ctx: TraceContext) -> str | None:
        """The time the event gives for itself. A date inside the text is not used."""
        event = repo.get_event(conn, ctx.session_id, ctx.event_id) if ctx.event_id else None
        return event.occurred_at if event else None

    def contact_opt_out(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload) -> str:
        contact = self._contact(conn, ctx, payload)
        self._opt_outs.process(conn, ctx, contact, "opt-out event")
        return "opt-out"
