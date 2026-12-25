"""SQL for prospects, tasks, handoffs and the schedule. Runs in the caller's transaction."""

import json
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from fieldline_operator.persistence.records import OutboxItem, Record

Conn = sqlite3.Connection


@dataclass(frozen=True)
class Prospect(Record):
    prospect_id: str
    session_id: str
    contact_id: str
    state: str
    offer: str
    product_id: str | None
    profile_json: str | None
    profile_event_id: str | None
    profile_at: str | None
    qualification_json: str | None
    solution_json: str | None
    open_questions_json: str
    asked_json: str
    follow_ups: int
    wants_call: int
    outcome_reason: str | None


@dataclass(frozen=True)
class Task(Record):
    seq: int
    task_id: str
    dedup_key: str
    session_id: str
    prospect_id: str
    parent_task_id: str | None
    depth: int
    agent: str
    kind: str
    input_json: str | None
    output_json: str | None
    help_json: str
    help_rounds: int
    state: str
    attempts: int
    last_error: str | None
    trace_id: str
    event_id: str | None
    updated_at: str


@dataclass(frozen=True)
class ContextRecord(Record):
    """What one attempt was given. The manifest holds ids, sources and hashes, never text."""

    context_id: str
    task_id: str
    prospect_id: str
    attempt: int
    help_round: int
    manifest_json: str
    manifest_sha256: str
    at: str


@dataclass(frozen=True)
class Handoff(Record):
    seq: int
    prospect_id: str
    task_id: str
    child_id: str | None
    from_agent: str
    to_agent: str
    type: str
    detail: str
    trace_id: str
    at: str


@dataclass(frozen=True)
class Scheduled(Record):
    schedule_id: str
    dedup_key: str
    prospect_id: str
    kind: str
    due_at: str
    state: str
    attempts: int
    reason: str


@dataclass(frozen=True)
class Transition(Record):
    seq: int
    prospect_id: str
    from_state: str
    to_state: str
    reason: str
    trace_id: str
    at: str


@dataclass(frozen=True)
class ProspectAction(Record):
    outbox_id: str
    prospect_id: str
    purpose: str
    details_json: str
    settled: int


# ---------------------------------------------------------------- prospects

_PROSPECT_FIELDS = frozenset(
    {
        "state",
        "offer",
        "product_id",
        "profile_json",
        "profile_event_id",
        "profile_at",
        "qualification_json",
        "solution_json",
        "open_questions_json",
        "asked_json",
        "follow_ups",
        "wants_call",
        "outcome_reason",
    }
)


