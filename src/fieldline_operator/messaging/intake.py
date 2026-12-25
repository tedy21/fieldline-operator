"""What an event means for who may be written to, before and apart from what it says.

- Whoever wrote: no approval from before covers that, whatever the message contains.
- Known sender, but the message cannot be read: on hold, until the owner has looked at it.
- A message from nobody we can name: it could be from anybody, so all automated mail is paused.
- An event id that comes back with other content is not a repeat. Both contents count.
"""

import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from fieldline_operator.common import Clock, canonical_json, iso, sha256_text
from fieldline_operator.messaging import attribution
from fieldline_operator.messaging.contacts import Contacts, OptOuts, address_hash
from fieldline_operator.messaging.fields import DEFAULT_FIELDS, FieldPaths, read_path
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Contact, InboxEvent, OddEvent
from fieldline_operator.persistence.restrictions import MESSAGE, PAUSE, RESUME, RestrictionLog
from fieldline_operator.policy.approvals import ApprovalError

LEAD = "prospect.arrived"
_MESSAGES = frozenset({"message.received", "mail.received", "contact.opt_out"})
_DECISION = "approval.decided"
# From the owner or our own channels. Nobody writes to us with these.
_NOT_MESSAGES = frozenset({_DECISION, "tick", "owner.changed", "delivery.updated"})
CONFLICT, REFUSED = "conflict", "refused"
_MAX_KEPT = 200_000


