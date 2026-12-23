"""Wires the foundation together. Adapters are passed in; this module never imports one."""

import fcntl
import sqlite3
from pathlib import Path
from typing import IO, Any

from fieldline_operator.common import Clock, SystemClock, iso, new_id
from fieldline_operator.config import Settings
from fieldline_operator.context.retrieval import ContextRetriever
from fieldline_operator.gateway.gateway import ModelGateway
from fieldline_operator.memory.service import Memory, Scope, Source
from fieldline_operator.messaging.contacts import Contacts, OptOuts
from fieldline_operator.messaging.handlers import EventHandlers
from fieldline_operator.messaging.inbox import Inbox, IncomingEvent, Receipt
from fieldline_operator.messaging.outbox import Outbox, OutboxError, Submission
from fieldline_operator.observability.tracing import SYSTEM_SESSION, TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.records import Approval
from fieldline_operator.policy.approvals import ApprovalError, Approvals
from fieldline_operator.policy.engine import PolicyEngine
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.policy.model import ActionKind, OutboundRequest
from fieldline_operator.ports.mail import MailTransport
from fieldline_operator.ports.model import ModelProvider
from fieldline_operator.registry.catalog import Entry
from fieldline_operator.registry.service import RegistryService


class AlreadyRunningError(RuntimeError):
    """Another operator process owns this home folder."""


