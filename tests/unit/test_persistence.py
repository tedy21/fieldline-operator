import sqlite3
import threading
from pathlib import Path

import pytest

from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import (
    Database,
    Migration,
    MigrationError,
    packaged_migrations,
)
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part


def test_migrations_create_every_table_once(tmp_path: Path) -> None:
    db = Database(tmp_path / "new" / "operator.db")
    assert db.migrate() == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    assert db.migrate() == []
    with db.read() as conn:
        names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert {
        "sessions", "inbox", "contacts", "registry_entries", "registry_changes", "approvals",
        "opt_outs", "outbox", "traces", "model_calls", "contact_holds",
        "memory_entries", "system_state",
        "prospects", "tasks", "handoffs", "task_contexts", "schedule", "prospect_actions",
        "runs", "first_answers", "webhook_ids", "market_cases", "market_actions", "market_facts",
    } <= names  # fmt: skip


def test_a_failing_migration_leaves_nothing_behind(tmp_path: Path) -> None:
    db = Database(tmp_path / "operator.db")
    good = Migration(1, "0001.sql", "CREATE TABLE a (x);")
    bad = Migration(2, "0002.sql", "CREATE TABLE b (x); CREATE TABLE a (x);")
    with pytest.raises(MigrationError, match=r"0002\.sql failed"):
        db.migrate([good, bad])
    with db.read() as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'b'").fetchone() is None
        assert [r[0] for r in conn.execute("SELECT version FROM schema_migrations")] == [1]


def test_changed_or_newer_migrations_are_refused(tmp_path: Path) -> None:
    db = Database(tmp_path / "operator.db")
    db.migrate([Migration(1, "0001.sql", "CREATE TABLE a (x);")])
    with pytest.raises(MigrationError, match="changed after it was applied"):
        db.migrate([Migration(1, "0001.sql", "CREATE TABLE a (y);")])
    with pytest.raises(MigrationError, match="newer than the code"):
        db.migrate([])


def test_a_transaction_commits_all_or_nothing(h) -> None:
    def fail_half_way() -> None:
        with h.op.db.transaction() as conn:
            repo.insert_session(conn, "half", "now")
            raise RuntimeError

    with pytest.raises(RuntimeError):
        fail_half_way()
    with h.op.db.read() as conn:
        assert not repo.session_exists(conn, "half")


def test_reads_cannot_write(h) -> None:
    with h.op.db.read() as conn, pytest.raises(sqlite3.OperationalError):
        repo.insert_session(conn, "x", "now")


def test_state_survives_a_restart(h) -> None:
    contact = h.contact()
    order = OutboundRequest(
        ActionKind.PILOT_ORDER, contact.contact_id, "o1", (), "delivery-harness"
    )
    waiting = h.op.submit("run-1", order)
    h.deliver("evt-1", text="Hello, tell me more")
    h.deliver("evt-2", "contact.opt_out", from_address="bo@beta.sim.test")
    before = h.traces()
    h.restart()
    assert h.traces()[: len(before)] == before
    assert h.outbox_state(waiting.outbox_id) == "pending"
    assert h.deliver("evt-1", text="Hello, tell me more").duplicate
    bo = h.contact("bo@beta.sim.test")
    with h.op.db.read() as conn:
        assert repo.is_opted_out(conn, bo.address_hash)
        assert len(repo.pending_approvals(conn)) == 1
        assert [
            m.content for m in repo.current_memory(conn, "contact", contact.contact_id, "")
        ] == ["Hello, tell me more"]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM opt_outs",
        "UPDATE opt_outs SET address_hash = 'x'",
        "DELETE FROM traces",
        "UPDATE traces SET result = 'x'",
    ],
)
def test_opt_outs_and_traces_cannot_be_rewritten(h, sql: str) -> None:
    h.deliver("evt-1", text="unsubscribe")
    with pytest.raises(sqlite3.IntegrityError), h.op.db.transaction() as conn:
        conn.execute(sql)


