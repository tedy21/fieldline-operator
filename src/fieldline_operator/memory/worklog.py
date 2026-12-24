"""Work memory: which kinds of agent work keep failing in this operator, and why.

Agents get the note for their own kind of task through their context recipe. A note says how often
and which check failed, never what a person wrote. It changes no rule, claim, price or template.
"""

import json
import sqlite3
from typing import Any

from fieldline_operator.common import canonical_json
from fieldline_operator.memory.service import Memory, Scope, Source

TELL_OWNER_AT = 3  # one failure is an accident; the owner hears about a pattern


def subject(kind: str) -> str:
    return f"task-failures:{kind}"


def note_failure(
    conn: sqlite3.Connection, memory: Memory, kind: str, error: str, task_id: str
) -> int:
    """Count one task that failed for good. Returns the total for this kind."""
    current = memory.current(conn, Scope.WORK, subject(kind))
    known: dict[str, Any] = json.loads(current[-1].content or "{}") if current else {}
    # Only our own words before the colon: the rest may quote an answer.
    reasons = {**known.get("reasons", {})}
    reason = error.partition(":")[0]
    reasons[reason] = reasons.get(reason, 0) + 1
    total = sum(reasons.values())
    memory.replace(
        conn,
        scope=Scope.WORK,
        subject_id=subject(kind),
        source=Source.SYSTEM,
        source_ref=f"task:{task_id}",
        content=canonical_json({"task": kind, "failed": total, "reasons": reasons}),
    )
    return total
