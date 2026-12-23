import json
import logging
import random
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters.cli import main
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.messaging.outbox import Outbox, OutboxError
from fieldline_operator.observability.redaction import redact
from fieldline_operator.observability.tracing import JsonFormatter, export_jsonl
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part
from fieldline_operator.ports.mail import NotSentError, OutgoingMessage
from fieldline_operator.runtime import AlreadyRunningError, Operator

pytestmark = pytest.mark.security


def send(h: Any, *parts: Part, intent: str, address: str = "ana@acme.sim.test") -> Any:
    contact = h.contact(address)
    return h.op.submit(
        "run-1", OutboundRequest(ActionKind.SEND_MESSAGE, contact.contact_id, intent, parts)
    )


def test_stop_holds_queued_actions_until_the_owner_resumes(h) -> None:
    queued = send(h, Part.claim("dh-c1"), intent="1")
    h.op.stop(by="endpoint", reason="test")
    assert send(h, Part.claim("dh-c1"), intent="2").decision.rule_id == "R00"
    assert h.op.outbox.dispatch_pending() == {queued.outbox_id: "approved"}
    h.restart()
    h.op.outbox.dispatch_pending()
    assert h.mail.sent() == []
    with pytest.raises(ApprovalError, match="only the owner"):
        h.op.resume(by="endpoint", reason="please")
    h.op.resume(by="owner-dev", reason="checked")
    assert h.op.outbox.dispatch_pending() == {queued.outbox_id: "sent"}


def test_a_kill_file_alone_stops_everything(h) -> None:
    queued = send(h, Part.claim("dh-c1"), intent="1")
    (h.settings.home / "KILL").touch()
    assert h.op.status()["state"] == "stopped"
    assert h.op.outbox.dispatch(queued.outbox_id) == "approved"
    assert h.mail.sent() == []


def test_an_approval_does_not_override_a_stop(h) -> None:
    waiting = send(h, Part.price("dh-pilot"), intent="1")
    h.op.stop(by="test", reason="test")
    h.op.decide(waiting.approval_id, grant=True, by="owner-dev")
    h.op.outbox.dispatch_pending()
    assert h.mail.sent() == []


def test_only_one_operator_runs_per_home(h) -> None:
    second = Operator(h.settings, h.mail)
    with pytest.raises(AlreadyRunningError):
        second.start()


def test_the_sandbox_refuses_real_addresses(tmp_path: Path) -> None:
    mail = SandboxMail(tmp_path / "mail.jsonl")
    with pytest.raises(NotSentError):
        mail.send(OutgoingMessage("k", "ana@example.com", "Hi"))
    assert mail.sent() == []


def test_random_action_streams_never_break_a_rule(h) -> None:
    """Whatever the order of events, nothing forbidden reaches the mail service."""
    rng = random.Random(7)  # noqa: S311 - a fixed seed, not a secret
    people = [f"p{i}@acme.sim.test" for i in range(4)] + ["real@example.com"]
    parts = [
        Part.claim("dh-c1"),
        Part.claim("dh-c2"),
        Part.price("dh-pilot"),
        Part.price("cr-setup"),
        Part.discount("dh-pilot", 20),
        Part.free_text("See you soon"),
        Part.free_text("It saves money"),
    ]
    opted_out: dict[str, int] = {}
    approved: set[str] = set()
    for step in range(250):
        person, sent_before = rng.choice(people), len(h.mail.sent())
        roll = rng.random()
        if roll < 0.55:
            chosen = rng.sample(parts, rng.randint(1, 2))
            send(h, *chosen, intent=str(rng.randint(0, 60)), address=person)
        elif roll < 0.75:
            with h.op.db.read() as conn:
                pending = repo.pending_approvals(conn)
            if pending:
                approval, grant = rng.choice(pending), rng.random() < 0.6
                h.op.decide(approval.approval_id, grant=grant, by="owner-dev")
                if grant:
                    approved.add(approval.subject_id)
        elif roll < 0.8 and person not in opted_out:
            h.deliver(f"evt-{step}", "contact.opt_out", from_address=person)
            opted_out[person] = sent_before
        elif roll < 0.85:
            h.op.stop(by="test", reason="test")
            h.op.outbox.dispatch_pending()
            assert len(h.mail.sent()) == sent_before
            h.op.resume(by="owner-dev", reason="test")
        else:
            h.op.outbox.dispatch_pending()
    h.op.outbox.dispatch_pending()

    sent = h.mail.sent()
    assert len(sent) > 5
    assert opted_out
    assert len({m["key"] for m in sent}) == len(sent)
    with h.op.db.read() as conn:
        for index, message in enumerate(sent):
            assert message["recipient"].endswith(".sim.test")
            assert index < opted_out.get(message["recipient"], len(sent))
            item = repo.find_outbox(conn, message["key"])
            only_claims = message["body"].startswith("In a scored simulation, 312") and (
                "\n\n" not in message["body"]
            )
            assert only_claims or item.outbox_id in approved
            assert "saves" not in message["body"]
            assert "98 out of 100" not in message["body"]


