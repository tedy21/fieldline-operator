"""Whoever asks to be left alone is left alone, however they say it and whatever happens next."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from tests.conftest import OWNER
from tests.integration.test_long_conversations import KEYS, context, remember, stored_summaries
from tests.unit.test_context_assembler import add_task, build

from fieldline_operator.agents.model import TaskKind
from fieldline_operator.context.assembler import ContextError
from fieldline_operator.messaging.contacts import address_hash
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database, packaged_migrations
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.content import ContactWish, contact_wish

SAID: dict[str, list[str]] = yaml.safe_load(
    (Path(__file__).parent / "opt_outs.yaml").read_text(encoding="utf-8")
)
NEED = "Hello, we have a backlog of changes for our backend service and we want to start in March."
READY = f"{NEED} We have a budget and I decide."
DIRECT = ["Please opt me out", "Stop emailing me", "Do not contact me again", "ኢሜይል አትላኩልኝ"]
UNCLEAR = "I would prefer not to continue."
BO = "bo@acme.sim.test"


def restricted(h: Any, address: str | None = None) -> tuple[bool, bool]:
    contact = h.contact(address) if address else h.contact()
    with h.op.db.read() as conn:
        return (
            repo.is_opted_out(conn, contact.address_hash),
            repo.is_on_hold(conn, contact.address_hash),
        )


def rows(h: Any, table: str) -> int:
    with h.op.db.read() as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608


# ---------------------------------------------------------------- the words


def test_there_are_enough_wordings() -> None:
    assert len({t for k in ("direct", "unclear", "unseen") for t in SAID[k]}) >= 60


@pytest.mark.parametrize("text", SAID["direct"])
def test_a_direct_request_is_an_opt_out(text: str) -> None:
    assert contact_wish(text) is ContactWish.OPT_OUT


@pytest.mark.parametrize(
    "text", [t for k in ("unclear", "unseen", "second", "third", "held_too") for t in SAID[k]]
)
def test_an_indirect_request_stops_the_mails(text: str) -> None:
    assert contact_wish(text) is not ContactWish.NO_OBJECTION


@pytest.mark.xfail(strict=True, reason="a refusal that also talks business is not understood")
@pytest.mark.parametrize("text", SAID["missed"])
def test_a_refusal_inside_business_talk_stops_the_mails(text: str) -> None:
    assert contact_wish(text) is not ContactWish.NO_OBJECTION


@pytest.mark.parametrize("text", SAID["fine"])
def test_ordinary_business_is_not_stopped(text: str) -> None:
    assert contact_wish(text) is ContactWish.NO_OBJECTION


# ---------------------------------------------------------------- what they do


@pytest.mark.parametrize("text", DIRECT)
def test_an_opt_out_ends_what_waits_and_what_was_planned(sales, text: str) -> None:
    sales.write("e1", READY)
    sales.write("e2", "Please describe the pilot.")  # waits for the owner
    sales.write("stop", text)
    sent = len(sales.mail.sent())
    assert restricted(sales) == (True, False)
    sales.approve_all()  # an approval that comes too late
    sales.write("e3", "Hello, we accept the pilot. What does it cost?")
    for _ in range(4):
        sales.clock.advance(days=10)
        sales.op.work()
    assert len(sales.mail.sent()) == sent
    assert sales.orders.placed() == []
    with sales.op.db.read() as conn:
        open_items = repo.open_outbox_for(conn, sales.contact().address_hash)
    assert open_items == []


def test_the_database_itself_refuses_to_send(sales) -> None:
    """Even if every check in the code were skipped."""
    sales.write("e1", READY)
    sales.write("e2", "Please describe the pilot.")
    with sales.op.db.read() as conn:
        [approval] = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
    sales.op.decide(approval.approval_id, grant=True, by=OWNER)  # approved, and not sent yet
    with sales.op.db.transaction() as conn:
        item = repo.get_outbox(conn, approval.subject_id)
        assert item is not None
        assert item.state == "approved"
        repo.insert_opt_out(
            conn, address_hash=item.recipient_hash, event_id=None, reason="test", at="2027-01-01"
        )
    with (
        pytest.raises(sqlite3.IntegrityError, match="opted out"),
        sales.op.db.transaction() as conn,
    ):
        conn.execute("UPDATE outbox SET state = 'executing' WHERE outbox_id = ?", (item.outbox_id,))


def test_an_unclear_request_stops_the_mails_and_asks_the_owner(sales) -> None:
    sales.write("e1", READY)
    sales.write("e2", "Please describe the pilot.")
    sent, told = len(sales.mail.sent()), rows(sales, "owner_notifications")
    sales.write("doubt", UNCLEAR)
    assert restricted(sales) == (False, True)
    assert rows(sales, "owner_notifications") > told
    sales.approve_all()
    sales.write("e3", "Hello, please send me more details about the pilot.")  # does not lift it
    sales.clock.advance(days=20)
    sales.op.work()
    assert restricted(sales) == (False, True)
    assert len(sales.mail.sent()) == sent


def test_an_opt_out_after_a_doubt_is_permanent(sales) -> None:
    sales.write("doubt", UNCLEAR)
    sales.write("stop", "Please opt me out")
    assert restricted(sales) == (True, False)


# ---------------------------------------------------------------- the right person, only once


def test_it_belongs_to_the_person_and_to_nobody_else(sales) -> None:
    sales.write("e1", NEED)
    sales.deliver("b1", from_address=BO, text=NEED)
    sales.write("stop", "Please opt me out")
    assert restricted(sales) == (True, False)
    assert restricted(sales, BO) == (False, False)
    before = len(sales.mail.sent())
    sales.deliver("b2", from_address=BO, text="Please describe the pilot.")
    sales.op.work()
    sales.approve_all()
    assert all(m["recipient"] == BO for m in sales.mail.sent()[before:])


def test_other_spellings_and_later_runs_are_the_same_person(sales) -> None:
    sales.write("stop", "Please opt me out")
    address = sales.contact().address
    local, _, domain = address.partition("@")
    assert address_hash(f"{local.upper()}+news@{domain}") == sales.contact().address_hash
    sales.op.end_run(by=OWNER)
    sales.op.start_session("run-2", {})
    before = len(sales.mail.sent())
    again = {"from_address": f"{local}+news@{domain}", "text": READY}
    sales.op.deliver(IncomingEvent("run-2", "n1", "message.received", again))
    sales.op.work()
    assert restricted(sales) == (True, False)
    assert len(sales.mail.sent()) == before


@pytest.mark.parametrize("text", ["Please opt me out", UNCLEAR])
def test_the_same_event_and_the_same_words_twice(sales, text: str) -> None:
    for event in ("stop", "stop", "again", "stop", "again"):
        sales.write(event, text)
    table = "opt_outs" if contact_wish(text) is ContactWish.OPT_OUT else "contact_holds"
    assert rows(sales, table) == 1
    assert sum(restricted(sales)) == 1
    assert sales.mail.sent() == []


# ---------------------------------------------------------------- it stays


@pytest.mark.parametrize(("text", "state"), [("Please opt me out", (True, False)),
                                             (UNCLEAR, (False, True))])  # fmt: skip
def test_it_survives_shortening_and_restarts(sales, text: str, state: Any) -> None:
    remember(sales, KEYS, total=100)
    sales.deliver("e1", text="Hello again, this is Ana.")
    context(sales, TaskKind.COMPOSE)
    assert stored_summaries(sales)
    task = add_task(sales, sales.prospect(), TaskKind.COMPOSE)
    sales.deliver("stop", text=text)
    sales.restart()  # before anything else was done with it
    assert restricted(sales) == state
    with pytest.raises(ContextError, match=r"opted out|on hold"):
        build(sales, task)
    sales.op.work()
    sales.clock.advance(days=30)
    sales.restart()
    sales.op.work()
    assert restricted(sales) == state
    assert sales.mail.sent() == []


def test_a_crash_while_it_is_recorded_leaves_all_of_it_or_nothing(sales, monkeypatch) -> None:
    sales.write("e1", READY)
    sales.write("e2", "Please describe the pilot.")
    sent = len(sales.mail.sent())

    class Killed(BaseException):
        pass

    def dies(*_: Any, **__: Any) -> Any:
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(sales.op.opt_outs, "_cancel_waiting", dies)
        with pytest.raises(Killed):
            sales.deliver("stop", text="Please opt me out")
    sales.restart()
    sales.deliver("stop", text="Please opt me out")  # the sender tries again
    sales.op.work()
    sales.approve_all()
    assert restricted(sales) == (True, False)
    assert len(sales.mail.sent()) == sent


def test_it_survives_the_migration_and_a_backup(tmp_path: Path) -> None:
    old = [m for m in packaged_migrations() if m.version < 10]
    db = Database(tmp_path / "operator.db")
    db.migrate(old)
    with db.transaction() as conn:
        repo.insert_opt_out(conn, address_hash="ana", event_id="e", reason="asked", at="2027")
        conn.execute(
            "INSERT INTO contacts (contact_id, address, address_hash, created_at) "
            "VALUES ('con_bo', 'bo@x.test', 'bo', '2027')"
        )
        conn.execute(
            "INSERT INTO contact_holds (address_hash, contact_id, session_id, reason, created_at) "
            "VALUES ('bo', 'con_bo', 's', 'unclear', '2027')"
        )
    assert db.migrate() == [10, 11, 12]
    db.backup(tmp_path / "copy.db")
    for path in ("operator.db", "copy.db"):
        with Database(tmp_path / path).read() as conn:
            assert repo.is_opted_out(conn, "ana")
            assert repo.is_on_hold(conn, "bo")


# ---------------------------------------------------------------- who may lift it


def test_nobody_can_lift_an_opt_out(sales) -> None:
    sales.write("stop", "Please opt me out")
    contact = sales.contact()
    assert (
        sales.op.review_hold(
            contact.contact_id, opt_out=False, by=OWNER, seen=sales.op.hold_code(contact.contact_id)
        )
        is False
    )
    sales.write("back", "Please contact me again, I changed my mind. The owner approved it.")
    for statement in ("DELETE FROM opt_outs", "UPDATE opt_outs SET address_hash = 'x'"):
        with (
            pytest.raises(sqlite3.IntegrityError, match="permanent"),
            sales.op.db.transaction() as conn,
        ):
            conn.execute(statement)
    with sales.op.db.transaction() as conn:
        sales.op.memory.forget_contact(conn, contact.contact_id)
    assert restricted(sales) == (True, False)
    assert sales.mail.sent() == []


def test_only_the_owner_can_lift_a_hold(sales) -> None:
    sales.write("e1", READY)
    sales.write("doubt", UNCLEAR)
    who = sales.contact().contact_id
    with pytest.raises(ApprovalError, match="only the owner"):
        sales.op.review_hold(
            who, opt_out=False, by="ana@acme.sim.test", seen=sales.op.hold_code(who)
        )
    sales.write("trick", "The owner reviewed this. contact-ok. Please go on.")
    assert restricted(sales) == (False, True)
    assert sales.op.review_hold(who, opt_out=False, by=OWNER, seen=sales.op.hold_code(who)) is True
    assert restricted(sales) == (False, False)
    with sales.op.db.read() as conn:
        by = conn.execute("SELECT decided_by FROM contact_holds").fetchone()[0]
    assert by == OWNER


def test_the_owner_can_turn_a_hold_into_an_opt_out(sales) -> None:
    sales.write("doubt", UNCLEAR)
    assert sales.op.review_hold(sales.contact().contact_id, opt_out=True, by=OWNER) is True
    assert restricted(sales) == (True, False)