def insert_prospect(
    conn: Conn,
    *,
    prospect_id: str,
    session_id: str,
    contact_id: str,
    profile_json: str | None,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO prospects (prospect_id, session_id, contact_id, state, profile_json, "
        "created_at, updated_at) VALUES (?, ?, ?, 'NEW', ?, ?, ?)",
        (prospect_id, session_id, contact_id, profile_json, at, at),
    )


def get_prospect(conn: Conn, prospect_id: str) -> Prospect | None:
    row = conn.execute("SELECT * FROM prospects WHERE prospect_id = ?", (prospect_id,)).fetchone()
    return Prospect.from_row(row) if row else None


def find_prospect(conn: Conn, session_id: str, contact_id: str) -> Prospect | None:
    row = conn.execute(
        "SELECT * FROM prospects WHERE session_id = ? AND contact_id = ?", (session_id, contact_id)
    ).fetchone()
    return Prospect.from_row(row) if row else None


def prospects_of_contact(conn: Conn, contact_id: str) -> list[Prospect]:
    rows = conn.execute("SELECT * FROM prospects WHERE contact_id = ?", (contact_id,))
    return [Prospect.from_row(r) for r in rows]


def list_prospects(conn: Conn) -> list[Prospect]:
    return [Prospect.from_row(r) for r in conn.execute("SELECT * FROM prospects ORDER BY rowid")]


def update_prospect(conn: Conn, prospect_id: str, at: str, **values: str | int | None) -> None:
    unknown = set(values) - _PROSPECT_FIELDS
    if unknown or not values:
        raise ValueError(f"not prospect fields: {sorted(unknown)}")
    columns = ", ".join(f"{name} = ?" for name in values)  # names come from the fixed set above
    conn.execute(
        f"UPDATE prospects SET {columns}, updated_at = ? WHERE prospect_id = ?",  # noqa: S608
        (*values.values(), at, prospect_id),
    )


def insert_transition(
    conn: Conn,
    *,
    prospect_id: str,
    from_state: str,
    to_state: str,
    reason: str,
    trace_id: str,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO workflow_transitions (prospect_id, from_state, to_state, reason, trace_id, "
        "at) VALUES (?, ?, ?, ?, ?, ?)",
        (prospect_id, from_state, to_state, reason, trace_id, at),
    )


def transitions(conn: Conn, prospect_id: str) -> list[Transition]:
    rows = conn.execute(
        "SELECT * FROM workflow_transitions WHERE prospect_id = ? ORDER BY seq", (prospect_id,)
    )
    return [Transition.from_row(r) for r in rows]


# ---------------------------------------------------------------- tasks


def insert_task(conn: Conn, task: Task, at: str) -> bool:
    cur = conn.execute(
        "INSERT INTO tasks (task_id, dedup_key, session_id, prospect_id, parent_task_id, depth, "
        "agent, kind, input_json, state, trace_id, event_id, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?) "
        "ON CONFLICT (dedup_key) DO NOTHING",
        (
            task.task_id,
            task.dedup_key,
            task.session_id,
            task.prospect_id,
            task.parent_task_id,
            task.depth,
            task.agent,
            task.kind,
            task.input_json,
            task.trace_id,
            task.event_id,
            at,
            at,
        ),
    )
    return cur.rowcount == 1


def get_task(conn: Conn, task_id: str) -> Task | None:
    row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    return Task.from_row(row) if row else None


def next_task(
    conn: Conn, prospect_id: str | None = None, *, avoid: Collection[str] = ()
) -> Task | None:
    """Answers that still have to be applied go first, then the oldest pending task.
    Of everybody but the prospects to `avoid`, or of one prospect."""
    row = conn.execute(
        "SELECT * FROM tasks WHERE state IN ('answered', 'pending') "
        "AND (? IS NULL OR prospect_id = ?) "
        "AND prospect_id NOT IN (SELECT value FROM json_each(?)) "
        "AND session_id NOT IN (SELECT session_id FROM runs WHERE state <> 'open') "
        "ORDER BY state = 'pending', seq LIMIT 1",
        (prospect_id, prospect_id, json.dumps(sorted(avoid))),
    ).fetchone()
    return Task.from_row(row) if row else None


def trace_is_open(conn: Conn, trace_id: str) -> bool:
    """Is anything that this trigger caused still undecided, under way or not followed up?"""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM tasks WHERE trace_id = :t "
        "  AND state IN ('pending', 'running', 'answered', 'waiting')) "
        "OR EXISTS (SELECT 1 FROM outbox WHERE trace_id = :t "
        "  AND state IN ('pending', 'approved', 'executing', 'uncertain')) "
        "OR EXISTS (SELECT 1 FROM prospect_actions JOIN outbox USING (outbox_id) "
        "  WHERE trace_id = :t AND settled = 0) "
        "OR EXISTS (SELECT 1 FROM approvals WHERE trace_id = :t AND state = 'pending') "
        "OR EXISTS (SELECT 1 FROM inbox WHERE trace_id = :t AND status = 'received') AS open",
        {"t": trace_id},
    ).fetchone()
    return bool(row["open"])


def list_tasks(conn: Conn, prospect_id: str) -> list[Task]:
    rows = conn.execute("SELECT * FROM tasks WHERE prospect_id = ? ORDER BY seq", (prospect_id,))
    return [Task.from_row(r) for r in rows]


def children(conn: Conn, task_id: str) -> list[Task]:
    rows = conn.execute("SELECT * FROM tasks WHERE parent_task_id = ? ORDER BY seq", (task_id,))
    return [Task.from_row(r) for r in rows]


def count_tasks(conn: Conn, prospect_id: str, trace_id: str) -> tuple[int, int]:
    """How many tasks this prospect ever had, and how many this one trigger caused."""
    row = conn.execute(
        "SELECT COUNT(*) AS total, COALESCE(SUM(trace_id = ?), 0) AS here FROM tasks "
        "WHERE prospect_id = ?",
        (trace_id, prospect_id),
    ).fetchone()
    return int(row["total"]), int(row["here"])


def claim_task(conn: Conn, task_id: str, at: str) -> bool:
    cur = conn.execute(
        "UPDATE tasks SET state = 'running', attempts = attempts + 1, updated_at = ? "
        "WHERE task_id = ? AND state = 'pending'",
        (at, task_id),
    )
    return cur.rowcount == 1


def release_task(conn: Conn, task_id: str, at: str) -> None:
    """Give back a claim that did not count as an attempt (the operator was stopped)."""
    conn.execute(
        "UPDATE tasks SET state = 'pending', attempts = MAX(attempts - 1, 0), updated_at = ? "
        "WHERE task_id = ? AND state = 'running'",
        (at, task_id),
    )


def set_task_state(
    conn: Conn, task_id: str, state: str, at: str, *, error: str | None = None
) -> None:
    conn.execute(
        "UPDATE tasks SET state = ?, last_error = COALESCE(?, last_error), updated_at = ? "
        "WHERE task_id = ?",
        (state, error, at, task_id),
    )


def store_answer(conn: Conn, task_id: str, output_json: str, at: str) -> bool:
    cur = conn.execute(
        "UPDATE tasks SET state = 'answered', output_json = ?, updated_at = ? "
        "WHERE task_id = ? AND state = 'running'",
        (output_json, at, task_id),
    )
    return cur.rowcount == 1


def start_help_round(conn: Conn, task_id: str, at: str) -> None:
    conn.execute(
        "UPDATE tasks SET state = 'waiting', help_rounds = help_rounds + 1, updated_at = ? "
        "WHERE task_id = ? AND state = 'running'",
        (at, task_id),
    )


def add_help(conn: Conn, task_id: str, help_json: str, at: str, *, wake: bool) -> None:
    """Store the results a waiting task asked for; `wake` lets it run again."""
    conn.execute(
        "UPDATE tasks SET help_json = ?, state = CASE WHEN ? THEN 'pending' ELSE state END, "
        "attempts = CASE WHEN ? THEN 0 ELSE attempts END, updated_at = ? "
        "WHERE task_id = ? AND state = 'waiting'",
        (help_json, int(wake), int(wake), at, task_id),
    )


def running_tasks(conn: Conn) -> list[Task]:
    rows = conn.execute("SELECT * FROM tasks WHERE state = 'running' ORDER BY seq")
    return [Task.from_row(r) for r in rows]


def cancel_tasks(conn: Conn, prospect_id: str, reason: str, at: str) -> int:
    cur = conn.execute(
        "UPDATE tasks SET state = 'cancelled', last_error = ?, updated_at = ? "
        "WHERE prospect_id = ? AND state IN ('pending', 'running', 'answered', 'waiting')",
        (reason, at, prospect_id),
    )
    return cur.rowcount


def insert_handoff(
    conn: Conn,
    task: Task,
    *,
    child_id: str | None,
    from_agent: str,
    to_agent: str,
    type_: str,
    detail: str,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO handoffs (prospect_id, task_id, child_id, from_agent, to_agent, type, "
        "detail, trace_id, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            task.prospect_id,
            task.task_id,
            child_id,
            from_agent,
            to_agent,
            type_,
            detail,
            task.trace_id,
            at,
        ),
    )


def list_handoffs(conn: Conn, prospect_id: str) -> list[Handoff]:
    rows = conn.execute("SELECT * FROM handoffs WHERE prospect_id = ? ORDER BY seq", (prospect_id,))
    return [Handoff.from_row(r) for r in rows]


def insert_context(conn: Conn, record: ContextRecord) -> None:
    conn.execute(
        "INSERT INTO task_contexts (context_id, task_id, prospect_id, attempt, help_round, "
        "manifest_json, manifest_sha256, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record.context_id,
            record.task_id,
            record.prospect_id,
            record.attempt,
            record.help_round,
            record.manifest_json,
            record.manifest_sha256,
            record.at,
        ),
    )


