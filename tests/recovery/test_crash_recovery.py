"""A crash is simulated with a BaseException (nothing may catch it), and once for real."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.messaging.contacts import OptOuts
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part

pytestmark = pytest.mark.recovery


class Crash(BaseException):
    pass


class CrashingMail(SandboxMail):
    crash: str = ""

    def send(self, message: Any) -> str:
        if self.crash == "before":
            raise Crash
        reference = super().send(message)
        if self.crash == "after":
            raise Crash
        if self.crash == "slow":
            raise TimeoutError
        return reference


def queue(h: Any) -> str:
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, h.contact().contact_id, "reply:1", (Part.claim("dh-c1"),)
    )
    return str(h.op.submit("run-1", request).outbox_id)


@pytest.fixture
def crashing(make_harness, settings) -> Any:
    return make_harness(mail=CrashingMail(settings.home / "sandbox-mail.jsonl"))


@pytest.mark.parametrize(("crash", "state"), [("before", "approved"), ("after", "sent")])
def test_a_crash_while_sending_never_sends_twice(crashing, crash: str, state: str) -> None:
    h = crashing
    item = queue(h)
    h.mail.crash = crash
    with pytest.raises(Crash):
        h.op.outbox.dispatch(item)
    assert h.outbox_state(item) == "sending"
    h.mail.crash = ""
    h.restart()
    assert h.outbox_state(item) == state
    h.op.outbox.dispatch_pending()
    assert h.outbox_state(item) == "sent"
    assert len(h.mail.sent()) == 1
    assert len(h.traces("recovery.outbox")) == 1


def test_a_send_without_an_answer_is_looked_up_not_repeated(crashing) -> None:
    h = crashing
    item = queue(h)
    h.mail.crash = "slow"
    assert h.op.outbox.dispatch(item) == "ambiguous"
    h.mail.crash = ""
    h.op.outbox.dispatch_pending()
    assert len(h.mail.sent()) == 1
    assert h.op.outbox.recover() == {item: "sent"}


def test_an_unknown_outcome_stays_unknown_when_the_service_cannot_tell(
    crashing, monkeypatch
) -> None:
    h = crashing
    item = queue(h)
    h.mail.crash = "slow"
    h.op.outbox.dispatch(item)

    def unavailable(key: str) -> str | None:
        raise ConnectionError

    monkeypatch.setattr(h.mail, "find_sent", unavailable)
    assert h.op.outbox.recover() == {item: "ambiguous"}
    h.op.outbox.dispatch_pending()
    assert len(h.mail.sent()) == 1


def test_an_opt_out_after_a_crash_still_wins(crashing) -> None:
    h = crashing
    item = queue(h)
    h.mail.crash = "before"
    with pytest.raises(Crash):
        h.op.outbox.dispatch(item)
    h.mail.crash = ""
    h.deliver("evt-1", text="unsubscribe")
    h.restart()
    h.op.outbox.dispatch_pending()
    assert h.outbox_state(item) == "cancelled"
    assert h.mail.sent() == []


def test_a_crash_while_processing_is_undone_and_then_finished(h, monkeypatch) -> None:
    real = OptOuts.process

    def crash_after_writing(*args: Any) -> bool:
        real(*args)
        raise Crash

    monkeypatch.setattr(OptOuts, "process", crash_after_writing)
    with pytest.raises(Crash):
        h.deliver("evt-1", text="unsubscribe")
    assert h.traces("opt_out.recorded") == []
    monkeypatch.undo()
    h.restart()
    assert h.recovered["events"] == {"evt-1": "processed"}
    assert len(h.traces("opt_out.recorded")) == 1
    assert len(h.traces("recovery.event")) == 1


def test_an_event_that_always_crashes_does_not_block_every_start(h, monkeypatch) -> None:
    def crash(*args: Any) -> bool:
        raise Crash

    monkeypatch.setattr(OptOuts, "process", crash)
    for _ in range(3):
        with pytest.raises(Crash):
            h.deliver("evt-1", text="unsubscribe")
    h.restart()
    assert h.recovered["events"] == {"evt-1": "failed"}
    with h.op.db.read() as conn:
        assert repo.list_notifications(conn)[-1][1] == "evt-1"


KILLED_MID_SEND = """
import os, sys
from pathlib import Path
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.config import Settings
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part
from fieldline_operator.runtime import Operator

class DyingMail(SandboxMail):
    def send(self, message):
        super().send(message)
        os._exit(9)

home, registry = map(Path, sys.argv[1:])
op = Operator(Settings(home=home, registry_dir=registry), DyingMail(home / "sandbox-mail.jsonl"))
op.start()
op.start_session("run-1", {})
with op.db.transaction() as conn:
    contact = op.contacts.ensure(conn, "ana@acme.sim.test")
op.submit("run-1", OutboundRequest(
    ActionKind.SEND_MESSAGE, contact.contact_id, "reply:1", (Part.claim("dh-c1"),)))
op.outbox.dispatch_pending()
"""


def test_a_killed_process_leaves_one_message(make_harness, settings, registry_dir: Path) -> None:
    command = [sys.executable, "-c", KILLED_MID_SEND, str(settings.home), str(registry_dir)]
    assert subprocess.run(command, check=False, timeout=60).returncode == 9  # noqa: S603
    h = make_harness()
    assert list(h.recovered["outbox"].values()) == ["sent"]
    queue(h)
    h.op.outbox.dispatch_pending()
    assert len(h.mail.sent()) == 1
