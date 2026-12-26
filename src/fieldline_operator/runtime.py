"""Wires the foundation together. Adapters are passed in; this module never imports one."""

import fcntl
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Any, cast

from fieldline_operator.agents.brain import FallbackBrain, GatewayBrain, wire_text
from fieldline_operator.agents.checks import check, check_quoted
from fieldline_operator.agents.model import Brain
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.common import (
    Clock,
    RunClock,
    SystemClock,
    canonical_json,
    iso,
    new_id,
)
from fieldline_operator.config import QUOTED, Settings
from fieldline_operator.context.assembler import ContextAssembler
from fieldline_operator.context.retrieval import ContextRetriever
from fieldline_operator.delivery.pilots import PilotTracker
from fieldline_operator.executor.flow import WorkReport
from fieldline_operator.executor.heartbeat import Beat, Heartbeat
from fieldline_operator.executor.orchestrator import (
    MAX_STEPS,
    Checker,
    Orchestrator,
)
from fieldline_operator.executor.runs import RunOrder, Runs
from fieldline_operator.executor.sales import SalesWorkflow
from fieldline_operator.executor.tasks import TaskBoard
from fieldline_operator.gateway.gateway import ModelGateway
from fieldline_operator.market.desk import Desk
from fieldline_operator.market.intake import MarketIntake
from fieldline_operator.memory import lessons
from fieldline_operator.memory.service import Memory, Scope, Source
from fieldline_operator.messaging.contacts import Contacts, OptOuts, messages_code
from fieldline_operator.messaging.fields import DEFAULT_FIELDS, FieldPaths
from fieldline_operator.messaging.handlers import OWNER_CHANGED, EventHandlers
from fieldline_operator.messaging.inbox import (
    EventUnreadableError,
    Inbox,
    IncomingEvent,
    Receipt,
    Watcher,
)
from fieldline_operator.messaging.intake import Intake
from fieldline_operator.messaging.outbox import RUN_OVER, Outbox, OutboxError, Submission
from fieldline_operator.messaging.scheduler import Scheduler
from fieldline_operator.observability.security import (
    Level,
    SecurityLog,
    screen_brief,
    screen_entry,
)
from fieldline_operator.observability.tracing import SYSTEM_SESSION, TraceContext, Tracer
from fieldline_operator.persistence import market as market_store
from fieldline_operator.persistence import operations, workflow
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import runs as run_store
from fieldline_operator.persistence.checkpoints import Checkpoints
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.records import Approval
from fieldline_operator.persistence.restrictions import FILE as RESTRICTIONS
from fieldline_operator.persistence.restrictions import RestrictionLog
from fieldline_operator.policy import screening
from fieldline_operator.policy.approvals import ApprovalError, Approvals
from fieldline_operator.policy.engine import PolicyEngine
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.policy.model import ActionKind, OutboundRequest
from fieldline_operator.ports.mail import MailTransport
from fieldline_operator.ports.model import ModelProvider
from fieldline_operator.ports.orders import OrderChannel
from fieldline_operator.ports.world import WorldTools
from fieldline_operator.registry.catalog import Entry, entry_hash
from fieldline_operator.registry.service import RegistryService

# Where each number of the goal comes from.
EVIDENCE = {
    "pilots_ordered": "orders that a delivery channel accepted (table pilots)",
    "qualified_calls_requested": "qualified prospects who asked for a call (owner notifications)",
}
UNFINISHED_BY = "recovery"  # who recorded a stop that its caller did not finish
STOP_WAIT_S = 12.0  # for a request under way; the world client gives up after 11.5
_IN_FLIGHT = (
    "pending_events",
    "running_tasks",
    "open_tasks",
    "ready_actions",
    "uncertain_actions",
    "due_follow_ups",
)


class NoRunError(LookupError):
    """An event came, but no run was ever opened."""


