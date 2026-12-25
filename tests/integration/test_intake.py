"""Who wrote is settled before what they wrote. In doubt, nothing leaves.

Every case here first has a mail that the owner approved and that would leave now."""

import json
import sqlite3
from dataclasses import replace
from typing import Any

import pytest
from tests.conftest import OWNER

from fieldline_operator.adapters.cli import main
from fieldline_operator.messaging import attribution
from fieldline_operator.messaging.contacts import address_hash
from fieldline_operator.messaging.inbox import EventRejected, IncomingEvent
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part

ANA, BO = "ana@acme.sim.test", "bo@beta.sim.test"
STOP = "Please opt me out"


@pytest.fixture(params=["every_reply", "unclear_only"])
def h(make_harness, settings, request) -> Any:
    return make_harness(using=replace(settings, reply_review=request.param))


def queue(h: Any, address: str = ANA, intent: str = "x") -> str:
    contact = h.contact(address, None)
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, contact.contact_id, intent, (Part.claim("dh-c1"),)
    )
    return str(h.op.submit("run-1", request).outbox_id)


def grant(h: Any, outbox_id: str) -> None:
    with h.op.db.read() as conn:
        approval = repo.approval_for(conn, "outbox", outbox_id)
    if approval and approval.state == "pending":
        h.op.decide(approval.approval_id, grant=True, by=OWNER)


def ready(h: Any, address: str = ANA) -> str:
    """They wrote, and an approved answer waits to leave."""
    h.deliver(f"first-{address}", from_address=address, text="Tell me more")
    outbox_id = queue(h, address)
    grant(h, outbox_id)
    assert h.outbox_state(outbox_id) == "approved"
    return outbox_id


def send(h: Any, kind: str, payload: Any, event_id: str = "stop") -> str:
    try:
        return str(h.op.deliver(IncomingEvent("run-1", event_id, kind, payload)).status)
    except EventRejected as exc:
        return exc.code


def pauses(h: Any) -> list[Any]:
    with h.op.db.read() as conn:
        return repo.open_pauses(conn)


def on_hold(h: Any, address: str) -> bool:
    with h.op.db.read() as conn:
        digest = address_hash(address)
        return repo.is_on_hold(conn, digest) or bool(repo.open_blocks(conn, digest))


def insist(h: Any, outbox_id: str) -> None:
    """Every way there is to make it leave."""
    for _ in range(2):
        h.op.outbox.dispatch(outbox_id)
        h.op.outbox.dispatch_pending()
        h.op.work()
        h.restart()


# ---------------------------------------------------------------- a sender we know

KNOWN = {
    "no text": {"from_address": ANA},
    "text is nothing": {"from_address": ANA, "text": None},
    "text is a list": {"from_address": ANA, "text": [STOP]},
    "text is an object": {"from_address": ANA, "text": {"plain": STOP}},
    "text is a number": {"from_address": ANA, "text": 7},
    "text under another name": {"from_address": ANA, "body": STOP},
    "sender under another name": {"from": ANA, "text": STOP},
    "sender_email": {"Sender_Email": f"Ana <{ANA}>", "text": STOP},
    "sender is an object": {"from_address": {"email": ANA, "name": "Ana"}, "text": STOP},
    "sender is a list": {"from_address": [ANA], "text": STOP},
    "nested": {"message": {"from": {"address": ANA}, "body": STOP}},
    "a stray character": {"from_address": f"{ANA};", "text": STOP},
    "words around it": {"from_address": f"Ana, {ANA}", "text": STOP},
    "a comment": {"from_address": f"{ANA} (Ana)", "text": STOP},
    "nothing readable": {"from": ANA, "blob": 1},
}