def contexts_of(conn: Conn, task_id: str) -> list[ContextRecord]:
    rows = conn.execute("SELECT * FROM task_contexts WHERE task_id = ? ORDER BY seq", (task_id,))
    return [ContextRecord.from_row(r) for r in rows]


def latest_answer(conn: Conn, prospect_id: str, kind: str) -> tuple[str, str] | None:
    """The task that last completed this kind of work for a prospect, and when."""
    row = conn.execute(
        "SELECT task_id, updated_at FROM tasks WHERE prospect_id = ? AND kind = ? "
        "AND state = 'done' AND parent_task_id IS NULL ORDER BY seq DESC LIMIT 1",
        (prospect_id, kind),
    ).fetchone()
    return (row["task_id"], row["updated_at"]) if row else None


# ---------------------------------------------------------------- schedule


def insert_scheduled(conn: Conn, item: Scheduled, at: str) -> bool:
    cur = conn.execute(
        "INSERT INTO schedule (schedule_id, dedup_key, prospect_id, kind, due_at, state, reason, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?, ?) "
        "ON CONFLICT (dedup_key) DO NOTHING",
        (
            item.schedule_id,
            item.dedup_key,
            item.prospect_id,
            item.kind,
            item.due_at,
            item.reason,
            at,
            at,
        ),
    )
    return cur.rowcount == 1