@dataclass(frozen=True)
class StopReport:
    """What the owner's stop found. The stop itself holds in every case."""

    run_id: str | None  # the run that it closed
    open_actions: int
    unresolved: int  # nobody knows yet if these left
    write_under_way: bool  # one of them is being handed over at this moment


class AlreadyRunningError(RuntimeError):
    """Another operator process owns this home folder."""


class Operator:
    def __init__(
        self,
        settings: Settings,
        mail: MailTransport,
        provider: ModelProvider | None = None,
        clock: Clock | None = None,
        *,
        orders: OrderChannel | None = None,
        brain: Brain | None = None,
        checker: Checker | None = None,
        event_fields: FieldPaths = DEFAULT_FIELDS,
        market: WorldTools | None = None,
    ) -> None:
        """With `market`, events are worked on with the tools of that market, by `market.Desk`, and
        the sales workflow over our own mail and orders gets none of them."""
        self.clock = RunClock(clock or SystemClock())
        self.db = Database(settings.home / "operator.db")
        self._lock_path = settings.home / "operator.lock"
        self._lock: IO[str] | None = None
        self.tracer = Tracer(self.clock)
        self.security = SecurityLog(self.clock)
        self.settings = settings
        self.restrictions = RestrictionLog(
            settings.home / RESTRICTIONS, settings.restrictions_copy, self.clock
        )
        self.registry = RegistryService(settings.registry_dir, self.clock)
        self.kill = KillSwitch(settings.home, self.clock)
        self.policy = PolicyEngine(self.registry, self.kill, self.tracer, self.clock)
        self.approvals = Approvals(self.registry, self.tracer, self.clock)
        self.contacts = Contacts(self.clock)
        self.memory = Memory(self.clock)
        self.context = ContextRetriever(self.registry, self.memory, self.clock)
        self.gateway = ModelGateway(
            self.db, self.policy, settings.gateway, provider, self.tracer, self.clock
        )
        self.assembler = ContextAssembler(
            self.context, self.clock, self.gateway.limits_for, wire_text
        )
        self.outbox = Outbox(
            self.db,
            self.registry,
            self.policy,
            self.approvals,
            self.kill,
            mail,
            self.tracer,
            self.clock,
            self.restrictions,
            orders,
        )
        self.scheduler = Scheduler(self.tracer, self.clock)
        board = TaskBoard(self.tracer, self.clock)
        self.sales = SalesWorkflow(
            self.registry,
            self.outbox,
            board,
            self.scheduler,
            self.memory,
            self.tracer,
            self.clock,
        )
        self.opt_outs = OptOuts(
            self.policy,
            self.approvals,
            self.tracer,
            self.clock,
            self.restrictions,
            listener=self.sales,
        )
        handlers = EventHandlers(
            self.contacts,
            self.opt_outs,
            self.memory,
            self.sales,
            self._decide_by_event,
            self.clock,
            self.security,
            event_fields,
        )
        self.intake = Intake(
            self.contacts,
            self.opt_outs,
            self.restrictions,
            self._withdraw_decided,
            self.tracer,
            self.clock,
            event_fields,
        )
        self.desk: Desk | None = None
        table, watcher = handlers.table(), cast(Watcher, self.intake)
        if market is not None:
            theirs = MarketIntake(
                self.contacts, self.opt_outs, self.memory, self.security, self.clock
            )
            self.desk = Desk(
                self.db, market, theirs, self.tracer, self.clock, self.is_stopped,
                posts=settings.public_posts,
            )  # fmt: skip
            table, watcher = theirs.table(), theirs
        self.inbox = Inbox(self.db, table, self.tracer, self.clock, watcher)
        self.runs = Runs(
            self.outbox, self.scheduler, self.memory, self.kill, self.tracer, self.clock
        )
        self._checkpoints = Checkpoints(settings.home / "graph.db")
        self.orchestrator = Orchestrator(
            self.db,
            self.registry,
            self.outbox,
            self.kill,
            board,
            self.scheduler,
            self.sales,
            self.assembler,
            brain or FallbackBrain(GatewayBrain(self.gateway, settings.model_tasks), RuleBrain()),
            self.tracer,
            self.clock,
            checker or (check_quoted if settings.model_verdicts == QUOTED else check),
            checkpoints=self._checkpoints,
        )
        self.heartbeat = Heartbeat(
            self.db,
            self.inbox,
            self.orchestrator,
            PilotTracker(self.db, orders, self.tracer, self.clock),
            self.kill,
            self.tracer,
            self.clock,
        )

    # ------------------------------------------------------------ lifecycle

    def prepare(self) -> None:
        """Create or upgrade the database. Safe while another process is running."""
        self.db.migrate()
        self.sync_clock()
        with self.db.transaction() as conn:
            self.registry.bootstrap(conn)
            self.restrictions.open(conn)
        self.finish_stop()

    def sync_clock(self) -> None:
        """Take over the simulated time of the latest run. Another process may have moved it."""
        with self.db.read() as conn:
            run = run_store.latest_run(conn)
        self.clock.set(datetime.fromisoformat(run.virtual_now) if run else None)

    def start(self) -> dict[str, dict[str, str]]:
        """Take the lock, prepare, and finish what the last process left open."""
        self._lock = _acquire(self._lock_path)
        try:
            self.prepare()
            with self.db.transaction() as conn:  # only the process that sends decides this
                repo.set_reply_review(conn, self.settings.reply_review)
            self._propose_seed_changes()
            self._screen_registry()
            return self._recover()
        except BaseException:
            self.close()
            raise

    def _recover(self) -> dict[str, dict[str, str]]:
        ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
        self._trace(ctx, "recovery.started", "started", "the operator is starting")
        try:
            done = {"events": self.inbox.recover(), "outbox": self.outbox.recover()}
            tasks = self.orchestrator.recover()
        except Exception as exc:
            self._trace(ctx, "recovery.failed", "failed", type(exc).__name__)
            raise
        counts = f"{len(done['events'])} events and {len(done['outbox'])} actions were open"
        counts += f"; {tasks} tasks were interrupted"
        self._trace(ctx, "recovery.completed", "completed", counts)
        self._remember("last-start", counts)
        return done

    def _remember(self, subject: str, content: str) -> None:
        with self.db.transaction() as conn:
            self.memory.replace(
                conn,
                scope=Scope.WORK,
                subject_id=subject,
                source=Source.SYSTEM,
                source_ref="runtime",
                content=content,
            )

    def _trace(self, ctx: TraceContext, action: str, result: str, reason: str) -> None:
        with self.db.transaction() as conn:
            self.tracer.record(conn, ctx, "runtime", action, result, reason)

    def after_restore(self) -> None:
        """Make a restored backup safe to start.

        The backup does not know what was sent, or who opted out, after it was made. So the
        operator stays stopped until the owner resumes. Actions that were ready to go become
        uncertain, so the next start looks them up instead of sending them. Actions that
        waited for an approval are cancelled: they may have been approved and sent since.
        This comes before the stop, which would call the ready ones cancelled too.
        """
        self.kill.write_file()
        self.db.migrate()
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
        self.stop(by="restore", reason="restored from a backup")

    def prune_graph(self, keep: timedelta, *, dry_run: bool = False) -> tuple[int, int]:
        """Delete the checkpoints of finished work that last moved more than `keep` ago, in machine
        time. Returns how many threads and how many bytes. No row of `operator.db` is touched.

        The operator must be off: a thread could otherwise move while it is deleted.
        """
        lock = _acquire(self._lock_path)
        try:
            old = self.orchestrator.flow.finished_before(SystemClock().now() - keep)
            freed = 0 if dry_run or not old else self._checkpoints.prune(old)
        finally:
            lock.close()
        return len(old), freed

    def close(self) -> None:
        self._checkpoints.close()
        if self._lock:
            self._lock.close()
            self._lock = None

    def _propose_seed_changes(self) -> None:
        with self.db.transaction() as conn:
            for kind, entry in self.registry.seed_differences(conn):
                self._propose(conn, kind, entry)

    def _screen_registry(self) -> None:
        """Only text about what is sold: rules and instructions are orders, and meant to be."""
        with self.db.transaction() as conn:
            catalog = self.registry.catalog(conn)
            for kind in ("product", "claim", "template"):
                for entry in catalog.all(kind):
                    self._screen_entry(conn, entry)

    def _screen_entry(self, conn: sqlite3.Connection, entry: Entry) -> None:
        texts = list(screening.texts_in(entry))
        screen_entry(self.security, conn, str(entry["id"]), entry_hash(entry), texts)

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
                    screen_brief(self.security, conn, ctx, text)
        return is_new

    # ------------------------------------------------------------ runs over the operator contract

    def open_run(self, order: RunOrder, request_sha256: str) -> dict[str, Any]:
        """The first answer for this run id, now or from before."""
        ctx = TraceContext(new_id("trc"), order.run_id)
        with self.db.transaction() as conn:
            known = self.runs.answered(conn, ctx, "start_session", order.run_id, request_sha256)
            if known is not None:
                return known
            problem = self.runs.open(conn, ctx, order)
            answer = {"accepted": False, "message": problem} if problem else {"accepted": True}
            self.runs.remember(conn, "start_session", order.run_id, request_sha256, answer)
        self.sync_clock()
        if self.desk and answer["accepted"]:
            self.desk.open(order.run_id)
        return answer

    def run_event(
        self,
        event_id: str,
        kind: str,
        virtual_now: datetime,
        payload: dict[str, Any],
        request_sha256: str,
    ) -> dict[str, Any]:
        """Move the run's time, store the event, and say what became of it."""
        self.finish_stop()
        with self.db.transaction() as conn:
            run = run_store.latest_run(conn)
            if run is None:
                raise NoRunError
            ctx = TraceContext(new_id("trc"), run.session_id, event_id)
            known = self.runs.answered(
                conn, ctx, "deliver", event_id, request_sha256, scope=run.session_id
            )
            if known is None and run.state == "open":
                run_store.advance_run(conn, run.session_id, iso(virtual_now))
        event = IncomingEvent(run.session_id, event_id, kind, payload, iso(virtual_now))
        if known is not None:
            self.inbox.repeated(event)
            return known
        self.sync_clock()
        receipt = self.inbox.deliver(event)
        if self.desk and receipt.status == "processed" and run.state == "open":
            # The answer says what was done, so the work comes first. A crash in between leaves no
            # answer: the event comes again, and the ledger does only what is missing.
            status, summary = self.desk.handle(run.session_id, event_id)
        else:
            status, summary = self._outcome(receipt.status, kind)
        answer = {"event_id": event_id, "status": status, "summary": summary}
        with self.db.transaction() as conn:
            self.runs.remember(
                conn, "deliver", event_id, request_sha256, answer, scope=run.session_id
            )
        return answer

    def keep_event(self, session_id: str, event_id: str, kind: str, payload: dict[str, Any]) -> str:
        """Store an event whose sender only wants to know that we have it. The work comes after the
        answer. It carries no time of the run, so it happened at the latest time that we know."""
        self.finish_stop()
        with self.db.read() as conn:
            run = run_store.latest_run(conn)
        if run is None or run.session_id != session_id:
            raise NoRunError
        event = IncomingEvent(run.session_id, event_id, kind, payload, run.virtual_now)
        return self.inbox.deliver(event).status

    def refuse_event(self, arguments: dict[str, Any], code: str) -> None:
        """A `deliver` call that does not match the contract. It may still carry a message."""
        with self.db.read() as conn:
            run = run_store.latest_run(conn)
        if run is not None:
            event_id, kind = arguments.get("event_id"), arguments.get("kind")
            self.inbox.refuse(run.session_id, event_id, kind, arguments.get("payload"), code)

    def _outcome(self, stored_as: str, kind: str) -> tuple[str, str]:
        """Contract v1 names four outcomes and does not define them. This is how we use them."""
        with self.db.read() as conn:
            run, stopped = run_store.latest_run(conn), self.kill.is_stopped(conn)
        if stored_as in ("ignored", "rejected"):
            return "ignored", "Stored. There is nothing for this operator to do with it."
        if stored_as != "processed":
            return "deferred", "Stored, but not processed yet. It is kept and the owner can see it."
        if run is None or run.state != "open":
            return "ignored", "The run is over. An opt-out still counts; nothing else is done."
        if stopped:
            return "deferred", "Stored. The operator is stopped, so nothing is done until a resume."
        if kind == OWNER_CHANGED:
            return "deferred", "The owner was told. Rules and prices change only with an approval."
        if self.has_work():
            return "accepted", "Stored. The agents work on it now."
        return "handled", "Done. Nothing is waiting because of it."

    def stop_run(
        self, stop_id: str, reason: str, virtual_now: datetime | None, request_sha256: str
    ) -> dict[str, Any]:
        """The caller's kill switch: everything stops, and the run never continues.

        The file goes first and needs no database. The rest is one transaction, so there is no
        moment in which the operator is stopped but its run could still go on after a resume.
        """
        ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
        with self.db.transaction() as conn:
            known = self.runs.answered(conn, ctx, "stop", stop_id, request_sha256)
        if known is not None:
            return known
        self.kill.write_file()
        with self.db.transaction() as conn:
            # The same call can come twice at once. The other one may have been faster.
            known = self.runs.answered(conn, ctx, "stop", stop_id, request_sha256)
            if known is not None:
                return known
            run = run_store.open_run(conn)
            if run is not None and virtual_now is not None:
                run_store.advance_run(conn, run.session_id, iso(virtual_now))
            _, count = self._stop_all(conn, ctx, by="stop tool", reason=reason)
            repo.insert_notification(
                conn,
                kind="run.stopped",
                subject_id=stop_id,
                message=f"stopped from outside, with {count} actions open",
                at=self._now(),
            )
            answer = {"stopped": True, "open_actions": count}
            self.runs.remember(conn, "stop", stop_id, request_sha256, answer)
        self.sync_clock()
        return answer

    def end_run(self, *, by: str) -> str | None:
        """The owner closes the open run, so that another can open. Returns its id."""
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            run = run_store.open_run(conn)
            if run is not None:
                ctx = TraceContext(new_id("trc"), run.session_id)
                self.runs.close(conn, ctx, run.session_id, "ended", "ended by the owner")
        return run.session_id if run else None

    def product_ids(self) -> list[str]:
        with self.db.read() as conn:
            return [str(p["id"]) for p in self.registry.catalog(conn).all("product")]

    def open_run_id(self) -> str | None:
        with self.db.read() as conn:
            run = run_store.open_run(conn)
        return run.session_id if run else None

    def is_stopped(self) -> bool:
        with self.db.read() as conn:
            return self.kill.is_stopped(conn)

    def run_status(self, *, ready: bool = True) -> dict[str, Any]:
        """What is stored right now, not whether a request happens to be running."""
        with self.db.read() as conn:
            run = run_store.latest_run(conn)
            stopped = self.kill.is_stopped(conn) or (run is not None and run.state == "stopped")
            found = operations.look(conn, self._now())
            found["ready_actions"] = [i.outbox_id for i in repo.outbox_in_state(conn, "approved")]
            version = run_store.memory_version(conn)
        in_flight = [f"{name}:{item}" for name in _IN_FLIGHT for item in found[name]]
        if self.desk and run is not None:
            in_flight += [f"open_cases:{item}" for item in self.desk.waiting(run.session_id)]
        state = "idle"
        if stopped:
            state = "stopped"
        elif not ready:
            state = "restarting"
        elif in_flight or self.has_work():
            state = "working"
        return {"state": state, "in_flight": in_flight[:50], "memory_version": version}

    def deliver(self, event: IncomingEvent) -> Receipt:
        return self.inbox.deliver(event)

    def has_work(self, skip: frozenset[str] = frozenset()) -> bool:
        self.finish_stop()
        return self.orchestrator.has_work(skip)

    def work(
        self,
        max_steps: int = MAX_STEPS,
        *,
        reconcile: bool = True,
        skip: frozenset[str] = frozenset(),
    ) -> WorkReport:
        """Run agents, due follow-ups and approved actions until nothing is left to do now."""
        self.finish_stop()
        return self.orchestrator.work(max_steps, reconcile=reconcile, skip=skip)

    def beat(self) -> Beat:
        """Look at the whole pipeline once, and repair what is safe to repair."""
        self.finish_stop()
        beat = self.heartbeat.beat()
        if self.desk:
            self.desk.beat(self.open_run_id())
        return beat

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
        if kind in ("product", "claim", "template"):
            self._screen_entry(conn, entry)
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

    def decide(
        self,
        approval_id: str,
        *,
        grant: bool,
        by: str,
        avoid: tuple[str, ...] = (),
        note: str = "",
    ) -> Approval:
        """Record the owner's decision and carry it out, in one transaction.

        A denial may carry a correction: claims to `avoid`, now and in all later work. The
        message is then written again without them, and checked and approved like any other.
        """
        try:
            return self._decide(approval_id, grant=grant, by=by, avoid=avoid, note=note)
        except ApprovalError as exc:
            ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
            self._trace(ctx, "approval.refused", "refused", str(exc))
            with self.db.transaction() as conn:
                self.security.record(
                    conn, ctx, Level.BLOCKED, source="approval", category="approval",
                    enforcement="not decided", subject="approval",
                    alert="somebody tried to decide an approval in a way that does not count",
                )  # fmt: skip
            raise

    def _decide_by_event(self, conn: sqlite3.Connection, approval_id: str, grant: bool) -> str:
        """`approval.decided`: the owner answered in the caller's world. Only about messages and
        orders. What may be claimed or charged at all is never decided from outside."""
        approval = repo.get_approval(conn, approval_id)
        if approval is None or approval.subject_kind != "outbox":
            raise EventUnreadableError("approval.decided names no message or order that waits")
        owner = self.registry.catalog(conn).owner_id
        try:
            approval, is_new = self.approvals.decide(conn, approval_id, grant=grant, by=owner)
        except ApprovalError as exc:
            raise EventUnreadableError("approval.decided contradicts an earlier decision") from exc
        if is_new:
            self.outbox.on_approval(conn, approval.subject_id, granted=grant)
        return f"approval {approval.state}"

    def _withdraw_decided(self, conn: sqlite3.Connection, approval_id: str) -> None:
        """The owner's answer came twice under one id, and not the same. It counts for nothing."""
        approval = repo.get_approval(conn, approval_id)
        if approval is not None and approval.subject_kind == "outbox":
            self.outbox.withdraw(conn, approval.subject_id, "two different answers under one id")

    def _decide(
        self, approval_id: str, *, grant: bool, by: str, avoid: tuple[str, ...], note: str
    ) -> Approval:
        with self.db.transaction() as conn:
            if avoid and grant:
                raise ApprovalError("a correction comes with a denial")
            catalog = self.registry.catalog(conn)
            if unknown := [c for c in avoid if catalog.get("claim", c) is None]:
                raise ApprovalError(f"no such claim: {', '.join(unknown)}")
            approval, is_new = self.approvals.decide(conn, approval_id, grant=grant, by=by)
            if is_new and avoid:
                self.memory.write(
                    conn,
                    scope=Scope.BUSINESS,
                    subject_id=lessons.SUBJECT,
                    source=Source.OWNER,
                    source_ref=approval_id,
                    content=canonical_json({"avoid": list(avoid), "note": note}),
                )
            if is_new and approval.subject_kind == "outbox":
                self.outbox.on_approval(
                    conn, approval.subject_id, granted=grant, corrected=bool(avoid)
                )
            elif is_new and grant:
                self.registry.apply(conn, approval.subject_id)
            elif is_new:
                repo.set_change_state(conn, approval.subject_id, "denied")
        return approval

    def take_back_correction(self, entry_id: str, *, by: str) -> bool:
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            return self.memory.forget_entry(conn, Scope.BUSINESS, entry_id)

    def _require_owner(self, conn: sqlite3.Connection, by: str) -> None:
        if by != self.registry.catalog(conn).owner_id:
            raise ApprovalError("only the owner can do this")

    def review_hold(
        self, contact_id: str, *, opt_out: bool, by: str, seen: str | None = None
    ) -> bool:
        """The owner read an unclear message. False means there was nothing to review.

        `seen` is the code shown with the messages (`hold_code`). Allowing contact needs it. An
        address hash instead of a contact works for people whom only the restriction log knows.
        """
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            contact = repo.get_contact(conn, contact_id) or repo.find_contact(conn, contact_id)
            ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
            if contact is None:
                return self.opt_outs.review_address(
                    conn, contact_id, opt_out=opt_out, by=by, seen=seen
                )
            return self.opt_outs.review(conn, ctx, contact, opt_out=opt_out, by=by, seen=seen)

    def hold_code(self, contact_id: str) -> str:
        with self.db.read() as conn:
            contact = repo.get_contact(conn, contact_id)
            return messages_code(conn, contact.address_hash if contact else contact_id)

    def resume_sending(self, ref: str, *, by: str, seen: str, sender: str | None = None) -> bool:
        """The owner looked at a message from nobody knows whom. False if no such pause is open.

        Nothing else ends a pause: no approval, no answer to a hold, no `resume` after a stop."""
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
            return self.intake.resume_sending(conn, ctx, ref, by=by, seen=seen, sender=sender)

    def rebuild_restrictions(self, *, by: str) -> bool:
        """After the restriction log was lost or damaged. True if nothing was missing from it."""
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            whole = self.restrictions.rebuild(conn)
            ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
            result = "whole" if whole else "everybody on hold"
            self.tracer.record(
                conn, ctx, "runtime", "restrictions.rebuilt", result, "asked by the owner"
            )
        return whole

    def resolve_uncertain(self, outbox_id: str, *, was_sent: bool, by: str) -> str:
        with self.db.transaction() as conn:
            self._require_owner(conn, by)
            return self.outbox.resolve(conn, outbox_id, was_sent=was_sent, by=by)

    # ------------------------------------------------------------ stop and status

    # One rule for every way to stop: the open run is closed in the transaction that records the
    # stop, and a closed run never opens again. A stop that got no further than the KILL file is
    # completed by whoever looks next, and always before a resume.

    def stop(self, *, by: str, reason: str) -> StopReport:
        """Stop everything that reaches outside, close the run, and wait for a request that is
        under way. The file goes first: it needs no database."""
        self.kill.write_file()
        with self.db.transaction() as conn:
            ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
            run_id, count = self._stop_all(conn, ctx, by=by, reason=reason)
        quiet = self.outbox.quiesce(STOP_WAIT_S)
        with self.db.read() as conn:
            unresolved = len(run_store.unresolved_actions(conn))
        return StopReport(run_id, count, unresolved, not quiet)

    def finish_stop(self) -> None:
        """Complete a stop that only left the KILL file: made by hand, or cut off by a crash."""
        with self.db.read() as conn:
            if not self._stop_is_unfinished(conn):
                return
        with self.db.transaction() as conn:
            if self._stop_is_unfinished(conn):
                ctx = TraceContext(new_id("trc"), SYSTEM_SESSION)
                self._stop_all(conn, ctx, by=UNFINISHED_BY, reason="a stop was not finished")

    def _stop_is_unfinished(self, conn: sqlite3.Connection) -> bool:
        if not self.kill.is_stopped(conn):
            return False
        return not self.kill.is_recorded(conn) or run_store.open_run(conn) is not None

    def _stop_all(
        self, conn: sqlite3.Connection, ctx: TraceContext, *, by: str, reason: str
    ) -> tuple[str | None, int]:
        """Returns the run it closed, and how many actions were open or are still unresolved."""
        completed_for_it = repo.get_system_state(conn).changed_by == UNFINISHED_BY
        self.kill.stop(conn, by=by, reason=reason)
        self.tracer.record(conn, ctx, "runtime", "operator.stopped", "stopped", reason, by=by)
        found = {i.outbox_id for i in run_store.unresolved_actions(conn)}
        run, last = run_store.open_run(conn), run_store.latest_run(conn)
        if last is not None:
            found |= set(market_store.unsettled_actions(conn, last.session_id))
        if run is None:
            if last is not None and completed_for_it:
                # This is the first stop to get through since we completed one that was cut off.
                # Whoever asks again has to hear what that one found.
                found |= set(run_store.cancelled_actions(conn, last.session_id, RUN_OVER))
            return None, len(found)
        found |= {i.outbox_id for i in run_store.unfinished_actions(conn, run.session_id)}
        ctx = TraceContext(ctx.trace_id, run.session_id)
        self.runs.close(conn, ctx, run.session_id, "stopped", reason)
        return run.session_id, len(found)

    def resume(self, *, by: str, reason: str) -> None:
        """Allow new work. A run that was stopped stays closed: the caller has to open another."""
        with self.db.read() as conn:
            self._require_owner(conn, by)
        self.finish_stop()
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
            counts = repo.count_by_state(conn) | workflow.count_by_state(conn)
            last = operations.last_heartbeat(conn)
        beat = self.heartbeat.look()
        return {
            "state": "stopped" if stopped else "running",
            "models_enabled": self.gateway.enabled,
            "budget": self.gateway.usage(),
            "heartbeat": {
                "state": beat.state,
                "last_beat_at": last[0] if last else None,
                "found": beat.counts(),
            },
            **counts,
        }

    def progress(self) -> dict[str, Any]:
        """The owner's goal against what was really recorded, and how good our forecasts were."""
        with self.db.read() as conn:
            goal = self.registry.catalog(conn).all("owner")[0]["goal"]
            pilots = operations.list_pilots(conn)
            scored = [f.score for f in operations.list_forecasts(conn) if f.score is not None]
            calls = repo.first_notified(conn, "call.requested")
            run = run_store.latest_run(conn)
        measure = goal["measure"]
        times = {
            "pilots_ordered": [p.created_at for p in pilots],
            "qualified_calls_requested": calls,
        }[measure]
        since = None
        if goal["period_days"]:
            since = iso(self.clock.now() - timedelta(days=goal["period_days"]))
        reached = sum(1 for at in times if since is None or at >= since)
        confirmed = goal["status"] == "confirmed"
        return {
            "goal": goal,
            "evidence": EVIDENCE[measure],
            "counted_since": since,
            "reached": reached,
            # Without the owner's own target there is nothing to have reached.
            "target_met": reached >= goal["target"] if confirmed else None,
            "run_goal": json.loads(run.goal_json) if run else None,
            "run_deadline": run.deadline_at if run else None,
            "pilots": [{"reference": p.reference, "state": p.state} for p in pilots],
            "forecasts_scored": len(scored),
            "mean_brier_score": round(sum(scored) / len(scored), 3) if scored else None,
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