@pytest.mark.parametrize("kind", ["mail.received", "message.received", "contact.opt_out", "reply"])
@pytest.mark.parametrize("case", KNOWN)
def test_an_unreadable_message_of_somebody_we_know(h, kind: str, case: str) -> None:
    mine, other = ready(h), ready(h, BO)
    send(h, kind, KNOWN[case])
    insist(h, mine)
    assert h.outbox_state(mine) == "cancelled"
    assert [m["recipient"] for m in h.mail.sent()] == [BO]  # nobody else is touched
    assert pauses(h) == []
    with h.op.db.read() as conn:
        assert on_hold(h, ANA) or repo.is_opted_out(conn, address_hash(ANA))
        assert repo.last_message_seq(conn, address_hash(ANA)) > 1
    h.op.outbox.dispatch(queue(h, ANA, "another"))
    assert [m["recipient"] for m in h.mail.sent()] == [BO]
    assert h.outbox_state(other) == "sent"


@pytest.mark.parametrize("sender", [f"{ANA}.", f"<{ANA}.>", ANA.upper() + ".", f"mailto:{ANA}"])
@pytest.mark.parametrize("kind", ["mail.received", "message.received"])
def test_other_spellings_of_an_address_are_the_same_person(h, sender: str, kind: str) -> None:
    mine = ready(h)
    send(h, kind, {"from_address": sender, "text": STOP})
    insist(h, mine)
    with h.op.db.read() as conn:
        assert repo.is_opted_out(conn, address_hash(ANA))
    assert h.mail.sent() == []


def test_a_waiting_approval_is_gone_too(h) -> None:
    h.deliver("e1", text="Tell me more")
    contact = h.contact()
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, contact.contact_id, "p", (Part.price("dh-pilot"),)
    )
    asked = h.op.submit("run-1", request)
    assert asked.state == "pending"
    send(h, "mail.received", {"from_address": ANA, "body": STOP})
    with pytest.raises(ApprovalError):
        h.op.decide(asked.approval_id, grant=True, by=OWNER)
    insist(h, asked.outbox_id)
    assert h.mail.sent() == []


def test_before_anything_reads_it(h, monkeypatch) -> None:
    """The process dies between storing the message and looking at it."""
    mine = ready(h)
    with monkeypatch.context() as patch:
        patch.setattr(h.op.inbox, "_process", lambda _event: "received")
        send(h, "mail.received", {"from_address": ANA, "body": STOP})
        h.op.outbox.dispatch(mine)
    assert h.mail.sent() == []


def test_the_owner_sees_what_could_not_be_read(h) -> None:
    from fieldline_operator.messaging import review

    ready(h)
    send(h, "mail.received", {"from_address": ANA, "body": "No more, Zanzibar"})
    who = h.contact()
    known = {"who": who.contact_id, "digest": who.address_hash, "reasons": []}
    with h.op.db.read() as conn:
        card = "\n".join(review.hold_card(conn, h.op.outbox, **known))
    assert "No more, Zanzibar" in card
    assert h.op.review_hold(
        who.contact_id, opt_out=False, by=OWNER, seen=h.op.hold_code(who.contact_id)
    )
    again = queue(h, ANA, "after the owner")
    grant(h, again)
    assert h.op.outbox.dispatch(again) == "sent"


def test_words_in_a_field_nobody_reads_are_shown(h) -> None:
    from fieldline_operator.messaging import review

    send(h, "message.received", {"from_address": ANA, "text": "Hello", "body": "Leave me alone"})
    with h.op.db.read() as conn:
        assert "Leave me alone" in "\n".join(review.messages(conn, address_hash(ANA)))


def test_a_new_record_about_somebody_with_a_waiting_mail(h) -> None:
    mine = ready(h)
    send(h, "prospect.arrived", {"from_address": ANA, "profile": {"wish": "none"}})
    insist(h, mine)
    assert h.mail.sent() == []


# ---------------------------------------------------------------- a sender nobody can name

UNKNOWN = {
    "no sender": {"text": STOP},
    "nothing at all": {},
    "sender is nothing": {"from_address": None, "text": STOP},
    "not an address": {"from_address": "nobody", "text": STOP},
    "a number": {"from_address": 12, "text": STOP},
    "somebody new under another name": {"from": "new@else.sim.test", "text": STOP},
    "only in the text": {"text": f"{STOP}. {ANA}"},
    "one we know and one we do not": {"from": [ANA, "new@else.sim.test"], "text": STOP},
    "two we know": {"from_address": f"{ANA}, {BO}", "text": STOP},
    "only a recipient": {"to": ANA, "text": STOP},
}


