"""Append-only execution traces, mirrored to structured logs."""

import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fieldline_operator.common import Clock, canonical_json, iso
from fieldline_operator.observability.redaction import redact
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database

SYSTEM_SESSION = "system"
log = logging.getLogger("fieldline")


@dataclass(frozen=True)
class TraceContext:
    """What every record of one causal chain shares."""

    trace_id: str
    session_id: str = SYSTEM_SESSION
    event_id: str | None = None


class Tracer:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def record(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        component: str,
        action: str,
        result: str,
        reason: str,
        *,
        rule_id: str | None = None,
        **details: Any,
    ) -> None:
        """Written in the caller's transaction, so a trace exists exactly when its effect does."""
        safe_reason = redact(reason)
        safe_details = redact(details)
        repo.insert_trace(
            conn,
            trace_id=ctx.trace_id,
            event_id=ctx.event_id,
            session_id=ctx.session_id,
            at=iso(self._clock.now()),
            component=component,
            action=action,
            result=result,
            reason=safe_reason,
            rule_id=rule_id,
            details_json=canonical_json(safe_details),
        )
        log.info(
            action,
            extra={
                "fields": {
                    "trace_id": ctx.trace_id,
                    "event_id": ctx.event_id,
                    "session_id": ctx.session_id,
                    "component": component,
                    "result": result,
                    "reason": safe_reason,
                    "rule_id": rule_id,
                }
            },
        )


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "at": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "action": redact(record.getMessage()),
            **getattr(record, "fields", {}),
        }
        return json.dumps(entry, ensure_ascii=False)


def configure_logging(level: str) -> None:
    """JSON lines on stderr. Stdout stays free for the MCP stdio transport."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    log.handlers[:] = [handler]
    log.setLevel(level)
    log.propagate = False


def export_jsonl(db: Database, path: Path) -> int:
    with db.read() as conn:
        rows = repo.list_traces(conn)
    lines = []
    for row in rows:
        record = {k: v for k, v in vars(row).items() if k != "details_json"}
        lines.append(canonical_json({**record, "details": json.loads(row.details_json)}))
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return len(rows)
