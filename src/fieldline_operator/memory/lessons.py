"""Business memory: what the owner corrected, and what later work must do differently."""

import json
import sqlite3

from fieldline_operator.persistence import repositories as repo

SUBJECT = "owner-corrections"
_FAR_PAST = ""  # corrections never expire; only the owner takes one back


def avoided_claims(conn: sqlite3.Connection) -> frozenset[str]:
    rows = repo.current_memory(conn, "business", SUBJECT, _FAR_PAST)
    return frozenset(c for row in rows for c in json.loads(row.content or "{}").get("avoid", []))