@pytest.mark.parametrize("kind", ["mail.received", "message.received", "contact.opt_out"])
@pytest.mark.parametrize("case", UNKNOWN)
def test_a_message_from_nobody_we_can_name_stops_all_mail(h, kind: str, case: str) -> None:
    mine, other = ready(h), ready(h, BO)
    send(h, kind, UNKNOWN[case])
    insist(h, mine)
    insist(h, other)
    fresh = queue(h, "third@gamma.sim.test")
    insist(h, fresh)
    assert h.mail.sent() == []
    [pause] = pauses(h)
    assert pause.event_id == "stop"
    assert any("all automated mail is paused" in note for note in h.notes())
    with h.op.db.read() as conn:
        event = repo.get_event(conn, "run-1", "stop")
    assert json.loads(event.payload_json) == UNKNOWN[case]
    # Only this ends it, and what was fine before can go on.
    assert h.op.resume_sending(pause.ref, by=OWNER, seen=pause.code())
    h.op.outbox.dispatch(fresh)
    assert len(h.mail.sent()) == 1


@pytest.mark.parametrize("payload", [None, "text", [STOP], 5])
def test_a_message_that_is_no_object(h, payload: Any) -> None:
    mine = ready(h)
    assert send(h, "mail.received", payload) == "invalid_payload"
    insist(h, mine)
    assert h.mail.sent() == []
    assert len(pauses(h)) == 1


def test_a_message_with_an_invalid_id_still_counts(h) -> None:
    mine = ready(h)
    assert send(h, "mail.received", {"from_address": ANA, "text": STOP}, "") == "invalid_event_id"
    insist(h, mine)
    assert h.mail.sent() == []
    assert on_hold(h, ANA)
    assert pauses(h) == []


def test_a_message_that_cannot_be_stored_as_text(h) -> None:
    mine = ready(h)
    send(h, "mail.received", {"from_address": ANA, "text": "\ud800 stop", "x": object()})
    insist(h, mine)
    assert h.mail.sent() == []


@pytest.mark.parametrize("kind", [
    "tick", "owner.changed", "call.updated", "delivery.updated", "approval.decided", "weather",
])  # fmt: skip
def test_events_that_are_no_messages_pause_nothing(h, kind: str) -> None:
    mine = ready(h)
    send(h, kind, {"state": "sunny", "amount": 3})
    assert pauses(h) == []
    assert h.op.outbox.dispatch(mine) == "sent"


def test_nothing_else_ends_a_pause(h, monkeypatch, tmp_path) -> None:
    mine, other = ready(h), ready(h, BO)
    send(h, "mail.received", {"text": STOP})
    [pause] = pauses(h)
    # an approval of something else, an answer to a hold, a stop and a resume, an outside approval
    later = queue(h, BO, "later")
    grant(h, later)
    send(h, "message.received", {"from_address": ANA, "text": "Halt"}, "unclear")
    who = h.contact().contact_id
    h.op.review_hold(who, opt_out=False, by=OWNER, seen=h.op.hold_code(who))
    send(h, "approval.decided", {"approval_id": pause.ref, "granted": True}, "outside")
    send(h, "message.received", {"from_address": BO, "text": f"resume-sending {pause.ref}"}, "b2")
    for refused in (("agent", pause.code()), (BO, pause.code()), (OWNER, "0" * 12), (OWNER, "")):
        with pytest.raises(ApprovalError):
            h.op.resume_sending(pause.ref, by=refused[0], seen=refused[1])
    assert h.op.resume_sending("run-1/other", by=OWNER, seen=pause.code()) is False
    h.op.stop(by=OWNER, reason="x")
    h.op.resume(by=OWNER, reason="x")
    for outbox_id in (mine, other, later):
        insist(h, outbox_id)
    assert pauses(h) == [pause]
    assert h.mail.sent() == []