def test_the_database_itself_refuses_unsafe_sends(h) -> None:
    """The guards hold even if code above them forgets to ask the policy engine."""
    contact = h.contact()

    def queued(intent: str, part: Part) -> str:
        request = OutboundRequest(ActionKind.SEND_MESSAGE, contact.contact_id, intent, (part,))
        return h.op.submit("run-1", request).outbox_id

    ready, waiting = queued("a", Part.claim("dh-c1")), queued("b", Part.price("dh-pilot"))

    def force(outbox_id: str, first: str = "") -> None:
        with h.op.db.transaction() as conn:
            if first:
                conn.execute(first)
            repo.claim_outbox(conn, outbox_id, "now")

    with pytest.raises(sqlite3.IntegrityError, match="only an approved action"):
        force(waiting)
    with pytest.raises(sqlite3.IntegrityError, match="approval missing"):
        force(waiting, "UPDATE outbox SET state = 'approved'")
    with pytest.raises(sqlite3.IntegrityError, match="stopped"):
        force(ready, "UPDATE system_state SET stopped = 1")
    with pytest.raises(sqlite3.IntegrityError, match="opted out"):
        force(ready, "INSERT INTO opt_outs SELECT address_hash, 'e', 'r', 'now' FROM contacts")
    with pytest.raises(sqlite3.IntegrityError, match="on hold"):
        force(
            ready,
            "INSERT INTO contact_holds (address_hash, contact_id, session_id, reason, created_at) "
            "SELECT address_hash, contact_id, 'run-1', 'r', 'now' FROM contacts",
        )
    force(ready)


def test_simultaneous_copies_of_one_event_are_processed_once(h) -> None:
    event = IncomingEvent(
        "run-1", "evt-1", "message.received", {"from_address": "a@b.sim.test", "text": "Hi"}
    )
    receipts = []
    threads = [
        threading.Thread(target=lambda: receipts.append(h.op.deliver(event))) for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [r.status for r in receipts] == ["processed"] * 8
    assert sum(not r.duplicate for r in receipts) == 1
    assert len(h.traces("event.processed")) == 1


def test_a_p1_database_with_data_upgrades_in_place(tmp_path: Path) -> None:
    db = Database(tmp_path / "operator.db")
    first, *later = packaged_migrations()
    assert db.migrate([first]) == [1]
    with db.transaction() as conn:
        conn.execute("INSERT INTO sessions VALUES ('run-1', 'now')")
        conn.execute("INSERT INTO opt_outs VALUES ('hash', NULL, 'asked', 'now')")
    assert db.migrate() == [m.version for m in later]
    with db.read() as conn:
        assert conn.execute("SELECT session_id FROM sessions").fetchone()[0] == "run-1"
        assert conn.execute("SELECT COUNT(*) FROM opt_outs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM prospects").fetchone()[0] == 0


def test_older_messages_get_their_time_and_session_only_if_both_are_certain(tmp_path: Path) -> None:
    db = Database(tmp_path / "operator.db")
    migrations = packaged_migrations()
    db.migrate(migrations[:6])
    with db.transaction() as conn:
        conn.execute("INSERT INTO contacts (contact_id, address, address_hash, created_at) "
                     "VALUES ('ana', 'a@b.sim.test', 'hash', 'now')")  # fmt: skip
        for session, event in (("run-1", "once"), ("run-1", "twice"), ("run-2", "twice")):
            conn.execute("INSERT OR IGNORE INTO sessions VALUES (?, 'now')", (session,))
            conn.execute(
                "INSERT INTO inbox (session_id, event_id, type, payload_sha256, occurred_at, "
                "received_at, trace_id, status, contact_id) "
                "VALUES (?, ?, 't', 's', 'said', 'now', 't', 'processed', 'ana')",
                (session, event),
            )
        for event in ("once", "twice"):
            conn.execute(
                "INSERT INTO memory_entries (entry_id, scope, subject_id, source_kind, "
                "source_ref, trusted, content, created_at) "
                "VALUES (?, 'contact', 'ana', 'prospect', ?, 0, 'text', 'now')",
                (event, event),
            )
    assert db.migrate() == [7, 8, 9, 10, 11, 12]
    with db.read() as conn:
        rows = conn.execute("SELECT entry_id, said_at, said_in FROM memory_entries").fetchall()
    assert [tuple(r) for r in rows] == [("once", "said", "run-1"), ("twice", None, None)]
