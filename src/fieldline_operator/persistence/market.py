"""Rows of the market tables: events, actions and facts of one run."""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from fieldline_operator.common import canonical_json

Json = dict[str, Any]
OPT_OUT = "opt_out"


@dataclass(frozen=True)
class Case:
    session_id: str
    event_id: str
    kind: str
    lead_id: str
    person_id: str
    payload: Json
    state: str
    outcome: str


@dataclass(frozen=True)
class Action:
    action_key: str
    event_id: str
    tool: str
    arguments: Json
    rule: str
    state: str
    answer: Json | None
    attempts: int


def insert_case(
    conn: sqlite3.Connection,
    session_id: str,
    event_id: str,
    kind: str,
    payload: Json,
    at: str,
    *,
    lead_id: str = "",
    person_id: str = "",
) -> bool:
    done = conn.execute(
        "INSERT INTO market_cases (session_id, event_id, kind, lead_id, person_id, payload_json, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (session_id, event_id, kind, lead_id, person_id, canonical_json(payload), at, at),
    )
    return done.rowcount == 1


def _case(row: sqlite3.Row) -> Case:
    # The column `answer_json` is not used: what a caller was told first is in `first_answers`.
    return Case(
        row["session_id"], row["event_id"], row["kind"], row["lead_id"], row["person_id"],
        json.loads(row["payload_json"]), row["state"], row["outcome"],
    )  # fmt: skip


def get_case(conn: sqlite3.Connection, session_id: str, event_id: str) -> Case | None:
    row = conn.execute(
        "SELECT * FROM market_cases WHERE session_id = ? AND event_id = ?", (session_id, event_id)
    ).fetchone()
    return _case(row) if row else None


def list_cases(conn: sqlite3.Connection, session_id: str, state: str | None = None) -> list[Case]:
    rows = conn.execute(
        "SELECT * FROM market_cases WHERE session_id = ? AND (? IS NULL OR state = ?) "
        "ORDER BY rowid",
        (session_id, state, state),
    )
    return [_case(r) for r in rows]


def finish_case(
    conn: sqlite3.Connection, session_id: str, event_id: str, *, state: str, outcome: str, at: str
) -> None:
    conn.execute(
        "UPDATE market_cases SET state = ?, outcome = ?, updated_at = ? "
        "WHERE session_id = ? AND event_id = ?",
        (state, outcome, at, session_id, event_id),
    )


def get_action(conn: sqlite3.Connection, session_id: str, key: str) -> Action | None:
    row = conn.execute(
        "SELECT * FROM market_actions WHERE session_id = ? AND action_key = ?", (session_id, key)
    ).fetchone()
    return _action(row) if row else None


def _action(row: sqlite3.Row) -> Action:
    answer = json.loads(row["answer_json"]) if row["answer_json"] else None
    return Action(
        row["action_key"], row["event_id"], row["tool"], json.loads(row["arguments_json"]),
        row["rule"], row["state"], answer, row["attempts"],
    )  # fmt: skip


def list_actions(
    conn: sqlite3.Connection, session_id: str, tool: str | None = None
) -> list[Action]:
    rows = conn.execute(
        "SELECT * FROM market_actions WHERE session_id = ? AND (? IS NULL OR tool = ?) "
        "ORDER BY rowid",
        (session_id, tool, tool),
    )
    return [_action(r) for r in rows]


def action_leaves(
    conn: sqlite3.Connection,
    session_id: str,
    key: str,
    *,
    event_id: str,
    tool: str,
    arguments: Json,
    rule: str,
    at: str,
) -> None:
    """In a transaction of its own, before the request. Arguments change only if nothing left."""
    conn.execute(
        "INSERT INTO market_actions (session_id, action_key, event_id, tool, arguments_json, rule, "
        "state, attempts, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'leaving', 1, ?, ?) "
        "ON CONFLICT (session_id, action_key) DO UPDATE SET state = 'leaving', "
        "attempts = attempts + 1, updated_at = excluded.updated_at, rule = excluded.rule, "
        "arguments_json = CASE WHEN market_actions.state = 'not_sent' "
        "THEN excluded.arguments_json ELSE market_actions.arguments_json END",
        (session_id, key, event_id, tool, canonical_json(arguments), rule, at, at),
    )


def action_ends(
    conn: sqlite3.Connection, session_id: str, key: str, *, state: str, answer: Json | None, at: str
) -> None:
    conn.execute(
        "UPDATE market_actions SET state = ?, answer_json = ?, updated_at = ? "
        "WHERE session_id = ? AND action_key = ?",
        (state, canonical_json(answer) if answer is not None else None, at, session_id, key),
    )


def put_fact(
    conn: sqlite3.Connection,
    session_id: str,
    kind: str,
    subject: str,
    value: Any,
    source: str,
    at: str,
) -> bool:
    """False if this is what we knew already. An opt-out is written once and never replaced."""
    old = conn.execute(
        "SELECT seq, value_json FROM market_facts WHERE session_id = ? AND kind = ? "
        "AND subject = ? AND replaced_by IS NULL",
        (session_id, kind, subject),
    ).fetchone()
    text = canonical_json(value)
    if old and (kind == OPT_OUT or old["value_json"] == text):
        return False
    new = conn.execute(
        "INSERT INTO market_facts (session_id, kind, subject, value_json, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, kind, subject, text, source, at),
    )
    if old:
        conn.execute(
            "UPDATE market_facts SET replaced_by = ? WHERE seq = ?", (new.lastrowid, old["seq"])
        )
    return True


def count_versions(conn: sqlite3.Connection, session_id: str, kind: str, subject: str) -> int:
    found = conn.execute(
        "SELECT count(*) FROM market_facts WHERE session_id = ? AND kind = ? AND subject = ?",
        (session_id, kind, subject),
    ).fetchone()
    return int(found[0])


def unsettled_actions(conn: sqlite3.Connection, session_id: str) -> list[str]:
    """They left, and nobody knows what became of them. A question to a person changes nothing."""
    return [
        f"market:{a.action_key}" for a in list_actions(conn, session_id)
        if a.state == "leaving" and a.tool != "ask_person"
    ]  # fmt: skip


def facts(conn: sqlite3.Connection, session_id: str, kind: str) -> dict[str, Any]:
    """What counts now, by subject, in the order in which it was learned."""
    rows = conn.execute(
        "SELECT subject, value_json FROM market_facts "
        "WHERE session_id = ? AND kind = ? AND replaced_by IS NULL ORDER BY seq",
        (session_id, kind),
    )
    return {r["subject"]: json.loads(r["value_json"]) for r in rows}
