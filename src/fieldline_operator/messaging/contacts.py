"""Contacts, and the permanent opt-out list."""

import re
import sqlite3

from fieldline_operator.common import Clock, iso, new_id, sha256_text
from fieldline_operator.messaging.listener import WorkflowListener
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Contact
from fieldline_operator.policy import content
from fieldline_operator.policy.approvals import Approvals
from fieldline_operator.policy.engine import PolicyEngine
from fieldline_operator.policy.model import ActionKind

_ADDRESS = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+")
_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ .'\u2019-]){0,59}")


class AddressError(ValueError):
    """Not a plain mail address."""


def normalize_address(address: str) -> str:
    cleaned = address.strip().lower()
    if not _ADDRESS.fullmatch(cleaned):
        raise AddressError("not a plain mail address")
    return cleaned


def address_hash(address: str) -> str:
    """Tagged forms (ana+x@) are the same person, so they share one hash and one opt-out."""
    local, _, domain = normalize_address(address).partition("@")
    return sha256_text(f"{local.split('+', 1)[0] or local}@{domain}")


def _safe_name(name: str | None) -> str | None:
    """A name is untrusted text that a template will print, so it must look like a name."""
    cleaned = (name or "").strip()
    if not _NAME.fullmatch(cleaned) or (
        content.mentions_money(cleaned)
        or content.mentions_discount(cleaned)
        or content.asserts_capability(cleaned)
    ):
        return None
    return cleaned


class Contacts:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def ensure(self, conn: sqlite3.Connection, address: str, name: str | None = None) -> Contact:
        """Find or create a contact."""
        digest = address_hash(address)
        safe_name = _safe_name(name)
        found = repo.find_contact(conn, digest)
        if found:
            if safe_name and found.name is None:
                repo.set_contact_name(conn, found.contact_id, safe_name)
            return found
        contact = Contact(new_id("con"), normalize_address(address), digest, safe_name)
        repo.insert_contact(conn, contact, iso(self._clock.now()))
        return contact


class OptOuts:
    def __init__(
        self,
        policy: PolicyEngine,
        approvals: Approvals,
        tracer: Tracer,
        clock: Clock,
        listener: WorkflowListener | None = None,
    ) -> None:
        self._listener = listener
        self._policy = policy
        self._approvals = approvals
        self._tracer = tracer
        self._clock = clock

    def process(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact, reason: str
    ) -> bool:
        """Record the opt-out and cancel everything waiting for this person.

        Sends no acknowledgement. Returns False if the person had already opted out.
        """
        self._policy.decide_internal(conn, ctx, ActionKind.PROCESS_OPT_OUT)
        now = iso(self._clock.now())
        repo.close_hold(conn, contact.address_hash, state="opted_out", by="system", at=now)
        is_new = repo.insert_opt_out(
            conn, address_hash=contact.address_hash, event_id=ctx.event_id, reason=reason, at=now
        )
        cancelled = self._cancel_waiting(conn, contact, "opted out")
        self._tracer.record(
            conn,
            ctx,
            "opt_outs",
            "opt_out.recorded",
            "recorded" if is_new else "already_recorded",
            reason,
            contact_id=contact.contact_id,
            cancelled=cancelled,
        )
        if self._listener:
            self._listener.contact_opted_out(conn, ctx, contact)
        return is_new

    def hold(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact, reason: str
    ) -> None:
        """Send nothing more to this person until the owner has read their message."""
        if repo.is_opted_out(conn, contact.address_hash):
            return
        now = iso(self._clock.now())
        is_new = repo.insert_hold(
            conn, contact, session_id=ctx.session_id, event_id=ctx.event_id, reason=reason, at=now
        )
        cancelled = self._cancel_waiting(conn, contact, "contact on hold")
        self._tracer.record(
            conn,
            ctx,
            "opt_outs",
            "contact.held",
            "held" if is_new else "already_held",
            reason,
            contact_id=contact.contact_id,
            cancelled=cancelled,
        )
        if is_new:
            repo.insert_notification(
                conn, kind="contact.held", subject_id=contact.contact_id, message=reason, at=now
            )
        if self._listener:
            self._listener.contact_held(conn, ctx, contact)

    def review(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        contact: Contact,
        *,
        opt_out: bool,
        by: str,
    ) -> bool:
        """The owner's answer to a hold. Returns False if there was no open hold."""
        hold = repo.open_hold(conn, contact.address_hash)
        if hold is None:
            return False
        now = iso(self._clock.now())
        state = "opted_out" if opt_out else "cleared"
        repo.close_hold(conn, contact.address_hash, state=state, by=by, at=now)
        self._tracer.record(
            conn,
            ctx,
            "opt_outs",
            "contact.reviewed",
            state,
            "the owner read the message",
            contact_id=contact.contact_id,
        )
        if opt_out:
            self.process(conn, ctx, contact, "the owner read it as an opt-out")
        elif self._listener:
            source = TraceContext(ctx.trace_id, hold.session_id, hold.source_event_id)
            self._listener.contact_cleared(conn, source, contact)
        return True

    def _cancel_waiting(self, conn: sqlite3.Connection, contact: Contact, reason: str) -> list[str]:
        waiting = repo.open_outbox_for(conn, contact.address_hash)
        for item in waiting:
            repo.set_outbox_state(
                conn, item.outbox_id, "cancelled", at=iso(self._clock.now()), reason=reason
            )
            self._approvals.cancel_for(conn, "outbox", item.outbox_id)
        return [item.outbox_id for item in waiting]
