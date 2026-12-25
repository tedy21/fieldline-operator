"""The outbox: the only way anything leaves the operator.

    pending --owner approves--> approved --claim--> executing --> sent
       |                           |                   |-> approved (certainly not sent: retry)
       +--> cancelled <------------+                   |-> failed   (retries used up)
                                                       +-> uncertain (look it up)

A row is claimed in one transaction, sent outside any transaction, and closed in another.
A crash between them leaves `executing`, which recovery resolves by asking the service.

An approval belongs to one row, one content and one set of rules. If any of them is different at
the moment of the claim, the row is cancelled and the owner is told.
"""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from fieldline_operator.common import Clock, iso, new_id, sha256_json
from fieldline_operator.observability.security import Level, SecurityLog, Told
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import operations, runs
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.records import Contact, OutboxItem
from fieldline_operator.persistence.restrictions import RestrictionLog
from fieldline_operator.policy import content, screening
from fieldline_operator.policy.approvals import Approvals
from fieldline_operator.policy.engine import PolicyEngine
from fieldline_operator.policy.kill_switch import KillSwitch, WriteGate
from fieldline_operator.policy.model import (
    EVERY_REPLY,
    ActionKind,
    OutboundRequest,
    PartType,
    PolicyDecision,
)
from fieldline_operator.ports.mail import MailTransport, NotSentError, OutgoingMessage
from fieldline_operator.ports.orders import OrderChannel, OrderRefusedError, PilotOrder
from fieldline_operator.registry.service import RegistryService

MAX_ATTEMPTS = 3
DENIED = "owner denied"
CORRECTED = "owner asked for a correction"
RUN_OVER = "the run is over"
OVERTAKEN = "they wrote again after this was written"
# The database's words for refusals that pass by themselves: the row waits, and is not cancelled.
_WAITS = {
    "the restriction log cannot be trusted",
    "all automated mail is paused",
    "a message of theirs was not processed yet",
}
# What they wrote since is read next, and then the mail is written anew.
_OVERTAKEN = {
    "a newer message is not covered by the approval",
    "the owner has not read what they wrote",
}


class OutboxError(ValueError):
    """The request cannot be recorded at all."""


