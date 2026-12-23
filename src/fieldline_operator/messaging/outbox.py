"""The outbox: the only way anything leaves the operator.

    pending --owner approves--> approved --claim--> executing --> sent
       |                           |                   |-> approved (certainly not sent: retry)
       +--> cancelled <------------+                   |-> failed   (retries used up)
                                                       +-> uncertain (look it up)

A row is claimed in one transaction, sent outside any transaction, and closed in another.
A crash between them leaves `executing`, which recovery resolves by asking the service.
"""

import json
import sqlite3
from dataclasses import dataclass

from fieldline_operator.common import Clock, iso, new_id, sha256_json
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.records import Contact, OutboxItem
from fieldline_operator.policy import content
from fieldline_operator.policy.approvals import Approvals
from fieldline_operator.policy.engine import PolicyEngine
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.policy.model import ActionKind, OutboundRequest, PolicyDecision
from fieldline_operator.ports.mail import MailTransport, NotSentError, OutgoingMessage
from fieldline_operator.registry.service import RegistryService

MAX_ATTEMPTS = 3


class OutboxError(ValueError):
    """The request cannot be recorded at all."""


@dataclass(frozen=True)
class Submission:
    outbox_id: str
    state: str
    duplicate: bool
    decision: PolicyDecision | None
    approval_id: str | None


