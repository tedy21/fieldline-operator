"""One rule for every way to stop: a stopped run never goes on, whoever stopped it and however far
the stop got. Only a new `start_session`, after the owner's `resume`, opens a run again.

`test_stop_boundaries.py` looks at single actions, `tests/recovery/test_stop_kill.py` at real kills.
"""

import sqlite3
import threading
import time
from typing import Any

import pytest

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.messaging.outbox import OutboxError
from fieldline_operator.persistence import db, runs, workflow
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.model import ActionKind, OutboundRequest
from fieldline_operator.runtime import Operator
from simhours import event_args, start_args, stop_args

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
OFFER = "Please describe the pilot."
ANA, OWNER = "ana@acme.sim.test", "owner-dev"


class Market:
    """A run with one message sent, and a second one that waits for the owner."""

    def __init__(self, make_harness: Any, settings: Any) -> None:
        self.mail = SandboxMail(settings.home / "sandbox-mail.jsonl")
        self.orders = SandboxOrders(settings.home / "orders.jsonl")
        self.h = make_harness(using=settings, mail=self.mail, orders=self.orders)
        self.call("start_session", start_args("run-9"))
        self.write("e1", NEED)
        self.write("e2", OFFER)
        with self.h.op.db.read() as conn:
            (one,) = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        self.approval = one.approval_id
        self.sent = len(self.mail.sent())

    def call(self, tool: str, arguments: Any) -> Any:
        return OperatorEndpoint(self.h.op).call(tool, arguments)

    def write(self, event_id: str, text: str, address: str = ANA) -> Any:
        answer = self.call("deliver", event_args(event_id, from_address=address, text=text))
        self.h.op.work()
        return answer

    def rows(self, sql: str) -> list[tuple[Any, ...]]:
        with self.h.op.db.read() as conn:
            return [tuple(r) for r in conn.execute(sql)]

    def run_state(self, run_id: str = "run-9") -> str:
        return dict(self.rows("SELECT session_id, state FROM runs"))[run_id]

    def turn_everything(self) -> None:
        """Whatever could wake old work up."""
        for _ in range(2):
            self.h.op.work()
            self.h.op.beat()
        self.h.clock.advance(days=5)
        self.h.op.work()
        self.h.op.beat()

    def assert_over(self) -> None:
        assert self.run_state() == "stopped"
        assert len(self.mail.sent()) == self.sent
        assert self.orders.placed() == []
        assert self.rows("SELECT 1 FROM outbox WHERE state IN ('pending', 'approved')") == []


@pytest.fixture
def market(make_harness, sales_settings) -> Market:
    return Market(make_harness, sales_settings)


def _contract(m: Market) -> None:
    assert m.call("stop", stop_args())["stopped"] is True


def _unreadable(m: Market) -> None:
    assert m.call("stop", {"stop_id": 7}) == {"stopped": True}


def _owner(m: Market) -> None:
    m.h.op.stop(by=OWNER, reason="enough")


def _by_hand(m: Market) -> None:
    (m.h.settings.home / "KILL").touch()


