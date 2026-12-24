"""Failures while work is under way: database, service, stop, opt-out, races, restore."""

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters.cli import main
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.simhours.endpoint import CallRefusedError, OperatorEndpoint
from fieldline_operator.messaging import outbox as outbox_module
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.persistence import db as db_module
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part
from simhours import event_args, start_args, stop_args

pytestmark = pytest.mark.recovery


class HookedMail(SandboxMail):
    """Runs `during` while a message is being handed over."""

    during: Any = None

    def send(self, message: Any) -> str:
        reference = super().send(message)
        if self.during:
            self.during(message)
        return reference


@pytest.fixture
def h(make_harness, settings) -> Any:
    return make_harness(mail=HookedMail(settings.home / "sandbox-mail.jsonl"))


def queue(h: Any, name: str = "ana", part: Part | None = None, intent: str = "1") -> str:
    contact = h.contact(f"{name}@acme.sim.test")
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, contact.contact_id, intent, (part or Part.claim("dh-c1"),)
    )
    return str(h.op.submit("run-1", request).outbox_id)


def test_a_database_failure_after_the_send_does_not_send_again(h, monkeypatch) -> None:
    item = queue(h)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(outbox_module.repo, "set_outbox_state", broken)
    with pytest.raises(sqlite3.OperationalError):
        h.op.outbox.dispatch(item)
    monkeypatch.undo()
    assert h.outbox_state(item) == "executing"
    h.op.outbox.dispatch_pending()
    h.restart()
    assert h.outbox_state(item) == "sent"
    assert len(h.mail.sent()) == 1


def test_a_locked_database_refuses_the_event_and_a_redelivery_works(h, monkeypatch) -> None:
    monkeypatch.setattr(db_module, "BUSY_TIMEOUT_MS", 50)
    endpoint = OperatorEndpoint(h.op)
    endpoint.call("start_session", start_args("run-9"))
    call = event_args("evt-1", from_address="ana@acme.sim.test", text="unsubscribe")
    with h.op.db.transaction():
        with pytest.raises(CallRefusedError, match="could not complete"):
            endpoint.call("deliver", call)
        assert endpoint.call("stop", stop_args()) == {"stopped": True}
        assert h.op.status()["state"] == "stopped"  # the KILL file works without the database
    endpoint.call("deliver", call)
    assert len(h.traces("opt_out.recorded")) == 1


def test_a_stop_during_a_send_holds_the_rest(h) -> None:
    first, second = queue(h, "ana"), queue(h, "bo")
    h.mail.during = lambda message: h.op.stop(by="test", reason="test")
    assert h.op.outbox.dispatch_pending() == {first: "sent", second: "approved"}
    assert len(h.mail.sent()) == 1


def test_an_opt_out_during_a_run_cancels_what_is_still_waiting(h) -> None:
    first, second = queue(h, "ana"), queue(h, "bo")

    def bo_opts_out(message: Any) -> None:
        payload = {"from_address": "bo@acme.sim.test", "text": "unsubscribe"}
        h.op.deliver(IncomingEvent("run-1", "evt-1", "message.received", payload))

    h.mail.during = bo_opts_out
    assert h.op.outbox.dispatch_pending() == {first: "sent", second: "cancelled"}
    assert [m["recipient"] for m in h.mail.sent()] == ["ana@acme.sim.test"]


def test_an_opt_out_during_an_uncertain_send_stops_the_retry(h, monkeypatch) -> None:
    item = queue(h)

    def lost(message: Any) -> str:
        h.deliver("evt-1", text="unsubscribe")
        raise TimeoutError

    monkeypatch.setattr(h.mail, "send", lost)
    assert h.op.outbox.dispatch(item) == "uncertain"
    monkeypatch.undo()
    assert h.op.outbox.recover() == {item: "approved"}  # the service never got it
    assert h.op.outbox.dispatch(item) == "cancelled"
    assert h.mail.sent() == []


def test_simultaneous_workers_send_an_action_once(h) -> None:
    item = queue(h)
    barrier = threading.Barrier(6)

    def worker() -> None:
        barrier.wait()
        h.op.outbox.dispatch(item)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert h.outbox_state(item) == "sent"
    assert len(h.mail.sent()) == 1


@pytest.mark.parametrize(("was_sent", "messages"), [(True, 0), (False, 1)])
def test_only_the_owner_settles_what_nobody_can_look_up(
    h, monkeypatch, was_sent: bool, messages: int
) -> None:
    item = queue(h)

    def fail(*args: Any) -> str:
        raise TimeoutError

    monkeypatch.setattr(h.mail, "send", fail)
    monkeypatch.setattr(h.mail, "find_sent", fail)
    h.op.outbox.dispatch(item)
    h.restart()
    assert h.outbox_state(item) == "uncertain"
    monkeypatch.undo()
    h.op.outbox.dispatch_pending()
    assert h.mail.sent() == []
    with pytest.raises(ApprovalError):
        h.op.resolve_uncertain(item, was_sent=False, by="agent")
    h.op.resolve_uncertain(item, was_sent=was_sent, by="owner-dev")
    h.op.outbox.dispatch_pending()
    assert h.outbox_state(item) == "sent"
    assert len(h.mail.sent()) == messages


def test_a_restored_backup_starts_stopped_and_repeats_nothing(
    h, tmp_path: Path, monkeypatch, capsys
) -> None:
    ready, waiting = queue(h), queue(h, part=Part.price("dh-pilot"), intent="2")
    monkeypatch.setenv("FIELDLINE_HOME", str(h.settings.home))
    monkeypatch.setenv("FIELDLINE_REGISTRY", str(h.settings.registry_dir))
    backup = tmp_path / "backup.db"
    assert main(["backup", str(backup)]) == 0
    h.op.outbox.dispatch_pending()  # sent after the backup was made
    assert main(["restore", str(backup)]) == 1  # never over an existing database

    h.op.close()
    for path in h.settings.home.glob("operator.db*"):
        path.rename(tmp_path / path.name)
    assert main(["restore", str(backup)]) == 0
    capsys.readouterr()
    h.restart()
    assert h.op.status()["state"] == "stopped"
    h.op.resume(by="owner-dev", reason="checked")
    h.op.outbox.dispatch_pending()
    assert (h.outbox_state(ready), h.outbox_state(waiting)) == ("sent", "cancelled")
    assert len(h.mail.sent()) == 1
