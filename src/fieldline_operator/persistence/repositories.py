"""All SQL for the operator. Each function runs inside the caller's transaction."""

import sqlite3

from fieldline_operator.persistence.records import (
    Approval,
    Contact,
    ContactHold,
    InboxEvent,
    MemoryRow,
    OutboxItem,
    RegistryChange,
    RegistryEntry,
    SystemState,
    TraceRow,
)

Conn = sqlite3.Connection

# ---------------------------------------------------------------- system state


def get_system_state(conn: Conn) -> SystemState:
    row = conn.execute("SELECT * FROM system_state WHERE id = 1").fetchone()
    return SystemState.from_row(row)


def set_stopped(conn: Conn, *, stopped: bool, at: str, by: str, reason: str) -> None:
    conn.execute(
        "UPDATE system_state SET stopped = ?, changed_at = ?, changed_by = ?, reason = ? "
        "WHERE id = 1",
        (int(stopped), at, by, reason),
    )


# ---------------------------------------------------------------- sessions


def insert_session(conn: Conn, session_id: str, at: str) -> bool:
    cur = conn.execute(
        "INSERT INTO sessions (session_id, started_at) VALUES (?, ?) ON CONFLICT DO NOTHING",
        (session_id, at),
    )
    return cur.rowcount == 1


def session_exists(conn: Conn, session_id: str) -> bool:
    row = conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return row is not None


# ---------------------------------------------------------------- contacts and opt-outs


def insert_contact(conn: Conn, contact: Contact, at: str) -> None:
    conn.execute(
        "INSERT INTO contacts (contact_id, address, address_hash, name, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (contact.contact_id, contact.address, contact.address_hash, contact.name, at),
    )


def set_contact_name(conn: Conn, contact_id: str, name: str | None) -> None:
    conn.execute("UPDATE contacts SET name = ? WHERE contact_id = ?", (name, contact_id))


def get_contact(conn: Conn, contact_id: str) -> Contact | None:
    row = conn.execute("SELECT * FROM contacts WHERE contact_id = ?", (contact_id,)).fetchone()
    return Contact.from_row(row) if row else None


def find_contact(conn: Conn, address_hash: str) -> Contact | None:
    row = conn.execute("SELECT * FROM contacts WHERE address_hash = ?", (address_hash,)).fetchone()
    return Contact.from_row(row) if row else None


def insert_opt_out(
    conn: Conn, *, address_hash: str, event_id: str | None, reason: str, at: str
) -> bool:
    cur = conn.execute(
        "INSERT INTO opt_outs (address_hash, source_event_id, reason, created_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (address_hash, event_id, reason, at),
    )
    return cur.rowcount == 1


def is_opted_out(conn: Conn, address_hash: str) -> bool:
    row = conn.execute("SELECT 1 FROM opt_outs WHERE address_hash = ?", (address_hash,)).fetchone()
    return row is not None


def insert_hold(
    conn: Conn, contact: Contact, *, session_id: str, event_id: str | None, reason: str, at: str
) -> bool:
    cur = conn.execute(
        "INSERT INTO contact_holds "
        "(address_hash, contact_id, session_id, source_event_id, reason, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (contact.address_hash, contact.contact_id, session_id, event_id, reason, at),
    )
    return cur.rowcount == 1


def open_holds(conn: Conn) -> list[ContactHold]:
    rows = conn.execute("SELECT * FROM contact_holds WHERE state = 'open' ORDER BY hold_id")
    return [ContactHold.from_row(r) for r in rows]


def is_on_hold(conn: Conn, address_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM contact_holds WHERE address_hash = ? AND state = 'open'", (address_hash,)
    ).fetchone()
    return row is not None


def open_hold(conn: Conn, address_hash: str) -> ContactHold | None:
    row = conn.execute(
        "SELECT * FROM contact_holds WHERE address_hash = ? AND state = 'open'", (address_hash,)
    ).fetchone()
    return ContactHold.from_row(row) if row else None


def close_hold(conn: Conn, address_hash: str, *, state: str, by: str, at: str) -> bool:
    cur = conn.execute(
        "UPDATE contact_holds SET state = ?, decided_by = ?, decided_at = ? "
        "WHERE address_hash = ? AND state = 'open'",
        (state, by, at, address_hash),
    )
    return cur.rowcount == 1