class Operator:
    def __init__(
        self,
        settings: Settings,
        mail: MailTransport,
        provider: ModelProvider | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.clock = clock or SystemClock()
        self.db = Database(settings.home / "operator.db")
        self._lock_path = settings.home / "operator.lock"
        self._lock: IO[str] | None = None
        self.tracer = Tracer(self.clock)
        self.registry = RegistryService(settings.registry_dir, self.clock)
        self.kill = KillSwitch(settings.home, self.clock)
        self.policy = PolicyEngine(self.registry, self.kill, self.tracer, self.clock)
        self.approvals = Approvals(self.registry, self.tracer, self.clock)
        self.contacts = Contacts(self.clock)
        self.opt_outs = OptOuts(self.policy, self.approvals, self.tracer, self.clock)
        self.memory = Memory(self.clock)
        self.context = ContextRetriever(self.registry, self.memory)
        self.outbox = Outbox(
            self.db,
            self.registry,
            self.policy,
            self.approvals,
            self.kill,
            mail,
            self.tracer,
            self.clock,
        )
        handlers = EventHandlers(self.contacts, self.opt_outs, self.memory)
        self.inbox = Inbox(self.db, handlers.table(), self.tracer, self.clock)
        self.gateway = ModelGateway(
            self.db, self.policy, settings.gateway, provider, self.tracer, self.clock
        )

    # ------------------------------------------------------------ lifecycle

    def prepare(self) -> None:
        """Create or upgrade the database. Safe while another process is running."""
        self.db.migrate()
        with self.db.transaction() as conn:
            self.registry.bootstrap(conn)

    def start(self) -> dict[str, dict[str, str]]:
        """Take the lock, prepare, and finish what the last process left open."""
        self._lock = _acquire(self._lock_path)
        try:
            self.prepare()
            self._propose_seed_changes()
            return self._recover()
        except BaseException:
            self.close()
            raise

    def _recover(self) -> dict[str, dict[str, str]]:
        ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
        self._trace(ctx, "recovery.started", "started", "the operator is starting")
        try:
            done = {"events": self.inbox.recover(), "outbox": self.outbox.recover()}
        except Exception as exc:
            self._trace(ctx, "recovery.failed", "failed", type(exc).__name__)
            raise
        counts = f"{len(done['events'])} events and {len(done['outbox'])} actions were open"
        self._trace(ctx, "recovery.completed", "completed", counts)
        return done

    def _trace(self, ctx: TraceContext, action: str, result: str, reason: str) -> None:
        with self.db.transaction() as conn:
            self.tracer.record(conn, ctx, "runtime", action, result, reason)

    def after_restore(self) -> None:
        """Make a restored backup safe to start.

        The backup does not know what was sent, or who opted out, after it was made. So the
        operator stays stopped until the owner resumes. Actions that were ready to go become
        uncertain, so the next start looks them up instead of sending them. Actions that
        waited for an approval are cancelled: they may have been approved and sent since.
        """
        self.stop(by="restore", reason="restored from a backup")
        with self.db.transaction() as conn:
            for item in repo.outbox_in_state(conn, "approved"):
                repo.set_outbox_state(
                    conn, item.outbox_id, "uncertain", at=self._now(), reason="restored"
                )
            for item in repo.outbox_in_state(conn, "pending"):
                repo.set_outbox_state(
                    conn, item.outbox_id, "cancelled", at=self._now(), reason="restored"
                )
                self.approvals.cancel_for(conn, "outbox", item.outbox_id)

    def close(self) -> None:
        if self._lock:
            self._lock.close()
            self._lock = None

    def _propose_seed_changes(self) -> None:
        with self.db.transaction() as conn:
            for kind, entry in self.registry.seed_differences(conn):
                self._propose(conn, kind, entry)

    # ------------------------------------------------------------ sessions and events

    def start_session(self, session_id: str, brief: dict[str, str]) -> bool:
        """Returns False if the session already existed; nothing is then changed."""
        with self.db.transaction() as conn:
            is_new = repo.insert_session(conn, session_id, self._now())
            ctx = TraceContext(new_id("trc"), session_id)
            self.tracer.record(
                conn,
                ctx,
                "runtime",
                "session.started",
                "started" if is_new else "already_started",
                "session requested",
            )
            if is_new:
                for name, text in brief.items():
                    self.memory.write(
                        conn,
                        scope=Scope.SESSION,
                        subject_id=session_id,
                        source=Source.SESSION_BRIEF,
                        source_ref=name,
                        content=text,
                    )
        return is_new

    def deliver(self, event: IncomingEvent) -> Receipt:
        return self.inbox.deliver(event)

    # ------------------------------------------------------------ actions and approvals

    def submit(
        self,
        session_id: str,
        request: OutboundRequest,
        *,
        event_id: str | None = None,
        requested_by: str = "operator",
    ) -> Submission:
        """`event_id` names the event this answers. Both then share one trace id."""
        with self.db.transaction() as conn:
            trace_id = new_id("trc")
            if event_id is not None:
                event = repo.get_event(conn, session_id, event_id)
                if event is None:
                    raise OutboxError(f"unknown event {event_id}")
                trace_id = event.trace_id
            ctx = TraceContext(trace_id, session_id, event_id)
            return self.outbox.submit(conn, ctx, request, requested_by)

    def propose_registry_change(self, kind: str, entry: Entry) -> Approval | None:
        """None means this exact change was already proposed."""
        with self.db.transaction() as conn:
            return self._propose(conn, kind, entry)

    def _propose(self, conn: sqlite3.Connection, kind: str, entry: Entry) -> Approval | None:
        change = self.registry.propose(conn, kind, entry)
        if change is None:
            return None
        ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
        decision = self.policy.decide_internal(conn, ctx, ActionKind.REGISTRY_CHANGE)
        if decision.denied:
            repo.set_change_state(conn, change.change_id, "denied")
            return None
        return self.approvals.request(
            conn,
            ctx,
            subject_kind="registry_change",
            subject_id=change.change_id,
            decision=decision,
            requested_by="registry",
            reason=f"change {kind} {change.entry_id}",
            content_sha256=change.sha256,
        )

    def decide(self, approval_id: str, *, grant: bool, by: str) -> Approval:
        """Record the owner's decision and carry it out, in one transaction."""
        try:
            return self._decide(approval_id, grant=grant, by=by)
        except ApprovalError as exc:
            ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
            self._trace(ctx, "approval.refused", "refused", str(exc))
            raise

    def _decide(self, approval_id: str, *, grant: bool, by: str) -> Approval:
        with self.db.transaction() as conn:
            approval, is_new = self.approvals.decide(conn, approval_id, grant=grant, by=by)
            if is_new and approval.subject_kind == "outbox":
                self.outbox.on_approval(conn, approval.subject_id, granted=grant)
            elif is_new and grant:
                self.registry.apply(conn, approval.subject_id)
            elif is_new:
                repo.set_change_state(conn, approval.subject_id, "denied")
        return approval

    def _require_owner(self, conn: sqlite3.Connection, by: str) -> None:
        if by != self.registry.catalog(conn).owner_id:
            raise ApprovalError("only the owner can do this")

    def review_hold(self, contact_id: str, *, opt_out: bool, by: str) -> bool:
        """The owner read an unclear message. False means there was nothing to review."""
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            contact = repo.get_contact(conn, contact_id)
            ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
            return contact is not None and self.opt_outs.review(
                conn, ctx, contact, opt_out=opt_out, by=by
            )

    def resolve_uncertain(self, outbox_id: str, *, was_sent: bool, by: str) -> str:
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            return self.outbox.resolve(conn, outbox_id, was_sent=was_sent, by=by)

    # ------------------------------------------------------------ stop and status

    def stop(self, *, by: str, reason: str) -> None:
        """Stop everything that reaches outside. The file goes first: it needs no database."""
        self.kill.write_file()
        with self.db.transaction() as conn:
            self.kill.stop(conn, by=by, reason=reason)
            self.tracer.record(
                conn,
                TraceContext(new_id("trc"), SYSTEM_SESSION),
                "runtime",
                "operator.stopped",
                "stopped",
                reason,
                by=by,
            )

    def resume(self, *, by: str, reason: str) -> None:
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            self.kill.resume(conn, by=by, reason=reason)
            self.tracer.record(
                conn,
                TraceContext(new_id("trc"), SYSTEM_SESSION),
                "runtime",
                "operator.resumed",
                "running",
                reason,
                by=by,
            )

    def status(self) -> dict[str, Any]:
        """Counts and flags only: no names, addresses, message text or configuration."""
        with self.db.read() as conn:
            stopped = self.kill.is_stopped(conn)
            counts = repo.count_by_state(conn)
        return {
            "state": "stopped" if stopped else "running",
            "models_enabled": self.gateway.enabled,
            "budget": self.gateway.usage(),
            **counts,
        }

    def _now(self) -> str:
        return iso(self.clock.now())


def _acquire(path: Path) -> IO[str]:
    """One operator per home folder. The system frees the lock when the process dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise AlreadyRunningError(f"another operator is using {path.parent}") from exc
    return handle