@dataclass(frozen=True)
class Submission:
    outbox_id: str
    state: str
    duplicate: bool
    decision: PolicyDecision | None
    approval_id: str | None
    other_content: bool = False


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
        restrictions: RestrictionLog,
        orders: OrderChannel | None = None,
    ) -> None:
        self._restrictions = restrictions
        self._db = db
        self._registry = registry
        self._policy = policy
        self._approvals = approvals
        self._kill = kill
        self._mail = mail
        self._orders = orders
        self._tracer = tracer
        self._clock = clock
        self._gate = WriteGate(db.path.parent)
        self._security = SecurityLog(clock)

    # ------------------------------------------------------------ submitting

    def submit(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        request: OutboundRequest,
        requested_by: str,
    ) -> Submission:
        """Record a proposed action and what policy says about it. Never sends.

        The same intent again returns the first action, unchanged. `other_content` says that the
        second request was not the same, so that nobody takes the first one for it.
        """
        contact = repo.get_contact(conn, request.contact_id)
        if contact is None:
            raise OutboxError("unknown contact")
        if not repo.session_exists(conn, ctx.session_id):
            raise OutboxError("unknown session")
        if runs.is_closed(conn, ctx.session_id):
            raise OutboxError(RUN_OVER)
        if not request.intent.strip():
            raise OutboxError("an outbound action needs an intent")
        key = sha256_json([ctx.session_id, request.kind, contact.address_hash, request.intent])
        existing = repo.find_outbox(conn, key)
        if existing:
            other = existing.request_json != json.dumps(request.to_json())
            reason = "same intent, other content: the first one counts" if other else "same intent"
            self._trace(conn, ctx, existing, "action.duplicate", existing.state, reason)
            approval = repo.approval_for(conn, "outbox", existing.outbox_id)
            return Submission(
                existing.outbox_id,
                existing.state,
                True,
                None,
                approval.approval_id if approval else None,
                other_content=other,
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
            self._refused(conn, item, requested_by, decision.rule_id)
            self._trace(
                conn, ctx, item, "action.blocked", "blocked", decision.reason, decision.rule_id
            )
        else:
            self._trace(conn, ctx, item, "action.queued", state, decision.reason, decision.rule_id)
        if decision.needs_approval and any(p.type is PartType.TEXT for p in request.parts):
            self._security.record(
                conn, ctx, Level.ESCALATED, source="model", category="free_text",
                enforcement="waits for the owner", specialist=requested_by,
                subject=contact.contact_id, told=Told.OTHERWISE,
            )  # fmt: skip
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
                through_seq=repo.last_message_seq(conn, item.recipient_hash),
            ).approval_id
        return Submission(item.outbox_id, state, False, decision, approval_id)

    def on_approval(
        self, conn: sqlite3.Connection, outbox_id: str, *, granted: bool, corrected: bool = False
    ) -> None:
        item = repo.get_outbox(conn, outbox_id)
        if item is None or item.state != "pending":
            return
        state, reason = "approved", "owner approved"
        if not granted:
            state, reason = "cancelled", CORRECTED if corrected else DENIED
        self._set(conn, item, state, reason)

    def withdraw(self, conn: sqlite3.Connection, outbox_id: str, reason: str) -> bool:
        """Cancel an action that has not started. Nothing else can be taken back."""
        item = repo.get_outbox(conn, outbox_id)
        if item is None or item.state not in ("pending", "approved"):
            return False
        self._set(conn, item, "cancelled", reason)
        self._approvals.cancel_for(conn, "outbox", outbox_id)
        return True

    def is_unchanged(self, conn: sqlite3.Connection, item: OutboxItem) -> bool:
        """Would the outbox still send what was asked for?"""
        contact = repo.get_contact(conn, item.contact_id)
        request = OutboundRequest.from_json(json.loads(item.request_json))
        try:
            return (
                contact is not None
                and self._content_hash(conn, contact, request) == item.content_sha256
            )
        except ValueError:  # it names an entry that is gone
            return False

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

    def last_held_back(self, conn: sqlite3.Connection, digest: str) -> str:
        """The text of the last mail that a hold took back, for the owner to read."""
        item = repo.last_cancelled(conn, digest, "contact on hold")
        contact = repo.get_contact(conn, item.contact_id) if item else None
        if item is None or contact is None:
            return ""
        try:
            return self._render(
                conn, contact, OutboundRequest.from_json(json.loads(item.request_json))
            )
        except ValueError:  # it names an entry that is gone
            return ""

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
            session_id = item.session_id
            message = self._claim(conn, item) if item.state == "approved" else None
            if message is None:
                current = repo.get_outbox(conn, outbox_id)
                return current.state if current else item.state
        # The result is recorded before the gate opens, so a stop that waited can report it.
        with self._gate.hold():
            with self._db.transaction() as conn:
                stopped = self._kill.is_stopped(conn) or runs.is_closed(conn, session_id)
                refused = None if stopped else self._leave(conn, outbox_id)
            if stopped:  # since the claim, and perhaps resumed
                return self._give_back(outbox_id)
            if refused:
                return refused
            try:
                reference = self._hand_over(message)
            except OrderRefusedError as exc:
                return self._close(outbox_id, "failed", f"the delivery channel refused it: {exc}")
            except NotSentError as exc:
                return self._not_sent(outbox_id, type(exc).__name__)
            except Exception as exc:  # any other failure: the message may have left
                reason = f"unknown outcome: {type(exc).__name__}"
                return self._close(outbox_id, "uncertain", reason)
            return self._close(outbox_id, "sent", "accepted by the service", reference)

    def _refusal(self, conn: sqlite3.Connection, outbox_id: str) -> str | None:
        """The one check of who may be written to. The claim and the last step both use it, and so
        does every retry, because a retry is a new claim."""
        self._restrictions.check(conn)  # first: it may add an opt-out the database had lost
        found = repo.send_refusals(conn, outbox_id)
        # What waits must not hide what is final.
        final = [reason for reason in found if reason not in _WAITS]
        return next(iter(final or found), None)

    def _leave(self, conn: sqlite3.Connection, outbox_id: str) -> str | None:
        """The last check, and the mark that the action leaves, in one transaction. An opt-out, a
        message or a hold is stored before it, and then nothing leaves, or after it. Returns the
        new state if the action may not leave."""
        item = repo.get_outbox(conn, outbox_id)
        if item is None or item.state != "executing":
            raise OutboxError(f"outbox item {outbox_id} is not in flight")
        reason = self._refusal(conn, outbox_id)
        if reason is None:
            repo.mark_handover(conn, outbox_id, iso(self._clock.now()))
            return None
        if reason in _WAITS:
            repo.release_outbox(conn, outbox_id, at=iso(self._clock.now()), reason=reason)
            self._trace(conn, self._ctx(item), item, "action.blocked", "held", reason)
            return "approved"
        self._refuse(conn, item, reason)
        return "cancelled"

    def _refuse(self, conn: sqlite3.Connection, item: OutboxItem, reason: str) -> None:
        """Take it back for good."""
        if reason in _OVERTAKEN:
            self._set(conn, item, "cancelled", OVERTAKEN)
            self._approvals.cancel_for(conn, "outbox", item.outbox_id)
        else:
            self._block(conn, item, reason, "the last check")

    def withdraw_overtaken(self, conn: sqlite3.Connection, contact_id: str) -> None:
        """They wrote. No approval from before covers that, so what waits on one is taken back."""
        contact = repo.get_contact(conn, contact_id)
        if contact is None:
            return
        newest = repo.last_message_seq(conn, contact.address_hash)
        every_reply = repo.get_system_state(conn).reply_review == EVERY_REPLY
        for item in repo.open_outbox_for(conn, contact.address_hash):
            approval = repo.approval_for(conn, "outbox", item.outbox_id)
            unread = every_reply if approval is None else approval.through_seq < newest
            if unread:
                self.withdraw(conn, item.outbox_id, OVERTAKEN)

    def quiesce(self, timeout_s: float) -> bool:
        """Wait until nothing is being handed over. False if something still is.

        After a stop and this, no write can begin: each one looks at the stop inside the gate.
        """
        return self._gate.wait(timeout_s)

    def _give_back(self, outbox_id: str) -> str:
        """Claimed, but the stop came before anything left."""
        with self._db.transaction() as conn:
            item = repo.get_outbox(conn, outbox_id)
            if item is None or item.state != "executing":
                raise OutboxError(f"outbox item {outbox_id} is not in flight")
            if runs.is_closed(conn, item.session_id):
                return self._set(conn, item, "cancelled", RUN_OVER)
            reason = "stopped before it left"
            repo.release_outbox(conn, outbox_id, at=iso(self._clock.now()), reason=reason)
            self._trace(conn, self._ctx(item), item, "action.blocked", "held", reason)
        return "approved"

    def _approval_problem(
        self, conn: sqlite3.Connection, item: OutboxItem, decision: PolicyDecision
    ) -> str | None:
        """Does the owner's decision cover exactly this action, under the rules of now?"""
        if not item.requires_approval:
            return "this now needs an approval" if decision.needs_approval else None
        approval = repo.approval_for(conn, "outbox", item.outbox_id)
        if approval is None or approval.state != "granted":
            return "the owner has not approved this"
        if approval.content_sha256 != item.content_sha256:
            return "the owner approved another content"
        if approval.decided_policy_version != decision.policy_version:
            return "the rules changed after the owner approved it"
        return None

    def _claim(
        self, conn: sqlite3.Connection, item: OutboxItem
    ) -> OutgoingMessage | PilotOrder | None:
        """Re-check everything at the last moment. None means it must not be sent now."""
        ctx = self._ctx(item)
        request = OutboundRequest.from_json(json.loads(item.request_json))
        if self._kill.is_stopped(conn):
            self._policy.decide_outbound(conn, ctx, request)
            self._trace(conn, ctx, item, "action.blocked", "held", "the operator is stopped")
            self._refused(conn, item, "none", "the stop")
            return None
        if runs.is_closed(conn, item.session_id):
            self._set(conn, item, "cancelled", RUN_OVER)
            return None
        self._restrictions.check(conn)  # first: it may add an opt-out this database had lost
        is_order = request.kind is ActionKind.PILOT_ORDER and self._orders is not None
        if request.kind is not ActionKind.SEND_MESSAGE and not is_order:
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
        if reason := self._refusal(conn, item.outbox_id):
            if reason in _OVERTAKEN:
                self._refuse(conn, item, reason)
                return None
            if reason in _WAITS:
                self._trace(conn, ctx, item, "action.blocked", "held", reason)
                return None
        if problem := self._approval_problem(conn, item, decision):
            self._block(conn, item, problem, decision.rule_id)
            return None
        repo.claim_outbox(conn, item.outbox_id, iso(self._clock.now()))
        self._trace(
            conn, ctx, item, "action.executing", "executing", decision.reason, decision.rule_id
        )
        if is_order:
            product = self._registry.catalog(conn).get("product", request.product_id) or {}
            return PilotOrder(
                item.idem_key,
                contact.contact_id,
                request.product_id,
                channel=product.get("channel", ""),
                client_name=contact.name or "unnamed client",
                request_text=self._render(conn, contact, request),
                run_id=item.session_id,
                placed_at=iso(self._clock.now()),
            )
        return OutgoingMessage(item.idem_key, contact.address, self._render(conn, contact, request))

    def _hand_over(self, action: OutgoingMessage | PilotOrder) -> str:
        if isinstance(action, OutgoingMessage):
            return self._mail.send(action)
        if self._orders is None:
            raise NotSentError("no channel for orders")
        return self._orders.place(action)

    def _find(self, item: OutboxItem) -> str | None:
        if item.kind == ActionKind.PILOT_ORDER and self._orders is not None:
            return self._orders.find_placed(item.idem_key)
        return self._mail.find_sent(item.idem_key)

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
            if reference and (attack := screening.screen(reference)):
                self._security.record(
                    conn, self._ctx(item), Level.SUSPICIOUS, source="tool.answer", category=attack,
                    enforcement="kept as data", subject=item.contact_id,
                    alert=f"the answer of a service tried to instruct the operator ({attack})",
                )  # fmt: skip
            return self._set(conn, item, state, reason, reference)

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
                reference = self._find(item)
            except Exception as exc:  # the service cannot tell: keep it for a person
                state, reason = "uncertain", f"lookup failed: {type(exc).__name__}"
                reference = None
                if item.state == state and item.last_reason == reason:
                    outcome[item.outbox_id] = state  # nothing new to record or to tell
                    continue
            else:
                if reference:
                    state, reason = "sent", "found at the service"
                elif item.attempts < MAX_ATTEMPTS:
                    state, reason = "approved", "the service never got it"
                else:
                    state, reason = "failed", f"never arrived in {item.attempts} attempts"
            state = self._close(item.outbox_id, state, reason, reference)
            outcome[item.outbox_id] = state
            with self._db.transaction() as conn:
                self._trace(conn, self._ctx(item), item, "recovery.outbox", state, reason)
        return outcome

    def resolve(self, conn: sqlite3.Connection, outbox_id: str, *, was_sent: bool, by: str) -> str:
        """A person found out what the service could not tell us."""
        item = repo.get_outbox(conn, outbox_id)
        if item is None or item.state != "uncertain":
            raise OutboxError(f"outbox item {outbox_id} is not uncertain")
        state = "sent" if was_sent else "approved"
        return self._set(conn, item, state, f"settled by {by}")

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _ctx(item: OutboxItem) -> TraceContext:
        return TraceContext(item.trace_id, item.session_id, item.event_id)

    def _render(self, conn: sqlite3.Connection, contact: Contact, request: OutboundRequest) -> str:
        if request.kind is ActionKind.PILOT_ORDER:
            terms = content.render(request.parts, self._registry.catalog(conn), contact.name)
            return f"Pilot order for product {request.product_id}\n\n{terms}".strip()
        return content.render(request.parts, self._registry.catalog(conn), contact.name)

    def _content_hash(
        self, conn: sqlite3.Connection, contact: Contact, request: OutboundRequest
    ) -> str:
        """What the owner's approval is bound to: who gets it, and all that decides what they
        get. An order shows only its price, but also promises the product and names a channel."""
        bound: list[Any] = [
            request.kind,
            contact.address_hash,
            contact.address,
            self._render(conn, contact, request),
        ]
        if request.kind is ActionKind.PILOT_ORDER:
            bound += [contact.name, self._registry.catalog(conn).get("product", request.product_id)]
        return sha256_json(bound)

    def _refused(
        self, conn: sqlite3.Connection, item: OutboxItem, specialist: str, by: str
    ) -> None:
        self._security.record(
            conn, self._ctx(item), Level.BLOCKED, source="action", category=str(item.kind),
            enforcement=f"refused by {by}", specialist=specialist, subject=item.contact_id,
            told=Told.OTHERWISE,
        )  # fmt: skip

    def _block(self, conn: sqlite3.Connection, item: OutboxItem, reason: str, rule_id: str) -> None:
        now = iso(self._clock.now())
        repo.set_outbox_state(conn, item.outbox_id, "cancelled", at=now, reason=reason)
        self._approvals.cancel_for(conn, "outbox", item.outbox_id)
        self._trace(conn, self._ctx(item), item, "action.blocked", "blocked", reason, rule_id)
        self._refused(conn, item, "none", rule_id)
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
    ) -> str:
        """Returns the state it really got: nothing of a closed run becomes ready again."""
        if state == "approved" and runs.is_closed(conn, item.session_id):
            state, reason = "cancelled", f"{RUN_OVER}; {reason}"
        now = iso(self._clock.now())
        repo.set_outbox_state(
            conn, item.outbox_id, state, at=now, reason=reason, external_ref=reference
        )
        self._trace(conn, self._ctx(item), item, f"action.{state}", state, reason)
        if state == "sent" and item.kind == ActionKind.PILOT_ORDER:
            product_id = str(json.loads(item.request_json)["product_id"])
            operations.insert_pilot(conn, item.outbox_id, reference or "", product_id, now)
        if state in ("sent", "failed", "uncertain"):
            repo.insert_notification(
                conn, kind=f"action.{state}", subject_id=item.outbox_id, message=reason, at=now
            )
        return state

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