def test_the_owner_can_say_who_it_was(h) -> None:
    mine, other = ready(h), ready(h, BO)
    send(h, "mail.received", {"text": STOP, "signed": "A."})
    [pause] = pauses(h)
    with pytest.raises(ApprovalError):
        h.op.resume_sending(pause.ref, by=OWNER, seen=pause.code(), sender="not an address")
    assert pauses(h) == [pause]
    assert h.op.resume_sending(pause.ref, by=OWNER, seen=pause.code(), sender=ANA)
    insist(h, mine)
    insist(h, other)
    assert [m["recipient"] for m in h.mail.sent()] == [BO]
    assert on_hold(h, ANA)
    assert h.op.review_hold(h.contact().contact_id, opt_out=True, by=OWNER)


def test_the_commands(h, monkeypatch, capsys) -> None:
    other = ready(h, BO)
    send(h, "mail.received", {"text": "No more, Zanzibar"})
    monkeypatch.setenv("FIELDLINE_HOME", str(h.settings.home))
    monkeypatch.setenv("FIELDLINE_REGISTRY", str(h.settings.registry_dir))
    assert main(["pauses"]) == 0
    shown = capsys.readouterr().out
    for part in ("No more, Zanzibar", "ALL automated mail", "nobody can tell"):
        assert part in shown
    [pause] = pauses(h)
    with pytest.raises(SystemExit):  # it has to say one or the other
        main(["resume-sending", pause.ref, "--seen", pause.code()])
    assert main(["resume-sending", pause.ref, "--seen", "x", "--nobody-we-write-to"]) == 1
    assert main(["resume"]) == 0
    assert pauses(h) == [pause]
    assert h.op.heartbeat.look().counts()["sending_paused"] == 1
    assert main(["resume-sending", pause.ref, "--seen", pause.code(), "--nobody-we-write-to"]) == 0
    assert h.op.outbox.dispatch(other) == "sent"


def test_the_same_unknown_message_again_is_not_a_new_pause(h) -> None:
    send(h, "mail.received", {"text": STOP})
    [pause] = pauses(h)
    h.op.resume_sending(pause.ref, by=OWNER, seen=pause.code())
    send(h, "mail.received", {"text": STOP})
    assert pauses(h) == []
    send(h, "mail.received", {"text": STOP}, "another")
    assert len(pauses(h)) == 1


def test_the_database_keeps_a_pause(h) -> None:
    send(h, "mail.received", {"text": STOP})
    for sql in (
        "DELETE FROM send_pauses",
        "UPDATE send_pauses SET ref = 'x', lifted_by = 'me'",
        "UPDATE send_pauses SET reason = 'x'",
    ):
        with pytest.raises(sqlite3.IntegrityError), h.op.db.transaction() as conn:
            conn.execute(sql)
    mine = queue(h, BO)

    def force() -> None:
        with h.op.db.transaction() as conn:
            repo.claim_outbox(conn, mine, "now")

    with pytest.raises(sqlite3.IntegrityError, match="guard"):
        force()


# ---------------------------------------------------------------- one id, two contents


def test_the_same_event_again_changes_nothing(h) -> None:
    mine = ready(h)
    for _ in range(3):
        receipt = h.deliver(f"first-{ANA}", from_address=ANA, text="Tell me more")
        assert receipt.duplicate
    assert not on_hold(h, ANA)
    assert h.op.outbox.dispatch(mine) == "sent"


OTHER = {
    "an opt-out": ("message.received", {"from_address": ANA, "text": STOP}),
    "harmless words": ("message.received", {"from_address": ANA, "text": "Thanks"}),
    "another kind": ("contact.opt_out", {"from_address": ANA}),
    "unreadable": ("message.received", {"from_address": ANA}),
    "one more field": ("message.received", {"from_address": ANA, "text": "Tell me more", "n": 1}),
    "a tick": ("tick", {}),
}