# ---------------------------------------------------------------- inbox


def insert_event(
    conn: Conn,
    *,
    session_id: str,
    event_id: str,
    type_: str,
    payload_json: str,
    payload_sha256: str,
    occurred_at: str | None,
    at: str,
    trace_id: str,
) -> bool:
    cur = conn.execute(
        "INSERT INTO inbox (session_id, event_id, type, payload_json, payload_sha256, "
        "occurred_at, received_at, trace_id, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'received') ON CONFLICT DO NOTHING",
        (session_id, event_id, type_, payload_json, payload_sha256, occurred_at, at, trace_id),
    )
    return cur.rowcount == 1


def get_event(conn: Conn, session_id: str, event_id: str) -> InboxEvent | None:
    row = conn.execute(
        "SELECT * FROM inbox WHERE session_id = ? AND event_id = ?", (session_id, event_id)
    ).fetchone()
    return InboxEvent.from_row(row) if row else None


def unfinished_events(conn: Conn) -> list[InboxEvent]:
    rows = conn.execute("SELECT * FROM inbox WHERE status = 'received' ORDER BY rowid")
    return [InboxEvent.from_row(r) for r in rows]


def count_event_attempt(conn: Conn, session_id: str, event_id: str) -> None:
    conn.execute(
        "UPDATE inbox SET attempts = attempts + 1 WHERE session_id = ? AND event_id = ?",
        (session_id, event_id),
    )


def finish_event(
    conn: Conn, session_id: str, event_id: str, *, status: str, at: str, error: str | None = None
) -> None:
    conn.execute(
        "UPDATE inbox SET status = ?, finished_at = ?, last_error = ? "
        "WHERE session_id = ? AND event_id = ? AND status = 'received'",
        (status, at, error, session_id, event_id),
    )


def reopen_failed_event(conn: Conn, session_id: str, event_id: str) -> bool:
    cur = conn.execute(
        "UPDATE inbox SET status = 'received', attempts = 0, finished_at = NULL "
        "WHERE session_id = ? AND event_id = ? AND status = 'failed'",
        (session_id, event_id),
    )
    return cur.rowcount == 1


def set_event_payload(conn: Conn, session_id: str, event_id: str, payload_json: str) -> None:
    """Add our own field names to a stored event. Its hash stays that of the original."""
    conn.execute(
        "UPDATE inbox SET payload_json = ? WHERE session_id = ? AND event_id = ?",
        (payload_json, session_id, event_id),
    )


def link_event_contact(conn: Conn, session_id: str, event_id: str, contact_id: str) -> None:
    conn.execute(
        "UPDATE inbox SET contact_id = ? WHERE session_id = ? AND event_id = ?",
        (contact_id, session_id, event_id),
    )


def erase_event_payloads(conn: Conn, contact_id: str) -> int:
    cur = conn.execute(
        "UPDATE inbox SET payload_json = NULL WHERE contact_id = ? AND status <> 'received'",
        (contact_id,),
    )
    return cur.rowcount


# ---------------------------------------------------------------- registry


def current_entries(conn: Conn) -> list[RegistryEntry]:
    rows = conn.execute(
        "SELECT e.* FROM registry_entries e JOIN ("
        "  SELECT kind, entry_id, MAX(version) AS version FROM registry_entries "
        "  GROUP BY kind, entry_id"
        ") latest USING (kind, entry_id, version) ORDER BY e.kind, e.entry_id"
    )
    return [RegistryEntry.from_row(r) for r in rows]


def entry_times(conn: Conn) -> dict[tuple[str, str], tuple[int, str]]:
    """The current version of every entry, and when it came into force."""
    rows = conn.execute(
        "SELECT kind, entry_id, version, created_at FROM registry_entries ORDER BY version"
    )
    return {(r["kind"], r["entry_id"]): (r["version"], r["created_at"]) for r in rows}