def _no_database(m: Market) -> None:
    """The stop is answered from the file alone, because somebody holds the database."""
    blocker = sqlite3.connect(m.h.op.db.path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    usual, db.BUSY_TIMEOUT_MS = db.BUSY_TIMEOUT_MS, 100  # so that the test need not wait for it
    try:
        assert m.call("stop", stop_args()) == {"stopped": True}
    finally:
        db.BUSY_TIMEOUT_MS = usual
        blocker.execute("ROLLBACK")
        blocker.close()


WAYS = {
    "contract": _contract,
    "contract, unreadable": _unreadable,
    "contract, database locked": _no_database,
    "owner's command": _owner,
    "KILL file": _by_hand,
}


@pytest.fixture(params=WAYS.values(), ids=WAYS.keys())
def stop(request) -> Any:
    return request.param


# ---------------------------------------------------------------- the rule


@pytest.mark.parametrize("seen", ["at once", "after a restart"])
@pytest.mark.parametrize("approved", [False, True], ids=["waits for owner", "approved"])
def test_a_resume_does_not_revive_the_run(market, stop, seen: str, approved: bool) -> None:
    if approved:
        market.h.op.decide(market.approval, grant=True, by=OWNER)
    stop(market)
    if seen == "after a restart":
        market.h.restart()
    market.turn_everything()
    assert market.h.op.is_stopped()
    market.h.op.resume(by=OWNER, reason="checked")
    market.turn_everything()
    market.assert_over()


def test_a_start_completes_the_stop_before_anything_else(market) -> None:
    """Somebody may delete the file again before any work was looked for."""
    (market.h.settings.home / "KILL").touch()
    market.h.restart()
    (market.h.settings.home / "KILL").unlink()
    assert market.h.op.is_stopped()
    assert market.run_state() == "stopped"


def test_nothing_that_arrives_later_revives_it(market, stop) -> None:
    stop(market)
    market.h.op.resume(by=OWNER, reason="checked")
    late = event_args("a1", "approval.decided", approval_id=market.approval, granted=True)
    assert market.call("deliver", late)["status"] != "accepted"
    with pytest.raises(ApprovalError):
        market.h.op.decide(market.approval, grant=True, by=OWNER)
    first = {"accepted": True}  # the contract: a repeat gets the first answer, and does nothing
    assert market.call("start_session", start_args("run-9")) == first
    assert market.write("e3", "We accept the pilot on these terms.")["status"] == "ignored"
    assert market.write("e1", NEED)["event_id"] == "e1"
    assert market.write("e4", NEED, "bo@bolt.sim.test")["status"] == "ignored"
    market.call("stop", stop_args("stop-2"))
    market.h.op.resume(by=OWNER, reason="checked")
    market.turn_everything()
    market.assert_over()


def test_a_new_run_needs_the_owner_and_a_new_id(market, stop) -> None:
    stop(market)
    assert market.call("start_session", start_args("run-10"))["accepted"] is False
    market.h.op.resume(by=OWNER, reason="checked")
    assert market.call("start_session", start_args("run-11")) == {"accepted": True}
    market.write("e1", NEED, "bo@bolt.sim.test")
    assert len(market.mail.sent()) == market.sent + 1
    assert market.run_state() == "stopped"


def test_an_opt_out_still_counts_after_the_stop(market, stop) -> None:
    stop(market)
    market.write("e3", "Please unsubscribe me.")
    assert market.rows("SELECT state FROM prospects") == [("OPTED_OUT",)]


def test_a_closed_run_leaves_no_work_and_no_noise(market, stop) -> None:
    """Late mail is kept, but nobody plans to answer it, and the owner is not told to help."""
    stop(market)
    market.h.op.resume(by=OWNER, reason="checked")
    market.write("e4", NEED, "bo@bolt.sim.test")
    market.turn_everything()
    found = market.h.op.beat().found
    assert found["open_tasks"] == found["blocked_prospects"] == found["due_follow_ups"] == []
    assert market.rows("SELECT 1 FROM owner_notifications WHERE kind = 'attention.blocked'") == []


# ---------------------------------------------------------------- guards below the code


def test_the_database_refuses_a_resume_over_an_open_run(market) -> None:
    with market.h.op.db.transaction() as conn:
        market.h.op.kill.stop(conn, by="test", reason="test")
    with (
        pytest.raises(sqlite3.IntegrityError, match="still open"),
        market.h.op.db.transaction() as conn,
    ):
        market.h.op.kill.resume(conn, by=OWNER, reason="test")
    assert market.h.op.is_stopped()


def test_the_database_keeps_every_run(market) -> None:
    with (
        pytest.raises(sqlite3.IntegrityError, match="runs are kept"),
        market.h.op.db.transaction() as conn,
    ):
        conn.execute("DELETE FROM runs")


def test_no_action_can_be_added_to_a_closed_run(market, stop) -> None:
    stop(market)
    market.h.op.resume(by=OWNER, reason="checked")
    with market.h.op.db.read() as conn:
        contact_id = workflow.list_prospects(conn)[0].contact_id
    request = OutboundRequest(ActionKind.SEND_MESSAGE, contact_id, "late", ())
    with pytest.raises(OutboxError, match="the run is over"):
        market.h.op.submit("run-9", request)


def test_a_failed_resume_leaves_it_stopped(market, monkeypatch) -> None:
    """The KILL file may be the only sign of a stop. It goes only after the stop is recorded."""
    (market.h.settings.home / "KILL").touch()

    real = market.h.op.kill.resume

    def resume_then_fail(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise OSError("the disk is gone")

    monkeypatch.setattr(market.h.op.kill, "resume", resume_then_fail)
    with pytest.raises(OSError, match="the disk is gone"):
        market.h.op.resume(by=OWNER, reason="checked")
    assert market.h.op.is_stopped()
    assert market.run_state() == "stopped"


# ---------------------------------------------------------------- the moment of the write


def test_a_stop_and_a_resume_between_claim_and_request(market, stop, monkeypatch) -> None:
    """The stop is gone when the sender looks again, but the run is over."""
    market.h.op.decide(market.approval, grant=True, by=OWNER)
    gate, interrupted = market.h.op.outbox._gate, []
    real = gate.hold

    def hold_too_late() -> Any:
        if not interrupted:
            interrupted.append(market.rows("SELECT state FROM outbox ORDER BY seq")[-1])
            stop(market)
            market.h.op.resume(by=OWNER, reason="checked")
        return real()

    monkeypatch.setattr(gate, "hold", hold_too_late)
    market.h.op.work()
    monkeypatch.undo()
    assert interrupted == [("executing",)]
    market.turn_everything()
    market.assert_over()


# ---------------------------------------------------------------- repeats and honest answers


def test_the_same_stop_many_times_at_once(market) -> None:
    """Every copy gets the first answer, and one stop is recorded."""
    gate, answers = threading.Barrier(6), []

    def ask() -> None:
        endpoint = OperatorEndpoint(market.h.op)
        gate.wait()
        answers.append(endpoint.call("stop", stop_args()))

    threads = [threading.Thread(target=ask) for _ in range(6)]
    for one in threads:
        one.start()
    for one in threads:
        one.join(30)
    assert answers == [{"stopped": True, "open_actions": 1}] * 6
    notes = market.rows("SELECT 1 FROM owner_notifications WHERE kind = 'run.stopped'")
    assert len(notes) == 1


def test_different_stops_at_once(market) -> None:
    def contract(number: int) -> None:
        OperatorEndpoint(market.h.op).call("stop", stop_args(f"stop-{number}"))

    threads = [threading.Thread(target=contract, args=(n,)) for n in range(3)]
    threads += [threading.Thread(target=_owner, args=(market,)) for _ in range(3)]
    for one in threads:
        one.start()
    for one in threads:
        one.join(30)
    market.h.op.resume(by=OWNER, reason="checked")
    market.turn_everything()
    market.assert_over()


@pytest.fixture
def lost(market, monkeypatch) -> Market:
    """The second message left, or not: nobody can say."""

    def fail(*args: Any) -> str:
        raise TimeoutError

    monkeypatch.setattr(market.mail, "send", fail)
    monkeypatch.setattr(market.mail, "find_sent", fail)
    market.h.op.decide(market.approval, grant=True, by=OWNER)
    market.h.op.work()
    assert market.rows("SELECT state FROM outbox ORDER BY seq")[-1] == ("uncertain",)
    return market


def test_a_later_stop_still_counts_what_is_unresolved(lost) -> None:
    assert lost.call("stop", stop_args())["open_actions"] == 1
    assert lost.call("stop", stop_args("stop-2"))["open_actions"] == 1
    assert lost.h.op.stop(by=OWNER, reason="again").unresolved == 1


def test_a_repeat_after_a_cut_off_stop_hears_what_was_open(market) -> None:
    (market.h.settings.home / "KILL").touch()  # as far as the first call got
    market.h.restart()  # which completes it
    assert market.call("stop", stop_args()) == {"stopped": True, "open_actions": 1}
    assert market.call("stop", stop_args()) == {"stopped": True, "open_actions": 1}
    assert market.call("stop", stop_args("stop-2")) == {"stopped": True, "open_actions": 0}


def test_the_owner_settles_what_the_stop_left_open(lost) -> None:
    lost.h.op.stop(by=OWNER, reason="enough")
    ((outbox_id,),) = lost.rows("SELECT outbox_id FROM outbox WHERE state = 'uncertain'")
    # "It never left" must not make it ready again: its run is over.
    assert lost.h.op.resolve_uncertain(outbox_id, was_sent=False, by=OWNER) == "cancelled"
    lost.h.op.resume(by=OWNER, reason="checked")
    lost.turn_everything()
    lost.assert_over()


def test_a_lookup_after_the_stop_never_makes_it_ready_again(lost, monkeypatch) -> None:
    lost.h.op.stop(by=OWNER, reason="enough")
    monkeypatch.undo()  # now the service answers: it never got the message
    lost.h.restart()  # looks at open actions, also while stopped
    assert lost.rows("SELECT state FROM outbox ORDER BY seq")[-1] == ("cancelled",)
    lost.h.op.resume(by=OWNER, reason="checked")
    lost.turn_everything()
    lost.assert_over()


# ---------------------------------------------------------------- another process


def test_the_owners_stop_waits_for_another_process(market, sales_settings) -> None:
    """`fieldline stop` is its own process, so a lock inside the sender's process is not enough."""
    owner = Operator(sales_settings, SandboxMail(sales_settings.home / "unused"), None, None)
    entered, go = threading.Event(), threading.Event()
    real = market.mail.send

    def slow(message: Any) -> str:
        entered.set()
        assert go.wait(20)
        return real(message)

    market.mail.send = slow
    market.h.op.decide(market.approval, grant=True, by=OWNER)
    worker = threading.Thread(target=market.h.op.work)
    worker.start()
    assert entered.wait(20)
    reports: list[Any] = []
    stopper = threading.Thread(target=lambda: reports.append(owner.stop(by=OWNER, reason="enough")))
    stopper.start()
    time.sleep(0.4)
    assert reports == []  # not done while a request is out
    assert market.h.op.is_stopped()
    go.set()
    stopper.join(20)
    worker.join(20)
    owner.close()
    (report,) = reports
    assert (report.run_id, report.write_under_way, report.unresolved) == ("run-9", False, 0)
    assert market.rows("SELECT state FROM outbox ORDER BY seq")[-1] == ("sent",)


def test_the_owner_hears_that_a_request_is_still_out(
    market, sales_settings, monkeypatch, capsys
) -> None:
    from fieldline_operator import runtime
    from fieldline_operator.adapters.cli import World, _stop

    monkeypatch.setattr(runtime, "STOP_WAIT_S", 0.3)
    entered, go = threading.Event(), threading.Event()
    real = market.mail.send

    def slow(message: Any) -> str:
        entered.set()
        assert go.wait(20)
        return real(message)

    market.mail.send = slow
    market.h.op.decide(market.approval, grant=True, by=OWNER)
    worker = threading.Thread(target=market.h.op.work)
    worker.start()
    assert entered.wait(20)
    owner = Operator(sales_settings, SandboxMail(sales_settings.home / "unused"), None, None)
    report = owner.stop(by=OWNER, reason="enough")
    assert report.write_under_way
    assert report.unresolved == 1
    wiring = World(sales_settings, market.h.clock)
    assert _stop(owner, wiring, by=OWNER, reason="again") == 1  # the command's exit code
    assert "one request is still under way" in capsys.readouterr().out
    go.set()
    worker.join(20)
    owner.close()
    assert owner.stop(by=OWNER, reason="again").unresolved == 0


# ---------------------------------------------------------------- restore


def test_a_backup_from_before_the_stop_does_not_bring_the_run_back(
    market, sales_settings, tmp_path
) -> None:
    from fieldline_operator.adapters.cli import _restore

    market.h.op.decide(market.approval, grant=True, by=OWNER)
    copy = tmp_path / "backup.db"
    market.h.op.db.backup(copy)
    market.h.op.work()  # the approved message leaves after the backup
    market.sent += 1
    _contract(market)
    market.h.op.close()
    for file in sales_settings.home.glob("operator.db*"):
        file.unlink()
    (sales_settings.home / "KILL").unlink()
    fresh = Operator(sales_settings, market.mail, None, market.h.clock, orders=market.orders)
    assert _restore(sales_settings, fresh, copy) == 0
    fresh.close()
    market.h.op = market.h._open()
    # It was looked up, not taken for cancelled: it did leave.
    assert market.rows("SELECT state FROM outbox ORDER BY seq")[-1] == ("sent",)
    market.h.op.resume(by=OWNER, reason="checked")
    market.turn_everything()
    market.assert_over()


def test_a_plain_session_is_not_a_run(sales) -> None:
    """Local sessions, as in the simulator, have no caller who was told "stopped". They pause."""
    sales.op.stop(by=OWNER, reason="two days off")
    sales.write("evt-1", NEED)
    assert sales.mail.sent() == []
    sales.op.resume(by=OWNER, reason="back")
    sales.op.work()
    assert len(sales.mail.sent()) == 1
    with sales.op.db.read() as conn:
        assert runs.latest_run(conn) is None