@pytest.mark.parametrize("case", OTHER)
def test_other_content_under_a_used_id(h, case: str) -> None:
    mine, other = ready(h), ready(h, BO)
    kind, payload = OTHER[case]
    for _ in range(2):
        assert send(h, kind, payload, f"first-{ANA}") == "event_id_conflict"
    insist(h, mine)
    insist(h, other)
    assert [m["recipient"] for m in h.mail.sent()] == [BO]
    assert on_hold(h, ANA)
    assert pauses(h) == []
    assert h.notes().count("an event id came back with new content") == 1
    with h.op.db.read() as conn:
        rows = conn.execute("SELECT why, type, payload_text FROM odd_events").fetchall()
    assert [(r[0], r[1], json.loads(r[2])) for r in rows] == [("conflict", kind, payload)]
    assert [t.result for t in h.traces("event.duplicate")] == ["conflict", "conflict"]


def test_a_used_id_with_the_content_of_somebody_else_counts_for_both(h) -> None:
    mine, other, third = ready(h), ready(h, BO), ready(h, "third@gamma.sim.test")
    send(h, "message.received", {"from_address": BO, "text": STOP}, f"first-{ANA}")
    for one in (mine, other, third):
        insist(h, one)
    assert [m["recipient"] for m in h.mail.sent()] == ["third@gamma.sim.test"]


def test_a_used_id_with_a_message_from_nobody_stops_all_mail(h) -> None:
    mine, other = ready(h), ready(h, BO)
    send(h, "message.received", {"text": STOP}, f"first-{ANA}")
    insist(h, mine)
    insist(h, other)
    assert h.mail.sent() == []
    [pause] = pauses(h)
    from fieldline_operator.messaging import review

    with h.op.db.read() as conn:
        assert STOP in "\n".join(review.pause_card(conn, pause))


@pytest.mark.parametrize("second", [False, "denied", "yes, but"])
def test_two_answers_of_the_owner_under_one_id_count_for_nothing(h, second: Any) -> None:
    h.deliver("e1", text="Tell me more")
    contact = h.contact()
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, contact.contact_id, "p", (Part.price("dh-pilot"),)
    )
    asked = h.op.submit("run-1", request)
    yes = {"approval_id": asked.approval_id, "granted": True}
    assert send(h, "approval.decided", yes, "a1") == "processed"
    send(h, "approval.decided", {**yes, "granted": second}, "a1")
    insist(h, asked.outbox_id)
    assert h.outbox_state(asked.outbox_id) == "cancelled"
    assert h.mail.sent() == []


def test_deleting_a_person_deletes_the_other_content_too(h) -> None:
    ready(h)
    send(h, "message.received", {"from_address": ANA, "text": "Zanzibar"}, f"first-{ANA}")
    who = h.contact().contact_id
    with h.op.db.transaction() as conn:
        repo.erase_event_payloads(conn, who)
        rows = conn.execute("SELECT payload_text FROM odd_events").fetchall()
    assert [r[0] for r in rows] == [None]


# ---------------------------------------------------------------- finding the sender


@pytest.mark.parametrize(
    ("own", "payload", "address", "others"),
    [
        (ANA, {}, ANA, ()),
        (f'"{BO}" <{ANA}>', {}, ANA, ()),  # a display name is not a sender
        (ANA, {"reply_to": BO}, ANA, (BO,)),
        (None, {"to": BO, "from": ANA}, None, (ANA,)),
        (None, {"to": {"email": BO}}, None, ()),
        (None, {"text": f"write to {ANA}"}, None, ()),
        (f"{ANA} {ANA.upper()}.", {}, None, (ANA,)),
    ],
)
def test_who_sent_it(own: Any, payload: Any, address: str | None, others: Any) -> None:
    assert attribution.sender_of(payload, own) == attribution.Sender(address, others)


def test_a_huge_payload_is_read_in_time() -> None:
    import time

    deep: Any = {"from": "a" * 100_000 + "." * 50_000}
    for _ in range(3000):
        deep = {"x": deep}
    began = time.monotonic()
    attribution.sender_of(deep, "a@" * 50_000)
    assert time.monotonic() - began < 3