def entry_history(conn: Conn, kind: str, entry_id: str) -> list[RegistryEntry]:
    rows = conn.execute(
        "SELECT * FROM registry_entries WHERE kind = ? AND entry_id = ? ORDER BY version",
        (kind, entry_id),
    )
    return [RegistryEntry.from_row(r) for r in rows]


def insert_entry(conn: Conn, entry: RegistryEntry, *, source: str, at: str) -> None:
    conn.execute(
        "INSERT INTO registry_entries "
        "(kind, entry_id, version, content_json, sha256, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (entry.kind, entry.entry_id, entry.version, entry.content_json, entry.sha256, source, at),
    )


def insert_change(conn: Conn, change: RegistryChange, at: str) -> bool:
    cur = conn.execute(
        "INSERT INTO registry_changes "
        "(change_id, kind, entry_id, base_version, content_json, sha256, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (
            change.change_id,
            change.kind,
            change.entry_id,
            change.base_version,
            change.content_json,
            change.sha256,
            change.state,
            at,
        ),
    )
    return cur.rowcount == 1


def get_change(conn: Conn, change_id: str) -> RegistryChange | None:
    row = conn.execute(
        "SELECT * FROM registry_changes WHERE change_id = ?", (change_id,)
    ).fetchone()
    return RegistryChange.from_row(row) if row else None


def set_change_state(conn: Conn, change_id: str, state: str) -> None:
    conn.execute("UPDATE registry_changes SET state = ? WHERE change_id = ?", (state, change_id))


# ---------------------------------------------------------------- approvals


def insert_approval(conn: Conn, approval: Approval, at: str) -> None:
    conn.execute(
        "INSERT INTO approvals (approval_id, subject_kind, subject_id, rule_id, "
        "policy_version, requested_by, reason, content_sha256, state, trace_id, session_id, "
        "requested_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            approval.approval_id,
            approval.subject_kind,
            approval.subject_id,
            approval.rule_id,
            approval.policy_version,
            approval.requested_by,
            approval.reason,
            approval.content_sha256,
            approval.state,
            approval.trace_id,
            approval.session_id,
            at,
        ),
    )


def get_approval(conn: Conn, approval_id: str) -> Approval | None:
    row = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
    return Approval.from_row(row) if row else None


def approval_for(conn: Conn, subject_kind: str, subject_id: str) -> Approval | None:
    row = conn.execute(
        "SELECT * FROM approvals WHERE subject_kind = ? AND subject_id = ?",
        (subject_kind, subject_id),
    ).fetchone()
    return Approval.from_row(row) if row else None


def pending_approvals(conn: Conn) -> list[Approval]:
    rows = conn.execute("SELECT * FROM approvals WHERE state = 'pending' ORDER BY rowid")
    return [Approval.from_row(r) for r in rows]


def decide_approval(
    conn: Conn, approval_id: str, *, state: str, by: str, at: str, policy_version: str | None = None
) -> None:
    conn.execute(
        "UPDATE approvals SET state = ?, decided_by = ?, decided_at = ?, "
        "decided_policy_version = ? WHERE approval_id = ? AND state = 'pending'",
        (state, by, at, policy_version, approval_id),
    )


# ---------------------------------------------------------------- outbox


def insert_outbox(conn: Conn, item: OutboxItem, at: str) -> None:
    conn.execute(
        "INSERT INTO outbox (outbox_id, idem_key, session_id, kind, contact_id, recipient_hash, "
        "request_json, content_sha256, requires_approval, state, last_reason, trace_id, "
        "event_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item.outbox_id,
            item.idem_key,
            item.session_id,
            item.kind,
            item.contact_id,
            item.recipient_hash,
            item.request_json,
            item.content_sha256,
            item.requires_approval,
            item.state,
            item.last_reason,
            item.trace_id,
            item.event_id,
            at,
            at,
        ),
    )


def get_outbox(conn: Conn, outbox_id: str) -> OutboxItem | None:
    row = conn.execute("SELECT * FROM outbox WHERE outbox_id = ?", (outbox_id,)).fetchone()
    return OutboxItem.from_row(row) if row else None


def find_outbox(conn: Conn, idem_key: str) -> OutboxItem | None:
    row = conn.execute("SELECT * FROM outbox WHERE idem_key = ?", (idem_key,)).fetchone()
    return OutboxItem.from_row(row) if row else None


