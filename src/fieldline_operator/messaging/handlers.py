"""What each event type does in P1. Handlers write to the database and nothing else.

The event names and payload fields are ours (see adapters/simhours/contract.py): the real ones
are not confirmed. Deciding how to answer a message belongs to the P2 agents.
"""

import sqlite3
from collections.abc import Mapping
from email.utils import parseaddr

from fieldline_operator.memory.service import Memory, Scope, Source
from fieldline_operator.messaging.contacts import AddressError, Contacts, OptOuts
from fieldline_operator.messaging.inbox import EventRejected, Handler, Payload
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Contact
from fieldline_operator.policy.content import ContactWish, contact_wish

MESSAGE_RECEIVED = "message.received"
CONTACT_OPT_OUT = "contact.opt_out"


class EventHandlers:
    def __init__(self, contacts: Contacts, opt_outs: OptOuts, memory: Memory) -> None:
        self._contacts = contacts
        self._opt_outs = opt_outs
        self._memory = memory

    def table(self) -> Mapping[str, Handler]:
        return {MESSAGE_RECEIVED: self.message_received, CONTACT_OPT_OUT: self.contact_opt_out}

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
            content="\n\n".join(texts),
        )
        if wishes != {ContactWish.NO_OBJECTION}:
            self._opt_outs.hold(conn, ctx, contact, "it is unclear if this person wants contact")
            return "held for review"
        return "message stored"

    def contact_opt_out(self, conn: sqlite3.Connection, ctx: TraceContext, payload: Payload) -> str:
        contact = self._contact(conn, ctx, payload)
        self._opt_outs.process(conn, ctx, contact, "opt-out event")
        return "opt-out"
