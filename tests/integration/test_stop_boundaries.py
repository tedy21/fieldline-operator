"""What a stop does to an action, by how far that action has come.

not started   cancelled for good by every stop
in progress   a request that has left is waited for; its result is recorded
uncertain     stays uncertain, and is not looked up or repeated while stopped
finished      stays finished
"""

import threading
import time
from typing import Any

import pytest

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.adapters.simhours import endpoint
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.agents.model import Answer, Job, TaskKind
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.persistence import repositories as repo
from simhours import event_args, start_args, stop_args

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
ANA, OWNER = "ana@acme.sim.test", "owner-dev"


class SlowMail(SandboxMail):
    """Holds a request open until the test lets it go."""

    def __init__(self, path: Any) -> None:
        super().__init__(path)
        self.entered, self.go, self.slow = threading.Event(), threading.Event(), False
        self.fail = False

    def send(self, message: Any) -> str:
        if self.fail:
            raise TimeoutError
        if self.slow:
            self.entered.set()
            assert self.go.wait(20)
        return super().send(message)


class Run:
    def __init__(self, make_harness: Any, settings: Any, **more: Any) -> None:
        self.mail = SlowMail(settings.home / "sandbox-mail.jsonl")
        self.orders = SandboxOrders(settings.home / "orders.jsonl")
        self.h = make_harness(using=settings, mail=self.mail, orders=self.orders, **more)
        self.call = OperatorEndpoint(self.h.op).call
        self.call("start_session", start_args("run-9"))

    def write(self, event_id: str, text: str, *, work: bool = True) -> None:
        self.call("deliver", event_args(event_id, from_address=ANA, text=text))
        if work:
            self.h.op.work()

    def grant(self, *, work: bool) -> None:
        with self.h.op.db.read() as conn:
            (one,) = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        self.h.op.decide(one.approval_id, grant=True, by=OWNER)
        if work:
            self.h.op.work()

    def states(self) -> list[str]:
        with self.h.op.db.read() as conn:
            return [r[0] for r in conn.execute("SELECT state FROM outbox ORDER BY seq")]

    def after_a_restart_and_a_resume(self) -> None:
        """Everything that could wake something up again."""
        self.h.restart()
        assert self.h.op.is_stopped()
        self.h.op.work()
        self.h.op.beat()
        self.h.op.resume(by=OWNER, reason="checked")
        self.h.clock.advance(days=4)
        self.h.op.work()
        self.h.op.beat()
        self.h.op.work()


@pytest.fixture
def run(make_harness, sales_settings) -> Run:
    return Run(make_harness, sales_settings)


def test_not_started_approved_but_not_sent(run) -> None:
    run.write("e1", NEED)
    run.write("e2", "Please describe the pilot.")
    run.grant(work=False)
    assert run.states() == ["sent", "approved"]
    assert run.call("stop", stop_args()) == {"stopped": True, "open_actions": 1}
    run.after_a_restart_and_a_resume()
    assert run.states() == ["sent", "cancelled"]
    assert len(run.mail.sent()) == 1


def test_not_started_an_approved_order(run) -> None:
    run.write("e1", NEED)
    run.write("e2", "Please describe the pilot.")
    run.grant(work=True)
    run.write("e3", "We accept the pilot on these terms.")
    run.grant(work=False)
    run.call("stop", stop_args())
    run.after_a_restart_and_a_resume()
    assert run.orders.placed() == []


def test_not_started_a_follow_up_that_waits_for_its_date(run) -> None:
    run.write("e1", NEED)
    run.call("stop", stop_args())
    run.after_a_restart_and_a_resume()
    assert len(run.mail.sent()) == 1


def test_not_started_a_specialist_at_work(make_harness, sales_settings) -> None:
    stops: list[Any] = []

    class Stopping(RuleBrain):
        def run(self, job: Job) -> Answer:
            if job.kind == TaskKind.COMPOSE and not stops:
                stops.append(run.call("stop", stop_args()))
            return super().run(job)

    run = Run(make_harness, sales_settings, brain=Stopping())
    run.write("e1", NEED)
    assert stops == [{"stopped": True, "open_actions": 0}]
    run.after_a_restart_and_a_resume()
    assert run.mail.sent() == []