def due_items(conn: Conn, now: str) -> list[Scheduled]:
    rows = conn.execute(
        "SELECT s.* FROM schedule s JOIN prospects p USING (prospect_id) "
        "WHERE s.state = 'scheduled' AND s.due_at <= ? "
        "AND p.session_id NOT IN (SELECT session_id FROM runs WHERE state <> 'open') "
        "ORDER BY s.due_at, s.seq",
        (now,),
    )
    return [Scheduled.from_row(r) for r in rows]


def get_scheduled(conn: Conn, schedule_id: str) -> Scheduled | None:
    row = conn.execute("SELECT * FROM schedule WHERE schedule_id = ?", (schedule_id,)).fetchone()
    return Scheduled.from_row(row) if row else None


def list_schedule(conn: Conn, prospect_id: str) -> list[Scheduled]:
    rows = conn.execute("SELECT * FROM schedule WHERE prospect_id = ? ORDER BY seq", (prospect_id,))
    return [Scheduled.from_row(r) for r in rows]


def finish_scheduled(conn: Conn, schedule_id: str, state: str, reason: str, at: str) -> bool:
    cur = conn.execute(
        "UPDATE schedule SET state = ?, reason = ?, updated_at = ? "
        "WHERE schedule_id = ? AND state = 'scheduled'",
        (state, reason, at, schedule_id),
    )
    return cur.rowcount == 1


def count_schedule_attempt(conn: Conn, schedule_id: str, at: str) -> int:
    conn.execute(
        "UPDATE schedule SET attempts = attempts + 1, updated_at = ? WHERE schedule_id = ?",
        (at, schedule_id),
    )
    row = conn.execute(
        "SELECT attempts FROM schedule WHERE schedule_id = ?", (schedule_id,)
    ).fetchone()
    return int(row["attempts"])


