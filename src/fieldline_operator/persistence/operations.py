"""Queries for the heartbeat, pilots and forecasts."""

import sqlite3
from dataclasses import dataclass

from fieldline_operator.persistence.records import Record

Conn = sqlite3.Connection

# Each list names what is waiting, never whom it is about.
_LOOK = {
    "pending_events": "SELECT session_id || '/' || event_id FROM inbox WHERE status = 'received'",
    "failed_events": "SELECT session_id || '/' || event_id FROM inbox WHERE status = 'failed'",
    "open_tasks": "SELECT task_id FROM tasks WHERE state IN ('pending', 'answered', 'waiting')",
    "running_tasks": "SELECT task_id FROM tasks WHERE state = 'running'",
    "failed_tasks": ("SELECT task_id FROM tasks WHERE state = 'failed' AND parent_task_id IS NULL"),
    "uncertain_actions": "SELECT outbox_id FROM outbox WHERE state IN ('uncertain', 'executing')",
    "failed_actions": "SELECT outbox_id FROM outbox WHERE state = 'failed'",
    "approvals_waiting": "SELECT approval_id FROM approvals WHERE state = 'pending'",
    "holds_waiting": "SELECT contact_id FROM contact_holds WHERE state = 'open'",
    "open_pilots": "SELECT outbox_id FROM pilots WHERE state NOT IN ('live', 'failed', 'missing')",
    # Not finished, and nothing left that could ever move it: only a person can.
    "blocked_prospects": (
        "SELECT p.prospect_id FROM prospects p "
        "WHERE p.state NOT IN ('WON', 'LOST', 'NURTURE', 'OPTED_OUT') "
        "AND p.session_id NOT IN (SELECT session_id FROM runs WHERE state <> 'open') "
        "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.prospect_id = p.prospect_id "
        "  AND t.state IN ('pending', 'running', 'answered', 'waiting')) "
        "AND NOT EXISTS (SELECT 1 FROM schedule s WHERE s.prospect_id = p.prospect_id "
        "  AND s.state = 'scheduled') "
        "AND NOT EXISTS (SELECT 1 FROM prospect_actions a WHERE a.prospect_id = p.prospect_id "
        "  AND a.settled = 0) "
        "AND NOT EXISTS (SELECT 1 FROM contact_holds h WHERE h.contact_id = p.contact_id "
        "  AND h.state = 'open')"
    ),
}


def look(conn: Conn, now: str) -> dict[str, list[str]]:
    found = {name: [str(r[0]) for r in conn.execute(sql)] for name, sql in _LOOK.items()}
    due = conn.execute(
        "SELECT schedule_id FROM schedule WHERE state = 'scheduled' AND due_at <= ?", (now,)
    )
    return {**found, "due_follow_ups": [str(r[0]) for r in due]}


def waiting_since(conn: Conn, before: str) -> list[tuple[str, str]]:
    """(kind, id) of approvals and holds that have waited for the owner since `before`."""
    rows = conn.execute(
        "SELECT 'approval', approval_id FROM approvals "
        "WHERE state = 'pending' AND requested_at <= ? "
        "UNION ALL SELECT 'hold', contact_id FROM contact_holds "
        "WHERE state = 'open' AND created_at <= ?",
        (before, before),
    )
    return [(r[0], r[1]) for r in rows]


def notify_once(conn: Conn, *, kind: str, subject_id: str, message: str, at: str) -> bool:
    """False if the owner was told this about this subject before."""
    cur = conn.execute(
        "INSERT INTO owner_notifications (kind, subject_id, message, created_at) "
        "SELECT ?, ?, ?, ? WHERE NOT EXISTS "
        "(SELECT 1 FROM owner_notifications WHERE kind = ? AND subject_id = ?)",
        (kind, subject_id, message, at, kind, subject_id),
    )
    return cur.rowcount == 1


def save_heartbeat(conn: Conn, at: str, state: str, report_json: str) -> None:
    conn.execute(
        "INSERT INTO heartbeat (id, beats, at, state, report_json) VALUES (1, 1, ?, ?, ?) "
        "ON CONFLICT (id) DO UPDATE SET beats = beats + 1, at = excluded.at, "
        "state = excluded.state, report_json = excluded.report_json",
        (at, state, report_json),
    )


def last_heartbeat(conn: Conn) -> tuple[str, str, str] | None:
    """(time, state, report)."""
    row = conn.execute("SELECT at, state, report_json FROM heartbeat").fetchone()
    return (row["at"], row["state"], row["report_json"]) if row else None


# ---------------------------------------------------------------- pilots


@dataclass(frozen=True)
class Pilot(Record):
    outbox_id: str
    reference: str
    product_id: str
    state: str
    note: str
    created_at: str
    changed_at: str


def insert_pilot(conn: Conn, outbox_id: str, reference: str, product_id: str, at: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO pilots VALUES (?, ?, ?, 'placed', '', ?, ?)",
        (outbox_id, reference, product_id, at, at),
    )


def list_pilots(conn: Conn, *, only_open: bool = False) -> list[Pilot]:
    where = "WHERE state NOT IN ('live', 'failed', 'missing') " if only_open else ""
    rows = conn.execute(f"SELECT * FROM pilots {where}ORDER BY rowid")  # noqa: S608
    return [Pilot.from_row(r) for r in rows]


def move_pilot(conn: Conn, pilot: Pilot, state: str, note: str, at: str) -> bool:
    cur = conn.execute(
        "UPDATE pilots SET state = ?, note = ?, changed_at = ? WHERE outbox_id = ? AND state = ?",
        (state, note, at, pilot.outbox_id, pilot.state),
    )
    return cur.rowcount == 1


# ---------------------------------------------------------------- forecasts


@dataclass(frozen=True)
class Forecast(Record):
    prospect_id: str
    product_id: str
    probability: float
    basis: str
    made_at: str
    won: int | None
    score: float | None
    scored_at: str | None


def insert_forecast(
    conn: Conn, prospect_id: str, product_id: str, probability: float, basis: str, at: str
) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO forecasts (prospect_id, product_id, probability, basis, made_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (prospect_id, product_id, probability, basis, at),
    )
    return cur.rowcount == 1


def score_forecast(conn: Conn, prospect_id: str, *, won: bool, at: str) -> bool:
    """Brier score: 0 is perfect, 0.25 is what always saying 50% earns. Counts once."""
    cur = conn.execute(
        "UPDATE forecasts SET won = ?, scored_at = ?, "
        "score = (probability - ?) * (probability - ?) WHERE prospect_id = ? AND won IS NULL",
        (int(won), at, int(won), int(won), prospect_id),
    )
    return cur.rowcount == 1


def list_forecasts(conn: Conn) -> list[Forecast]:
    rows = conn.execute("SELECT * FROM forecasts ORDER BY rowid")
    return [Forecast.from_row(r) for r in rows]
