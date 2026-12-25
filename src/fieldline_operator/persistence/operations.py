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
    "holds_waiting": (
        "SELECT contact_id FROM contact_holds WHERE state = 'open' "
        "UNION SELECT address_hash FROM address_blocks WHERE lifted_by IS NULL"
    ),
    "sending_paused": "SELECT ref FROM send_pauses WHERE lifted_by IS NULL",
    "restriction_problems": "SELECT problem FROM restriction_log WHERE problem IS NOT NULL",
    "open_pilots": "SELECT outbox_id FROM pilots WHERE state NOT IN ('live', 'failed', 'missing')",
    # Not finished, and nothing left that could ever move it: only a person can.
    "blocked_prospects": (
        "SELECT p.prospect_id FROM prospects p "
        "WHERE p.state NOT IN ('WON', 'LOST', 'NURTURE', 'OPTED_OUT') "
        "AND p.session_id NOT IN (SELECT session_id FROM runs WHERE state <> 'open') "
        "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.prospect_id = p.prospect_id "
        "  AND t.state IN ('pending', 'running', 'answered', 'waiting')) "
        "AND NOT EXISTS (SELECT 1 FROM schedule s WHERE s.prospect_id = p.prospect_id "
        "  AND s.state = 'scheduled' AND s.kind <> 'call') "
        "AND NOT EXISTS (SELECT 1 FROM prospect_actions a WHERE a.prospect_id = p.prospect_id "
        "  AND a.settled = 0) "
        "AND NOT EXISTS (SELECT 1 FROM contact_holds h WHERE h.contact_id = p.contact_id "
        "  AND h.state = 'open')"
    ),
    # The last thing this person wrote was read, and then nothing: no work under way, nothing sent
    # or waiting, nobody told, and no recorded reason why no reply is needed. Everything that a
    # message causes carries its trace id. A task that failed for good has told the owner already.
    "unanswered_messages": (
        "SELECT t.task_id FROM tasks t JOIN prospects p USING (prospect_id) "
        "WHERE t.seq = (SELECT MAX(r.seq) FROM tasks r WHERE r.prospect_id = p.prospect_id "
        "  AND r.kind = 'read') "
        "AND t.state = 'done' AND t.input_json IS NOT NULL "
        "AND p.state NOT IN ('WON', 'OPTED_OUT') "
        "AND p.session_id NOT IN (SELECT session_id FROM runs WHERE state <> 'open') "
        "AND NOT EXISTS (SELECT 1 FROM contact_holds h WHERE h.contact_id = p.contact_id "
        "  AND h.state = 'open') "
        "AND NOT EXISTS (SELECT 1 FROM contacts c JOIN address_blocks b USING (address_hash) "
        "  WHERE c.contact_id = p.contact_id AND b.lifted_by IS NULL) "
        "AND NOT EXISTS (SELECT 1 FROM contacts c JOIN opt_outs x USING (address_hash) "
        "  WHERE c.contact_id = p.contact_id) "
        "AND NOT EXISTS (SELECT 1 FROM tasks w WHERE w.prospect_id = p.prospect_id "
        "  AND w.state IN ('pending', 'running', 'answered', 'waiting')) "
        "AND NOT EXISTS (SELECT 1 FROM prospect_actions a WHERE a.prospect_id = p.prospect_id "
        "  AND a.settled = 0) "
        "AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.trace_id = t.trace_id "
        "  AND o.state = 'sent') "
        "AND NOT EXISTS (SELECT 1 FROM traces c WHERE c.trace_id = t.trace_id AND ("
        "  c.action IN ('human.escalated', 'message.no_reply_needed') "
        "  OR (c.action = 'follow_up.scheduled' AND c.reason <> 'asked for a call on this day') "
        "  OR (c.action = 'prospect.moved' AND c.result IN ('LOST', 'NURTURE'))))"
    ),
}


def unanswered(conn: Conn) -> list[str]:
    """The tasks that read these messages."""
    return [str(r[0]) for r in conn.execute(_LOOK["unanswered_messages"])]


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
        "WHERE state = 'open' AND created_at <= ? "
        "UNION ALL SELECT 'pause', event_id FROM send_pauses "
        "WHERE lifted_by IS NULL AND created_at <= ?",
        (before, before, before),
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


# ---------------------------------------------------------------- security events


@dataclass(frozen=True)
class SecurityEvent(Record):
    seq: int
    security_id: str
    dedup_key: str
    at: str
    level: str
    source: str
    category: str
    specialist: str
    enforcement: str
    owner: str
    subject: str
    trace_id: str
    session_id: str
    event_id: str | None


def security_event_exists(conn: Conn, dedup_key: str) -> bool:
    found = conn.execute("SELECT 1 FROM security_events WHERE dedup_key = ?", (dedup_key,))
    return found.fetchone() is not None


def insert_security_event(conn: Conn, **values: str | None) -> None:
    conn.execute(
        "INSERT INTO security_events (security_id, dedup_key, at, level, source, category, "
        "specialist, enforcement, owner, subject, trace_id, session_id, event_id) VALUES ("
        ":security_id, :dedup_key, :at, :level, :source, :category, :specialist, :enforcement, "
        ":owner, :subject, :trace_id, :session_id, :event_id)",
        values,
    )


def list_security_events(conn: Conn) -> list[SecurityEvent]:
    rows = conn.execute("SELECT * FROM security_events ORDER BY seq")
    return [SecurityEvent.from_row(r) for r in rows]


def security_categories(conn: Conn, subject: str) -> list[str]:
    """What was noticed about this person, whatever became of it."""
    rows = conn.execute(
        "SELECT DISTINCT category FROM security_events WHERE subject = ? AND source <> 'model' "
        "AND category <> 'none' AND level IN ('SUSPICIOUS', 'ESCALATED', 'BLOCKED')",
        (subject,),
    )
    return sorted(str(r[0]) for r in rows)


def message_was_flagged(conn: Conn, session_id: str, event_id: str | None) -> bool:
    found = conn.execute(
        "SELECT 1 FROM security_events WHERE session_id = ? AND event_id = ? "
        "AND source LIKE 'mail%' AND category <> 'none'",
        (session_id, event_id),
    )
    return found.fetchone() is not None


def read_by_model(conn: Conn, contact_id: str) -> bool:
    """Who gave the newest qualification of this person?"""
    row = conn.execute(
        "SELECT t.reason FROM traces t JOIN tasks k "
        "ON k.task_id = json_extract(t.details_json, '$.task_id') "
        "JOIN prospects p ON p.prospect_id = k.prospect_id "
        "WHERE t.action = 'task.answered' AND k.kind = 'qualify' AND p.contact_id = ? "
        "ORDER BY t.seq DESC LIMIT 1",
        (contact_id,),
    ).fetchone()
    return bool(row and row[0].startswith("decided by model:"))
