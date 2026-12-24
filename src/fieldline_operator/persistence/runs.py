"""Queries for runs, first answers and webhook ids."""

import sqlite3
from dataclasses import dataclass

from fieldline_operator.persistence.records import OutboxItem, Record

Conn = sqlite3.Connection


@dataclass(frozen=True)
class Run(Record):
    session_id: str
    state: str
    client_name: str
    goal_json: str
    details_json: str
    virtual_now: str
    deadline_at: str | None
    world_expires_at: str


def insert_run(conn: Conn, run: Run) -> None:
    conn.execute(
        "INSERT INTO runs (session_id, state, client_name, goal_json, details_json, virtual_now, "
        "deadline_at, world_expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run.session_id,
            run.state,
            run.client_name,
            run.goal_json,
            run.details_json,
            run.virtual_now,
            run.deadline_at,
            run.world_expires_at,
        ),
    )


def latest_run(conn: Conn) -> Run | None:
    row = conn.execute("SELECT * FROM runs ORDER BY seq DESC LIMIT 1").fetchone()
    return Run.from_row(row) if row else None


def open_run(conn: Conn) -> Run | None:
    row = conn.execute("SELECT * FROM runs WHERE state = 'open'").fetchone()
    return Run.from_row(row) if row else None


def is_closed(conn: Conn, session_id: str) -> bool:
    """False too for a session that was never a run."""
    row = conn.execute(
        "SELECT 1 FROM runs WHERE session_id = ? AND state <> 'open'", (session_id,)
    ).fetchone()
    return row is not None


def advance_run(conn: Conn, session_id: str, virtual_now: str) -> None:
    """Simulated time never goes back within a run."""
    conn.execute(
        "UPDATE runs SET virtual_now = ? WHERE session_id = ? AND virtual_now < ?",
        (virtual_now, session_id, virtual_now),
    )


def close_run(conn: Conn, session_id: str, state: str, reason: str) -> None:
    conn.execute(
        "UPDATE runs SET state = ?, closed_reason = ? WHERE session_id = ? AND state = 'open'",
        (state, reason, session_id),
    )


def unfinished_actions(conn: Conn, session_id: str) -> list[OutboxItem]:
    rows = conn.execute(
        "SELECT * FROM outbox WHERE session_id = ? "
        "AND state IN ('pending', 'approved', 'executing', 'uncertain') ORDER BY seq",
        (session_id,),
    )
    return [OutboxItem.from_row(r) for r in rows]


def cancelled_actions(conn: Conn, session_id: str, reason: str) -> list[str]:
    rows = conn.execute(
        "SELECT outbox_id FROM outbox "
        "WHERE session_id = ? AND state = 'cancelled' AND last_reason = ?",
        (session_id, reason),
    )
    return [str(r[0]) for r in rows]


def unresolved_actions(conn: Conn) -> list[OutboxItem]:
    """Handed over, in any run, and nobody knows yet what became of them."""
    rows = conn.execute(
        "SELECT * FROM outbox WHERE state IN ('executing', 'uncertain') ORDER BY seq"
    )
    return [OutboxItem.from_row(r) for r in rows]


# ---------------------------------------------------------------- first answers


def first_answer(conn: Conn, tool: str, session_id: str, call_id: str) -> tuple[str, str] | None:
    """(hash of the request, the answer)."""
    row = conn.execute(
        "SELECT request_sha256, answer_json FROM first_answers "
        "WHERE tool = ? AND session_id = ? AND call_id = ?",
        (tool, session_id, call_id),
    ).fetchone()
    return (row[0], row[1]) if row else None


def insert_answer(
    conn: Conn, tool: str, session_id: str, call_id: str, request_sha256: str, answer: str, at: str
) -> None:
    conn.execute(
        "INSERT INTO first_answers VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (tool, session_id, call_id, request_sha256, answer, at),
    )


# ---------------------------------------------------------------- webhook ids


def claim_webhook(conn: Conn, webhook_id: str, call_sha256: str, now: int, keep_s: int) -> bool:
    """False if this id already came with another call. Old ids fail the timestamp check anyway."""
    conn.execute("DELETE FROM webhook_ids WHERE received_at < ?", (now - keep_s,))
    conn.execute(
        "INSERT INTO webhook_ids VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
        (webhook_id, call_sha256, now),
    )
    row = conn.execute(
        "SELECT call_sha256 FROM webhook_ids WHERE webhook_id = ?", (webhook_id,)
    ).fetchone()
    return bool(row[0] == call_sha256)


def memory_version(conn: Conn) -> str:
    """Changes with every entry written, replaced or forgotten."""
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0), COUNT(superseded_by), COUNT(forgotten_at) "
        "FROM memory_entries"
    ).fetchone()
    return ".".join(str(n) for n in row)