def test_not_started_the_stop_comes_between_the_claim_and_the_request(run, monkeypatch) -> None:
    real = run.h.op.outbox._claim

    def claim_then_stop(conn: Any, item: Any) -> Any:
        message = real(conn, item)
        if message is not None:
            run.h.op.kill.write_file()  # the first thing that every stop does
        return message

    monkeypatch.setattr(run.h.op.outbox, "_claim", claim_then_stop)
    run.write("e1", NEED)
    assert run.mail.sent() == []
    assert run.states() == ["approved"]  # given back; cancelled as soon as the run is closed
    monkeypatch.undo()
    assert run.call("stop", stop_args()) == {"stopped": True, "open_actions": 1}
    run.after_a_restart_and_a_resume()
    assert run.mail.sent() == []
    assert run.states() == ["cancelled"]


def test_an_unused_claim_does_not_count_as_an_attempt(sales, monkeypatch) -> None:
    """Otherwise a few stops would use up the attempts of a message that never left. Only a plain
    session goes on after a stop, so this uses one; a run is over."""
    real = sales.op.outbox._claim

    def claim_then_stop(conn: Any, item: Any) -> Any:
        message = real(conn, item)
        sales.op.kill.write_file()
        return message

    monkeypatch.setattr(sales.op.outbox, "_claim", claim_then_stop)
    for number in range(4):
        if number:
            sales.op.resume(by=OWNER, reason="checked")
            sales.op.work()
        else:
            sales.write("e1", NEED)
        assert sales.mail.sent() == []
    monkeypatch.undo()
    sales.op.resume(by=OWNER, reason="checked")
    sales.op.work()
    assert len(sales.mail.sent()) == 1


def test_in_progress_the_stop_waits_and_nothing_follows(run) -> None:
    run.mail.slow = True
    run.write("e1", NEED, work=False)
    worker = threading.Thread(target=run.h.op.work)
    worker.start()
    assert run.mail.entered.wait(20)
    answer: list[Any] = []
    stopper = threading.Thread(target=lambda: answer.append(run.call("stop", stop_args())))
    stopper.start()
    time.sleep(0.5)
    assert run.h.op.is_stopped()  # at once for everything that has not begun
    assert answer == []  # but not answered while a request is out
    run.mail.go.set()
    stopper.join(20)
    worker.join(20)
    assert answer == [{"stopped": True, "open_actions": 1}]
    assert run.states() == ["sent"]  # it really left, and that is what is recorded
    run.after_a_restart_and_a_resume()
    assert len(run.mail.sent()) == 1


def test_in_progress_a_request_that_hangs_does_not_hold_the_answer_for_ever(
    run, monkeypatch
) -> None:
    """The contract allows 15 seconds. What is still out then is looked up later."""
    monkeypatch.setattr(endpoint, "STOP_BUDGET_S", 0.5)
    run.mail.slow = True
    run.write("e1", NEED, work=False)
    worker = threading.Thread(target=run.h.op.work)
    worker.start()
    assert run.mail.entered.wait(20)
    began = time.monotonic()
    assert run.call("stop", stop_args())["stopped"] is True
    assert time.monotonic() - began < 5
    run.mail.go.set()
    worker.join(20)
    assert len(run.mail.sent()) == 1


def test_uncertain_stays_uncertain_and_is_not_repeated(run) -> None:
    run.mail.fail = True
    run.mail.find_sent = lambda key: (_ for _ in ()).throw(TimeoutError())
    run.write("e1", NEED)
    assert run.states() == ["uncertain"]
    run.call("stop", stop_args())
    run.mail.fail = False
    run.after_a_restart_and_a_resume()
    assert run.states() == ["uncertain"]
    assert run.mail.sent() == []


def test_finished_stays_finished(run) -> None:
    run.write("e1", NEED)
    run.call("stop", stop_args())
    run.after_a_restart_and_a_resume()
    assert run.states() == ["sent"]
    assert len(run.mail.sent()) == 1