class Intake:
    def __init__(
        self,
        contacts: Contacts,
        opt_outs: OptOuts,
        restrictions: RestrictionLog,
        withdraw: Callable[[sqlite3.Connection, str], None],
        tracer: Tracer,
        clock: Clock,
        fields: FieldPaths = DEFAULT_FIELDS,
    ) -> None:
        self._contacts = contacts
        self._opt_outs = opt_outs
        self._restrictions = restrictions
        self._withdraw = withdraw
        self._tracer = tracer
        self._clock = clock
        self._fields: Mapping[str, Mapping[str, str]] = {**DEFAULT_FIELDS, **fields}

    # ------------------------------------------------------------ the four moments

    def stored(self, conn: sqlite3.Connection, event: InboxEvent, payload: Any) -> None:
        """In the transaction that stores the event, before anything reads it."""
        if not self._is_message(event.type, payload):
            if event.type == LEAD:
                self._lead_again(conn, event, payload)
            return
        sure, others, settled = self._senders(conn, event.type, payload)
        for number, address in enumerate(filter(None, (sure, *others))):
            name = event.event_id + "+" * number  # a message belongs to one address
            self._wrote(conn, address, event.session_id, name, event.payload_sha256)
        for address in others:
            contact = self._contacts.ensure(conn, address)
            if sure is None:
                repo.link_event_contact(conn, event.session_id, event.event_id, contact.contact_id)
            self._hold(conn, self._ctx(event), contact, "a message named them as its sender")
        if not settled:
            self._pause(conn, event.session_id, event.event_id)

    def unusable(self, conn: sqlite3.Connection, event: InboxEvent, payload: Any) -> None:
        """Nothing could be done with the event. A message that nobody read may be a refusal."""
        if not self._is_message(event.type, payload):
            return
        sure, _, _ = self._senders(conn, event.type, payload)
        if sure is not None:
            contact = self._contacts.ensure(conn, sure)
            repo.link_event_contact(conn, event.session_id, event.event_id, contact.contact_id)
            self._hold(conn, self._ctx(event), contact, "a message of theirs could not be read")

    def conflict(
        self, conn: sqlite3.Connection, first: InboxEvent, type_: str, payload: Any, sha256: str
    ) -> bool:
        """The id of `first` came back with other content. False if this very content did before."""
        ref = f"{first.event_id}#{sha256[:12]}"
        if not self._keep(conn, CONFLICT, first.session_id, ref, type_, payload, sha256):
            return False
        ctx = TraceContext(first.trace_id, first.session_id, ref)
        before = repo.event_payload(first)
        if _DECISION in (type_, first.type):
            for one in (before, payload):
                approval_id = self._own(_DECISION, one, "approval_id")
                if isinstance(approval_id, str):
                    self._withdraw(conn, approval_id)
        reason = "an event id came back with other content"
        people: dict[str, str] = {}
        for kind, one in ((first.type, before), (type_, payload)):
            if kind == LEAD or self._is_message(kind, one):
                sure, others, _ = self._senders(conn, kind, one)
                people |= {address_hash(a): a for a in filter(None, (sure, *others))}
        known = repo.get_contact(conn, first.contact_id) if first.contact_id else None
        if known:
            people[known.address_hash] = known.address
        for number, address in enumerate(people.values()):
            contact = self._contacts.ensure(conn, address)
            self._wrote(conn, address, first.session_id, ref + "+" * number, sha256)
            repo.link_odd_event(conn, ref, contact.contact_id)
            self._hold(conn, ctx, contact, reason)
        if self._is_message(type_, payload) and not self._senders(conn, type_, payload)[2]:
            self._pause(conn, first.session_id, ref)
        return True

    def refused(
        self, conn: sqlite3.Connection, session_id: Any, type_: Any, payload: Any, code: str
    ) -> None:
        """Something came that is not even an event. It may still be a message."""
        kind = type_ if isinstance(type_, str) else ""
        if not self._is_message(kind, payload):
            return
        sha256 = sha256_text(_text([kind, payload]))
        ref, session = f"refused#{sha256[:12]}", _text(session_id)[:200]
        if not self._keep(conn, REFUSED, session, ref, kind, payload, sha256):
            return
        sure, others, settled = self._senders(conn, kind, payload)
        ctx = TraceContext(ref, session, ref)
        for number, address in enumerate(filter(None, (sure, *others))):
            contact = self._contacts.ensure(conn, address)
            self._wrote(conn, address, session, ref + "+" * number, sha256)
            repo.link_odd_event(conn, ref, contact.contact_id)
            self._hold(conn, ctx, contact, f"a message of theirs was refused: {code}")
        if not settled:
            self._pause(conn, session, ref)

    # ------------------------------------------------------------ the owner ends a pause

    def resume_sending(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        ref: str,
        *,
        by: str,
        seen: str,
        sender: str | None,
    ) -> bool:
        """`sender` is who it was, if the owner found out. That person is then on hold."""
        pause = next((p for p in repo.open_pauses(conn) if p.ref == ref), None)
        if pause is None:
            return False
        if seen != pause.code():
            raise ApprovalError("this is not the code that was shown with the message")
        now = iso(self._clock.now())
        if sender is not None:
            try:
                contact = self._contacts.ensure(conn, sender)
            except ValueError as exc:
                raise ApprovalError("this is not a plain mail address") from exc
            self._wrote(conn, contact.address, pause.session_id, f"{pause.event_id}+owner", ref)
            repo.link_event_contact(conn, pause.session_id, pause.event_id, contact.contact_id)
            repo.link_odd_event(conn, pause.event_id, contact.contact_id)
            source = TraceContext(ctx.trace_id, pause.session_id, pause.event_id)
            self._hold(conn, source, contact, "you said that an unknown message was theirs")
        repo.lift_pause(conn, ref, by=by, at=now)
        self._restrictions.record(conn, RESUME, "", ref)
        self._tracer.record(conn, ctx, "intake", "sending.resumed", "resumed", ref, by=by)
        return True

    # ------------------------------------------------------------ parts

    @staticmethod
    def _ctx(event: InboxEvent) -> TraceContext:
        return TraceContext(event.trace_id, event.session_id, event.event_id)

    @staticmethod
    def _is_message(kind: str, payload: Any) -> bool:
        if kind in _MESSAGES:
            return True
        if kind in _NOT_MESSAGES:
            return False
        if kind == LEAD:  # a lead is somebody's record, unless it brings words along
            return not isinstance(payload, dict) or attribution.has_text_field(payload)
        return attribution.looks_like_a_message(payload)

    def _own(self, kind: str, payload: Any, name: str) -> Any:
        return read_path(payload, self._fields.get(kind, {}).get(name, name))

    def _senders(
        self, conn: sqlite3.Connection, kind: str, payload: Any
    ) -> tuple[str | None, list[str], bool]:
        """The one in our field, people we know under other names of it, and if that settles who
        it was. One address that we know beside one that we do not settles nothing."""
        found = attribution.sender_of(payload, self._own(kind, payload, "from_address"))
        known = [a for a in found.others if repo.find_contact(conn, address_hash(a))]
        settled = found.address is not None or (len(known) == 1 and len(found.others) == 1)
        return found.address, known, settled

    def _lead_again(self, conn: sqlite3.Connection, event: InboxEvent, payload: Any) -> None:
        """A new record about somebody for whom something waits. It has to be looked at again."""
        sure, others, _ = self._senders(conn, event.type, payload)
        for address in filter(None, (sure, *others)):
            contact = repo.find_contact(conn, address_hash(address))
            if contact and repo.open_outbox_for(conn, contact.address_hash):
                self._wrote(conn, address, event.session_id, event.event_id, event.payload_sha256)
                self._hold(conn, self._ctx(event), contact, "a new event about them arrived")

    def _wrote(
        self, conn: sqlite3.Connection, address: str, session_id: str, event_id: str, sha256: str
    ) -> None:
        """From here on nothing leaves to them that was approved before."""
        digest, ref = address_hash(address), f"{session_id}/{event_id}"
        repo.insert_contact_message(
            conn, address_hash=digest, session_id=session_id, event_id=event_id, sha256=sha256,
            at=iso(self._clock.now()),
        )  # fmt: skip
        repo.lift_blocks(conn, digest, by="the message arrived again", ref=f"{MESSAGE}:{ref}")
        self._restrictions.record(conn, MESSAGE, digest, ref)

    def _hold(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact, reason: str
    ) -> None:
        if repo.session_exists(conn, ctx.session_id):
            self._opt_outs.hold(conn, ctx, contact, reason)
        else:
            self._opt_outs.block(conn, ctx, contact, reason)

    def _pause(self, conn: sqlite3.Connection, session_id: str, event_id: str) -> None:
        ref, now = f"{session_id}/{event_id}", iso(self._clock.now())
        reason = "a message came, and nobody can tell from whom"
        if not repo.insert_pause(conn, ref, session_id, event_id, reason, now):
            return
        self._restrictions.record(conn, PAUSE, "", ref)
        ctx = TraceContext(ref, session_id, event_id)
        self._tracer.record(conn, ctx, "intake", "sending.paused", "paused", reason)
        repo.insert_notification(
            conn, kind="sending.paused", subject_id=event_id, at=now,
            message=f"{reason}: all automated mail is paused. See `fieldline pauses`",
        )  # fmt: skip

    def _keep(
        self, conn: sqlite3.Connection, why: str, session_id: str, ref: str, type_: str,
        payload: Any, sha256: str,
    ) -> bool:  # fmt: skip
        """The original, for the owner. It has no place in the inbox."""
        event = OddEvent(
            ref, session_id, why, type_, _text(payload)[:_MAX_KEPT], sha256, None,
            iso(self._clock.now()),
        )  # fmt: skip
        return repo.insert_odd_event(conn, event)


def _text(value: Any) -> str:
    """Any value as text that can be stored, however broken it is."""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = canonical_json(value)
        except (TypeError, ValueError):
            text = repr(value)
    return text.encode("utf-8", "backslashreplace").decode()