def outbox_in_state(conn: Conn, state: str) -> list[OutboxItem]:
    rows = conn.execute("SELECT * FROM outbox WHERE state = ? ORDER BY seq", (state,))
    return [OutboxItem.from_row(r) for r in rows]


def outbox_of_trace(conn: Conn, trace_id: str) -> list[OutboxItem]:
    rows = conn.execute("SELECT * FROM outbox WHERE trace_id = ? ORDER BY seq", (trace_id,))
    return [OutboxItem.from_row(r) for r in rows]


def open_outbox_for(conn: Conn, recipient_hash: str) -> list[OutboxItem]:
    rows = conn.execute(
        "SELECT * FROM outbox WHERE recipient_hash = ? AND state IN ('pending', 'approved') "
        "ORDER BY seq",
        (recipient_hash,),
    )
    return [OutboxItem.from_row(r) for r in rows]


def claim_outbox(conn: Conn, outbox_id: str, at: str) -> None:
    conn.execute(
        "UPDATE outbox SET state = 'executing', attempts = attempts + 1, updated_at = ? "
        "WHERE outbox_id = ?",
        (at, outbox_id),
    )


def release_outbox(conn: Conn, outbox_id: str, *, at: str, reason: str) -> None:
    """Give back a claim that was not used, so it does not count as an attempt."""
    conn.execute(
        "UPDATE outbox SET state = 'approved', attempts = attempts - 1, last_reason = ?, "
        "updated_at = ? WHERE outbox_id = ? AND state = 'executing'",
        (reason, at, outbox_id),
    )


def set_outbox_state(
    conn: Conn,
    outbox_id: str,
    state: str,
    *,
    at: str,
    reason: str | None = None,
    external_ref: str | None = None,
) -> None:
    conn.execute(
        "UPDATE outbox SET state = ?, last_reason = ?, "
        "external_ref = COALESCE(?, external_ref), updated_at = ? WHERE outbox_id = ?",
        (state, reason, external_ref, at, outbox_id),
    )


# ---------------------------------------------------------------- owner notifications


def insert_notification(conn: Conn, *, kind: str, subject_id: str, message: str, at: str) -> None:
    conn.execute(
        "INSERT INTO owner_notifications (kind, subject_id, message, created_at) "
        "VALUES (?, ?, ?, ?)",
        (kind, subject_id, message, at),
    )


def first_notified(conn: Conn, kind: str) -> list[str]:
    """When the owner was first told this, once per subject."""
    rows = conn.execute(
        "SELECT MIN(created_at) FROM owner_notifications WHERE kind = ? GROUP BY subject_id",
        (kind,),
    )
    return [r[0] for r in rows]


def list_notifications(conn: Conn) -> list[tuple[str, str, str]]:
    rows = conn.execute(
        "SELECT kind, subject_id, message FROM owner_notifications ORDER BY notification_id"
    )
    return [(r["kind"], r["subject_id"], r["message"]) for r in rows]


# ---------------------------------------------------------------- memory


def insert_memory(conn: Conn, row: MemoryRow) -> None:
    conn.execute(
        "INSERT INTO memory_entries (entry_id, scope, subject_id, source_kind, source_ref, "
        "trusted, content, created_at, expires_at, said_at, said_in) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row.entry_id,
            row.scope,
            row.subject_id,
            row.source_kind,
            row.source_ref,
            row.trusted,
            row.content,
            row.created_at,
            row.expires_at,
            row.said_at,
            row.said_in,
        ),
    )


def supersede_memory(conn: Conn, old_id: str, new: MemoryRow) -> bool:
    """Only replaces a current entry about the same subject."""
    cur = conn.execute(
        "UPDATE memory_entries SET superseded_by = ? WHERE entry_id = ? AND scope = ? "
        "AND subject_id = ? AND superseded_by IS NULL AND forgotten_at IS NULL",
        (new.entry_id, old_id, new.scope, new.subject_id),
    )
    return cur.rowcount == 1