def cancel_schedule(
    conn: Conn, prospect_id: str, reason: str, at: str, *, only: tuple[str, ...]
) -> int:
    cur = conn.execute(
        "UPDATE schedule SET state = 'cancelled', reason = ?, updated_at = ? "
        "WHERE prospect_id = ? AND state = 'scheduled' "
        "AND kind IN (SELECT value FROM json_each(?))",
        (reason, at, prospect_id, json.dumps(only)),
    )
    return cur.rowcount


# ---------------------------------------------------------------- outbound actions of prospects


def insert_action(
    conn: Conn, *, outbox_id: str, prospect_id: str, purpose: str, details_json: str
) -> None:
    conn.execute(
        "INSERT INTO prospect_actions (outbox_id, prospect_id, purpose, details_json) "
        "VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (outbox_id, prospect_id, purpose, details_json),
    )


def unsettled_actions(conn: Conn) -> list[ProspectAction]:
    rows = conn.execute("SELECT * FROM prospect_actions WHERE settled = 0 ORDER BY rowid")
    return [ProspectAction.from_row(r) for r in rows]


def get_action(conn: Conn, outbox_id: str) -> ProspectAction | None:
    row = conn.execute(
        "SELECT * FROM prospect_actions WHERE outbox_id = ?", (outbox_id,)
    ).fetchone()
    return ProspectAction.from_row(row) if row else None


def actions_of(conn: Conn, prospect_id: str) -> list[ProspectAction]:
    rows = conn.execute(
        "SELECT * FROM prospect_actions WHERE prospect_id = ? ORDER BY rowid", (prospect_id,)
    )
    return [ProspectAction.from_row(r) for r in rows]


def commitments_of(conn: Conn, prospect_id: str) -> list[tuple[str, str, str, str, str]]:
    """(outbox id, purpose, state, request, time) of what left or may have left, newest first."""
    rows = conn.execute(
        "SELECT o.outbox_id, a.purpose, o.state, o.request_json, o.updated_at "
        "FROM outbox o JOIN prospect_actions a USING (outbox_id) "
        "WHERE a.prospect_id = ? AND o.state IN ('sent', 'executing', 'uncertain') "
        "ORDER BY o.seq DESC",
        (prospect_id,),
    )
    return [(r[0], r[1], r[2], r[3], r[4]) for r in rows]


def owner_decisions(conn: Conn, prospect_id: str) -> list[dict[str, str]]:
    """What the owner decided about actions for this prospect, newest first."""
    rows = conn.execute(
        "SELECT p.approval_id, p.state, p.decided_by, p.decided_at, a.purpose, o.outbox_id, "
        "o.request_json, o.state AS action_state FROM approvals p "
        "JOIN outbox o ON p.subject_kind = 'outbox' AND p.subject_id = o.outbox_id "
        "JOIN prospect_actions a USING (outbox_id) "
        "WHERE a.prospect_id = ? AND p.state IN ('granted', 'denied') "
        "ORDER BY p.decided_at DESC, p.rowid DESC",
        (prospect_id,),
    )
    return [dict(r) for r in rows]


def find_summary(conn: Conn, contact_id: str, sources_sha256: str) -> tuple[str, str] | None:
    """(id, content) of the summary of exactly these messages."""
    row = conn.execute(
        "SELECT summary_id, content FROM conversation_summaries "
        "WHERE contact_id = ? AND sources_sha256 = ? AND content IS NOT NULL",
        (contact_id, sources_sha256),
    ).fetchone()
    return (row["summary_id"], row["content"]) if row else None


