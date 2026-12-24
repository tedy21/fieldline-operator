"""The owner's approval queue."""

import sqlite3

from fieldline_operator.common import Clock, iso, new_id
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Approval
from fieldline_operator.policy.model import PolicyDecision
from fieldline_operator.registry.service import RegistryService


class ApprovalError(ValueError):
    """The decision cannot be recorded."""


class Approvals:
    def __init__(self, registry: RegistryService, tracer: Tracer, clock: Clock) -> None:
        self._registry = registry
        self._tracer = tracer
        self._clock = clock

    def request(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        *,
        subject_kind: str,
        subject_id: str,
        decision: PolicyDecision,
        requested_by: str,
        reason: str,
        content_sha256: str,
    ) -> Approval:
        approval = Approval(
            approval_id=new_id("apr"),
            subject_kind=subject_kind,
            subject_id=subject_id,
            rule_id=decision.rule_id,
            policy_version=decision.policy_version,
            requested_by=requested_by,
            reason=reason,
            content_sha256=content_sha256,
            state="pending",
            trace_id=ctx.trace_id,
            session_id=ctx.session_id,
            decided_by=None,
        )
        repo.insert_approval(conn, approval, iso(self._clock.now()))
        self._tracer.record(
            conn,
            ctx,
            "approvals",
            "approval.requested",
            "pending",
            reason,
            rule_id=decision.rule_id,
            approval_id=approval.approval_id,
            requested_by=requested_by,
        )
        return approval

    def decide(
        self, conn: sqlite3.Connection, approval_id: str, *, grant: bool, by: str
    ) -> tuple[Approval, bool]:
        """Record the owner's decision. Returns the approval and whether it is new.

        `by` is not proof of identity: the caller must be a channel only the owner can use.
        """
        approval = repo.get_approval(conn, approval_id)
        if approval is None:
            raise ApprovalError(f"unknown approval {approval_id}")
        catalog = self._registry.catalog(conn)
        if by != catalog.owner_id:
            raise ApprovalError("only the owner can decide an approval")
        state = "granted" if grant else "denied"
        if approval.state == state:
            return approval, False
        if approval.state != "pending":
            raise ApprovalError(f"approval {approval_id} is already {approval.state}")
        repo.decide_approval(
            conn,
            approval_id,
            state=state,
            by=by,
            at=iso(self._clock.now()),
            policy_version=catalog.policy_version,
        )
        ctx = TraceContext(approval.trace_id, approval.session_id)
        self._tracer.record(
            conn,
            ctx,
            "approvals",
            f"approval.{state}",
            state,
            approval.reason,
            rule_id=approval.rule_id,
            approval_id=approval_id,
            decided_by=by,
        )
        decided = repo.get_approval(conn, approval_id)
        return decided or approval, True

    def cancel_for(self, conn: sqlite3.Connection, subject_kind: str, subject_id: str) -> None:
        approval = repo.approval_for(conn, subject_kind, subject_id)
        if approval and approval.state == "pending":
            repo.decide_approval(
                conn,
                approval.approval_id,
                state="cancelled",
                by="system",
                at=iso(self._clock.now()),
            )