def current_memory(conn: Conn, scope: str, subject_id: str, now: str) -> list[MemoryRow]:
    rows = conn.execute(
        "SELECT * FROM memory_entries WHERE scope = ? AND subject_id = ? "
        "AND superseded_by IS NULL AND forgotten_at IS NULL "
        "AND (expires_at IS NULL OR expires_at > ?) ORDER BY seq",
        (scope, subject_id, now),
    )
    return [MemoryRow.from_row(r) for r in rows]


def forget_memory(conn: Conn, scope: str, subject_id: str, at: str) -> int:
    cur = conn.execute(
        "UPDATE memory_entries SET content = NULL, forgotten_at = ? "
        "WHERE scope = ? AND subject_id = ? AND forgotten_at IS NULL",
        (at, scope, subject_id),
    )
    return cur.rowcount


def forget_memory_entry(conn: Conn, entry_id: str, scope: str, at: str) -> bool:
    cur = conn.execute(
        "UPDATE memory_entries SET content = NULL, forgotten_at = ? "
        "WHERE entry_id = ? AND scope = ? AND forgotten_at IS NULL",
        (at, entry_id, scope),
    )
    return cur.rowcount == 1


# ---------------------------------------------------------------- traces


def insert_trace(
    conn: Conn,
    *,
    trace_id: str,
    event_id: str | None,
    session_id: str,
    at: str,
    component: str,
    action: str,
    result: str,
    reason: str,
    rule_id: str | None,
    details_json: str,
) -> None:
    conn.execute(
        "INSERT INTO traces (trace_id, event_id, session_id, at, component, action, result, "
        "reason, rule_id, details_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            trace_id,
            event_id,
            session_id,
            at,
            component,
            action,
            result,
            reason,
            rule_id,
            details_json,
        ),
    )


def list_traces(conn: Conn, trace_id: str | None = None) -> list[TraceRow]:
    rows = conn.execute(
        "SELECT * FROM traces WHERE ? IS NULL OR trace_id = ? ORDER BY seq", (trace_id, trace_id)
    )
    return [TraceRow.from_row(r) for r in rows]


def contact_history(conn: Conn, session_id: str, contact_id: str) -> list[OutboxItem]:
    rows = conn.execute(
        "SELECT * FROM outbox WHERE session_id = ? AND contact_id = ? ORDER BY seq",
        (session_id, contact_id),
    )
    return [OutboxItem.from_row(r) for r in rows]


# ---------------------------------------------------------------- model usage


def committed_microusd(conn: Conn) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN state IN ('reserved', 'unknown') "
        "THEN reserved_microusd ELSE cost_microusd END), 0) AS total FROM model_calls"
    ).fetchone()
    return int(row["total"])


def reserve_call(
    conn: Conn,
    *,
    call_id: str,
    session_id: str,
    agent: str,
    model: str,
    reserved_microusd: int,
    trace_id: str,
    task_id: str | None = None,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO model_calls (call_id, session_id, agent, model, state, reserved_microusd, "
        "trace_id, task_id, created_at) VALUES (?, ?, ?, ?, 'reserved', ?, ?, ?, ?)",
        (call_id, session_id, agent, model, reserved_microusd, trace_id, task_id, at),
    )


def finish_call(
    conn: Conn,
    call_id: str,
    *,
    state: str,
    at: str,
    cost_microusd: int = 0,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> None:
    conn.execute(
        "UPDATE model_calls SET state = ?, cost_microusd = ?, input_tokens = ?, "
        "output_tokens = ?, finished_at = ? WHERE call_id = ?",
        (state, cost_microusd, input_tokens, output_tokens, at, call_id),
    )


# ---------------------------------------------------------------- counts for status


def count_by_state(conn: Conn) -> dict[str, dict[str, int]]:
    queries = {
        "inbox": "SELECT status AS s, COUNT(*) AS n FROM inbox GROUP BY status",
        "outbox": "SELECT state AS s, COUNT(*) AS n FROM outbox GROUP BY state",
        "holds": "SELECT state AS s, COUNT(*) AS n FROM contact_holds GROUP BY state",
        "approvals": "SELECT state AS s, COUNT(*) AS n FROM approvals GROUP BY state",
    }
    return {name: {r["s"]: r["n"] for r in conn.execute(sql)} for name, sql in queries.items()}