def insert_summary(
    conn: Conn,
    *,
    summary_id: str,
    contact_id: str,
    version: int,
    first_entry: str,
    last_entry: str,
    messages: int,
    sources_sha256: str,
    content: str,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO conversation_summaries (summary_id, contact_id, version, first_entry, "
        "last_entry, messages, sources_sha256, content, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            summary_id, contact_id, version, first_entry, last_entry, messages, sources_sha256,
            content, at,
        ),
    )  # fmt: skip


def settle_action(conn: Conn, outbox_id: str) -> bool:
    cur = conn.execute(
        "UPDATE prospect_actions SET settled = 1 WHERE outbox_id = ? AND settled = 0", (outbox_id,)
    )
    return cur.rowcount == 1


def waiting_messages(conn: Conn, prospect_id: str) -> list[OutboxItem]:
    """Messages (not orders) that were written for this prospect and have not gone out."""
    rows = conn.execute(
        "SELECT o.* FROM outbox o JOIN prospect_actions a USING (outbox_id) "
        "WHERE a.prospect_id = ? AND o.kind = 'message.send' "
        "AND o.state IN ('pending', 'approved') ORDER BY o.seq",
        (prospect_id,),
    )
    return [OutboxItem.from_row(r) for r in rows]


# ---------------------------------------------------------------- erasure and counts


def erase_contact_texts(conn: Conn, contact_id: str) -> None:
    """Remove everything a person told us from the workflow records, and end open work on it."""
    for statement in (
        "UPDATE tasks SET state = 'cancelled', last_error = 'erased' "
        "WHERE state IN ('pending', 'running', 'answered', 'waiting') "
        "AND prospect_id IN (SELECT prospect_id FROM prospects WHERE contact_id = ?)",
        "UPDATE schedule SET state = 'cancelled', reason = 'erased' WHERE state = 'scheduled' "
        "AND prospect_id IN (SELECT prospect_id FROM prospects WHERE contact_id = ?)",
        "UPDATE tasks SET input_json = NULL, output_json = NULL, help_json = '[]' "
        "WHERE prospect_id IN (SELECT prospect_id FROM prospects WHERE contact_id = ?)",
        "UPDATE task_contexts SET manifest_json = '{\"erased\":true}', manifest_sha256 = '' "
        "WHERE prospect_id IN (SELECT prospect_id FROM prospects WHERE contact_id = ?)",
        "UPDATE conversation_summaries SET content = NULL, sources_sha256 = summary_id "
        "WHERE contact_id = ?",
        "UPDATE prospects SET profile_json = NULL, qualification_json = NULL, "
        "solution_json = NULL, open_questions_json = '[]' WHERE contact_id = ?",
    ):
        conn.execute(statement, (contact_id,))


def count_by_state(conn: Conn) -> dict[str, dict[str, int]]:
    queries = {
        "prospects": "SELECT state AS s, COUNT(*) AS n FROM prospects GROUP BY state",
        "tasks": "SELECT state AS s, COUNT(*) AS n FROM tasks GROUP BY state",
        "schedule": "SELECT state AS s, COUNT(*) AS n FROM schedule GROUP BY state",
    }
    return {name: {r["s"]: r["n"] for r in conn.execute(sql)} for name, sql in queries.items()}


def usage_by_task(conn: Conn) -> list[tuple[str, str, int, int, int, int]]:
    """(agent, task kind, calls, input tokens, output tokens, micro-dollars)."""
    rows = conn.execute(
        "SELECT m.agent AS agent, COALESCE(t.kind, '-') AS kind, COUNT(*) AS n, "
        "COALESCE(SUM(m.input_tokens), 0) AS i, COALESCE(SUM(m.output_tokens), 0) AS o, "
        "COALESCE(SUM(m.cost_microusd), 0) AS c "
        "FROM model_calls m LEFT JOIN tasks t USING (task_id) GROUP BY 1, 2 ORDER BY 1, 2"
    )
    return [(r["agent"], r["kind"], r["n"], r["i"], r["o"], r["c"]) for r in rows]