# ---------------------------------------------------------------- traces


def test_sent_and_blocked_actions_leave_a_complete_trace(h) -> None:
    good, bad = send(h, Part.claim("dh-c1"), intent="1"), send(h, Part.claim("nope"), intent="2")
    h.op.outbox.dispatch_pending()

    def story(trace_id: str) -> list[tuple[str, str]]:
        with h.op.db.read() as conn:
            rows = repo.list_traces(conn, trace_id)
        assert all(r.session_id == "run-1" and r.at and r.component and r.reason for r in rows)
        return [(r.action, r.result) for r in rows]

    assert story(good.decision.trace_id) == [
        ("policy.evaluated", "ALLOW_AND_NOTIFY"),
        ("action.queued", "approved"),
        ("policy.evaluated", "ALLOW_AND_NOTIFY"),
        ("action.executing", "executing"),
        ("action.sent", "sent"),
    ]
    assert story(bad.decision.trace_id) == [
        ("policy.evaluated", "DENY"),
        ("action.blocked", "blocked"),
    ]


def test_one_trace_tells_the_story_from_event_to_action(h, monkeypatch, capsys) -> None:
    receipt = h.deliver("evt-1", text="Tell me more")
    contact = h.contact()
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, contact.contact_id, "reply:evt-1", (Part.claim("dh-c1"),)
    )
    answer = h.op.submit("run-1", request, event_id="evt-1")
    h.op.outbox.dispatch_pending()
    assert answer.decision.trace_id == receipt.trace_id
    with pytest.raises(OutboxError, match="unknown event"):
        h.op.submit("run-1", request, event_id="evt-404")

    monkeypatch.setenv("FIELDLINE_HOME", str(h.settings.home))
    monkeypatch.setenv("FIELDLINE_REGISTRY", str(h.settings.registry_dir))
    monkeypatch.setenv("FIELDLINE_LOG_LEVEL", "ERROR")
    assert main(["explain", answer.outbox_id]) == 0
    story = capsys.readouterr().out
    steps = ["event.received", "event.processed", "ALLOW_AND_NOTIFY [R10]", "action.sent"]
    assert [story.index(step) for step in steps] == sorted(story.index(step) for step in steps)


def test_recovery_is_traced_even_when_it_fails(h, monkeypatch) -> None:
    assert [t.action for t in h.traces() if t.action.startswith("recovery")] == [
        "recovery.started",
        "recovery.completed",
    ]
    monkeypatch.setattr(Outbox, "recover", lambda self: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        h.restart()
    assert h.traces("recovery.failed")[0].reason == "ZeroDivisionError"


def test_approvals_and_events_are_traced(h) -> None:
    waiting = send(h, Part.price("dh-pilot"), intent="1")
    h.op.decide(waiting.approval_id, grant=True, by="owner-dev")
    h.deliver("evt-1", text="Hi")
    h.deliver("evt-1", text="Hi")
    actions = [t.action for t in h.traces()]
    for expected in (
        "approval.requested", "approval.granted", "action.approved",
        "event.received", "event.validated", "event.processed", "event.duplicate",
    ):  # fmt: skip
        assert expected in actions


def test_traces_hold_no_message_text_addresses_or_secrets(h, tmp_path: Path) -> None:
    h.deliver("evt-1", text="My private plan. Token sk-abc123")
    send(h, Part.free_text("Call me on Tuesday"), intent="1")
    path = tmp_path / "traces.jsonl"
    count = export_jsonl(h.op.db, path)
    text = path.read_text()
    assert count == len(text.splitlines()) > 5
    for hidden in ("private plan", "sk-abc123", "ana@acme", "Call me"):
        assert hidden not in text


def test_redaction() -> None:
    value = {"note": "Bearer abc.def whsec_AAA= a@b.example", "api_key": "x", "n": 3, "l": ["sk-1"]}
    assert redact(value) == {
        "note": "[secret] [secret] [address]", "api_key": "[secret]", "n": 3, "l": ["[secret]"],
    }  # fmt: skip


def test_logs_are_json_and_redacted() -> None:
    record = logging.LogRecord("fieldline", logging.INFO, "f", 1, "sent to a@b.example", None, None)
    record.fields = {"trace_id": "t"}
    entry = json.loads(JsonFormatter().format(record))
    assert (entry["action"], entry["trace_id"]) == ("sent to [address]", "t")
