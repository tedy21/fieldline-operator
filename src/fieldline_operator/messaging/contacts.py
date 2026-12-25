"""Contacts, and the permanent opt-out list."""

import re
import sqlite3

from fieldline_operator.common import Clock, iso, new_id, sha256_json, sha256_text
from fieldline_operator.messaging.listener import WorkflowListener
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Contact
from fieldline_operator.persistence.restrictions import HOLD, OPT_OUT, RELEASE, RestrictionLog
from fieldline_operator.policy import content, screening
from fieldline_operator.policy.approvals import ApprovalError, Approvals
from fieldline_operator.policy.engine import PolicyEngine
from fieldline_operator.policy.model import ActionKind

_ADDRESS = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+")
_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ .'\u2019-]){0,59}")


def _ref(ctx: TraceContext) -> str:
    return f"{ctx.session_id}/{ctx.event_id or ''}"


class AddressError(ValueError):
    """Not a plain mail address."""


def normalize_address(address: str) -> str:
    cleaned = address.strip().lower().rstrip(".")  # a dot at the end names the same domain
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
        or screening.screen_name(cleaned)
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


def messages_code(conn: sqlite3.Connection, digest: str) -> str:
    """Names exactly the messages and blocks that exist now. Another message gives another code."""
    messages = [[m.seq, m.sha256] for m in repo.contact_messages(conn, digest)]
    return sha256_json([digest, messages, [b.ref for b in repo.open_blocks(conn, digest)]])[:12]


class OptOuts:
    def __init__(
        self,
        policy: PolicyEngine,
        approvals: Approvals,
        tracer: Tracer,
        clock: Clock,
        restrictions: RestrictionLog,
        listener: WorkflowListener | None = None,
    ) -> None:
        self._restrictions = restrictions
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
        if is_new:
            self._restrictions.record(conn, OPT_OUT, contact.address_hash, _ref(ctx))
        cancelled = self._cancel_waiting(conn, contact, "opted out")
        for outbox_id in repo.leaving_now(conn, contact.address_hash) if is_new else ():
            repo.insert_notification(
                conn, kind="opt_out.too_late", subject_id=outbox_id, at=now,
                message="this was already being handed over when they opted out",
            )  # fmt: skip
        # After a crash the log brings the opt-out back before this event is processed again.
        source = repo.opt_out_event(conn, contact.address_hash)
        first = is_new or (source is not None and source == ctx.event_id)
        self._tracer.record(
            conn,
            ctx,
            "opt_outs",
            "opt_out.recorded",
            "recorded" if first else "already_recorded",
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
        if is_new:
            self._restrictions.record(conn, HOLD, contact.address_hash, _ref(ctx))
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

    def block(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact, reason: str
    ) -> None:
        """The same where there is no session that a hold could belong to."""
        if repo.is_opted_out(conn, contact.address_hash):
            return
        now = iso(self._clock.now())
        repo.insert_block(conn, contact.address_hash, f"{HOLD}:{_ref(ctx)}", reason, now)
        self._restrictions.record(conn, HOLD, contact.address_hash, _ref(ctx))
        self._cancel_waiting(conn, contact, "contact on hold")
        repo.insert_notification(
            conn, kind="contact.held", subject_id=contact.contact_id, message=reason, at=now
        )

    def review(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        contact: Contact,
        *,
        opt_out: bool,
        by: str,
        seen: str | None,
    ) -> bool:
        """The owner's answer to a hold. Returns False if there was no open hold.

        To allow contact, `seen` has to be the code that was shown with the messages. It is another
        one as soon as they write again. Allowing contact sends nothing: the next mail is written
        after this, and needs its own approval.
        """
        hold = repo.open_hold(conn, contact.address_hash)
        blocked = repo.open_blocks(conn, contact.address_hash)
        if hold is None and not blocked:
            return False
        if not opt_out and seen != messages_code(conn, contact.address_hash):
            raise ApprovalError("this is not the code of the messages as they are now: read them")
        now = iso(self._clock.now())
        state = "opted_out" if opt_out else "cleared"
        repo.lift_blocks(conn, contact.address_hash, by=by)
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
            return True
        self._restrictions.record(conn, RELEASE, contact.address_hash, _ref(ctx))
        if self._listener and hold:
            source = TraceContext(ctx.trace_id, hold.session_id, hold.source_event_id)
            self._listener.contact_cleared(conn, source, contact)
        return True

    def review_address(
        self, conn: sqlite3.Connection, digest: str, *, opt_out: bool, by: str, seen: str | None
    ) -> bool:
        """The same for somebody whom only the restriction log knows."""
        if not repo.open_blocks(conn, digest):
            return False
        if not opt_out and seen != messages_code(conn, digest):
            raise ApprovalError("this is not the code that was shown: look again")
        repo.lift_blocks(conn, digest, by=by)
        if opt_out:
            now = iso(self._clock.now())
            repo.insert_opt_out(
                conn, address_hash=digest, event_id=None, reason="the owner said so", at=now
            )
        self._restrictions.record(conn, OPT_OUT if opt_out else RELEASE, digest, "owner")
        return True

    def _cancel_waiting(self, conn: sqlite3.Connection, contact: Contact, reason: str) -> list[str]:
        waiting = repo.open_outbox_for(conn, contact.address_hash)
        for item in waiting:
            repo.set_outbox_state(
                conn, item.outbox_id, "cancelled", at=iso(self._clock.now()), reason=reason
            )
            self._approvals.cancel_for(conn, "outbox", item.outbox_id)
        return [item.outbox_id for item in waiting]