class Outbox:
    def __init__(
        self,
        db: Database,
        registry: RegistryService,
        policy: PolicyEngine,
        approvals: Approvals,
        kill: KillSwitch,
        mail: MailTransport,
        tracer: Tracer,
        clock: Clock,
    ) -> None:
        self._db = db
        self._registry = registry
        self._policy = policy
        self._approvals = approvals
        self._kill = kill
        self._mail = mail
        self._tracer = tracer
        self._clock = clock

    # ------------------------------------------------------------ submitting

    def submit(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        request: OutboundRequest,
        requested_by: str,
    ) -> Submission:
        """Record a proposed action and what policy says about it. Never sends."""
        contact = repo.get_contact(conn, request.contact_id)
        if contact is None:
            raise OutboxError("unknown contact")
        if not repo.session_exists(conn, ctx.session_id):
            raise OutboxError("unknown session")
        if not request.intent.strip():
            raise OutboxError("an outbound action needs an intent")
        key = sha256_json([ctx.session_id, request.kind, contact.address_hash, request.intent])
        existing = repo.find_outbox(conn, key)
        if existing:
            self._trace(conn, ctx, existing, "action.duplicate", existing.state, "same intent")
            approval = repo.approval_for(conn, "outbox", existing.outbox_id)
            return Submission(
                existing.outbox_id,
                existing.state,
                True,
                None,
                approval.approval_id if approval else None,
            )

        decision = self._policy.decide_outbound(conn, ctx, request)
        state = "approved"
        if decision.denied:
            state = "cancelled"
        elif decision.needs_approval:
            state = "pending"
        item = OutboxItem(
            seq=0,
            outbox_id=new_id("out"),
            idem_key=key,
            session_id=ctx.session_id,
            kind=request.kind,
            contact_id=contact.contact_id,
            recipient_hash=contact.address_hash,
            request_json=json.dumps(request.to_json()),
            content_sha256="" if decision.denied else self._content_hash(conn, contact, request),
            requires_approval=int(decision.needs_approval),
            state=state,
            attempts=0,
            external_ref=None,
            last_reason=decision.reason,
            trace_id=ctx.trace_id,
            event_id=ctx.event_id,
        )
        repo.insert_outbox(conn, item, iso(self._clock.now()))
        approval_id = None
        if decision.denied:
            self._trace(
                conn, ctx, item, "action.blocked", "blocked", decision.reason, decision.rule_id
            )
        else:
            self._trace(conn, ctx, item, "action.queued", state, decision.reason, decision.rule_id)
        if decision.needs_approval:
            approval_id = self._approvals.request(
                conn,
                ctx,
                subject_kind="outbox",
                subject_id=item.outbox_id,
                decision=decision,
                requested_by=requested_by,
                reason=decision.reason,
                content_sha256=item.content_sha256,
            ).approval_id
        return Submission(item.outbox_id, state, False, decision, approval_id)

    def on_approval(self, conn: sqlite3.Connection, outbox_id: str, *, granted: bool) -> None:
        item = repo.get_outbox(conn, outbox_id)
        if item is None or item.state != "pending":
            return
        state, reason = ("approved", "owner approved") if granted else ("cancelled", "owner denied")
        self._set(conn, item, state, reason)

    def preview(self, conn: sqlite3.Connection, outbox_id: str) -> str:
        """The exact text the owner is asked to approve."""
        item = repo.get_outbox(conn, outbox_id)
        if item is None:
            raise OutboxError(f"unknown outbox item {outbox_id}")
        contact = repo.get_contact(conn, item.contact_id)
        request = OutboundRequest.from_json(json.loads(item.request_json))
        if contact is None or item.state == "cancelled":
            return ""
        return self._render(conn, contact, request)

    # ------------------------------------------------------------ sending

    def dispatch_pending(self) -> dict[str, str]:
        """Try every approved row once. Returns the resulting state per outbox id."""
        with self._db.read() as conn:
            waiting = [item.outbox_id for item in repo.outbox_in_state(conn, "approved")]
        return {outbox_id: self.dispatch(outbox_id) for outbox_id in waiting}

    def dispatch(self, outbox_id: str) -> str:
        with self._db.transaction() as conn:
            item = repo.get_outbox(conn, outbox_id)
            if item is None:
                raise OutboxError(f"unknown outbox item {outbox_id}")
            message = self._claim(conn, item) if item.state == "approved" else None
            if message is None:
                current = repo.get_outbox(conn, outbox_id)
                return current.state if current else item.state
        try:
            reference = self._mail.send(message)
        except NotSentError as exc:
            return self._not_sent(outbox_id, type(exc).__name__)
        except Exception as exc:  # any other failure: the message may have left
            return self._close(outbox_id, "uncertain", f"unknown outcome: {type(exc).__name__}")
        return self._close(outbox_id, "sent", "accepted by the mail service", reference)

    def _claim(self, conn: sqlite3.Connection, item: OutboxItem) -> OutgoingMessage | None:
        """Re-check everything at the last moment. None means it must not be sent now."""
        ctx = self._ctx(item)
        request = OutboundRequest.from_json(json.loads(item.request_json))
        if self._kill.is_stopped(conn):
            self._policy.decide_outbound(conn, ctx, request)
            self._trace(conn, ctx, item, "action.blocked", "held", "the operator is stopped")
            return None
        if request.kind is not ActionKind.SEND_MESSAGE:
            self._trace(conn, ctx, item, "action.blocked", "held", "no channel for this action yet")
            return None
        decision = self._policy.decide_outbound(conn, ctx, request)
        contact = repo.get_contact(conn, item.contact_id)
        if decision.denied or contact is None:
            self._block(conn, item, decision.reason, decision.rule_id)
            return None
        if self._content_hash(conn, contact, request) != item.content_sha256:
            self._block(conn, item, "the content changed after it was checked", decision.rule_id)
            return None
        if decision.needs_approval and not item.requires_approval:
            self._block(conn, item, "this now needs an approval", decision.rule_id)
            return None
        repo.claim_outbox(conn, item.outbox_id, iso(self._clock.now()))
        self._trace(
            conn, ctx, item, "action.executing", "executing", decision.reason, decision.rule_id
        )
        return OutgoingMessage(item.idem_key, contact.address, self._render(conn, contact, request))

    def _not_sent(self, outbox_id: str, error: str) -> str:
        with self._db.read() as conn:
            item = repo.get_outbox(conn, outbox_id)
        attempts = item.attempts if item else MAX_ATTEMPTS
        if attempts < MAX_ATTEMPTS:
            return self._close(outbox_id, "approved", f"not sent, will retry: {error}")
        return self._close(outbox_id, "failed", f"not sent after {attempts} attempts: {error}")

    def _close(self, outbox_id: str, state: str, reason: str, reference: str | None = None) -> str:
        with self._db.transaction() as conn:
            item = repo.get_outbox(conn, outbox_id)
            if item is None or item.state not in ("executing", "uncertain"):
                raise OutboxError(f"outbox item {outbox_id} is not in flight")
            self._set(conn, item, state, reason, reference)
        return state

    # ------------------------------------------------------------ recovery

    def recover(self) -> dict[str, str]:
        """Resolve rows whose outcome is unknown by asking the service, never by re-sending.

        Must run only when no other sender is active; the runtime's lock ensures that.
        """
        with self._db.read() as conn:
            unknown = repo.outbox_in_state(conn, "executing") + repo.outbox_in_state(
                conn, "uncertain"
            )
        outcome = {}
        for item in unknown:
            try:
                reference = self._mail.find_sent(item.idem_key)
            except Exception as exc:  # the service cannot tell: keep it for a person
                state, reason = "uncertain", f"lookup failed: {type(exc).__name__}"
                reference = None
            else:
                state, reason = (
                    ("sent", "found at the mail service")
                    if reference
                    else ("approved", "the mail service never got it")
                )
            outcome[item.outbox_id] = self._close(item.outbox_id, state, reason, reference)
            with self._db.transaction() as conn:
                self._trace(conn, self._ctx(item), item, "recovery.outbox", state, reason)
        return outcome

    def resolve(self, conn: sqlite3.Connection, outbox_id: str, *, was_sent: bool, by: str) -> str:
        """A person found out what the service could not tell us."""
        item = repo.get_outbox(conn, outbox_id)
        if item is None or item.state != "uncertain":
            raise OutboxError(f"outbox item {outbox_id} is not uncertain")
        state = "sent" if was_sent else "approved"
        self._set(conn, item, state, f"settled by {by}")
        return state

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _ctx(item: OutboxItem) -> TraceContext:
        return TraceContext(item.trace_id, item.session_id, item.event_id)

    def _render(self, conn: sqlite3.Connection, contact: Contact, request: OutboundRequest) -> str:
        if request.kind is ActionKind.PILOT_ORDER:
            return f"Pilot order for product {request.product_id}"
        return content.render(request.parts, self._registry.catalog(conn), contact.name)

    def _content_hash(
        self, conn: sqlite3.Connection, contact: Contact, request: OutboundRequest
    ) -> str:
        return sha256_json(
            [request.kind, contact.address_hash, self._render(conn, contact, request)]
        )

    def _block(self, conn: sqlite3.Connection, item: OutboxItem, reason: str, rule_id: str) -> None:
        now = iso(self._clock.now())
        repo.set_outbox_state(conn, item.outbox_id, "cancelled", at=now, reason=reason)
        self._trace(conn, self._ctx(item), item, "action.blocked", "blocked", reason, rule_id)
        repo.insert_notification(
            conn, kind="action.blocked", subject_id=item.outbox_id, message=reason, at=now
        )

    def _set(
        self,
        conn: sqlite3.Connection,
        item: OutboxItem,
        state: str,
        reason: str,
        reference: str | None = None,
    ) -> None:
        now = iso(self._clock.now())
        repo.set_outbox_state(
            conn, item.outbox_id, state, at=now, reason=reason, external_ref=reference
        )
        self._trace(conn, self._ctx(item), item, f"action.{state}", state, reason)
        if state in ("sent", "failed", "uncertain"):
            repo.insert_notification(
                conn, kind=f"action.{state}", subject_id=item.outbox_id, message=reason, at=now
            )

    def _trace(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        item: OutboxItem,
        action: str,
        result: str,
        reason: str,
        rule_id: str | None = None,
    ) -> None:
        self._tracer.record(
            conn,
            ctx,
            "outbox",
            action,
            result,
            reason,
            rule_id=rule_id,
            outbox_id=item.outbox_id,
            kind=str(item.kind),
        )
