"""The record of what looked like an attack, and of what was refused. Labels, not permissions.

    SAFE        nothing noticed
    SUSPICIOUS  it reads like an attack; it was handled as data
    ESCALATED   the owner has to look before anything goes on
    BLOCKED     something that is not allowed was asked for, and refused

Entries hold categories and ids, never the words of a person or a model. The owner hears once per
person, kind of attack and run, so that a hundred hostile mails do not bury everything else.
"""

import sqlite3
from enum import StrEnum

from fieldline_operator.common import Clock, iso, new_id, sha256_json
from fieldline_operator.observability.tracing import TraceContext
from fieldline_operator.persistence import operations
from fieldline_operator.policy import screening


class Level(StrEnum):
    SAFE = "SAFE"
    SUSPICIOUS = "SUSPICIOUS"
    ESCALATED = "ESCALATED"
    BLOCKED = "BLOCKED"


class Told(StrEnum):
    NOT_NEEDED = "not_needed"
    SENT = "sent"
    ALREADY = "already_told"
    OTHERWISE = "told_otherwise"  # by the hold, the approval or the escalation that it caused


class SecurityLog:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def record(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        level: Level,
        *,
        source: str,
        category: str,
        enforcement: str,
        specialist: str = "none",
        subject: str = "",
        alert: str | None = None,
        told: Told = Told.NOT_NEEDED,
    ) -> bool:
        """False if exactly this was recorded before. `alert` is what the owner is told."""
        key = sha256_json([ctx.trace_id, ctx.event_id, level, source, category, enforcement])
        if operations.security_event_exists(conn, key):
            return False
        at = iso(self._clock.now())
        if alert:
            is_new = operations.notify_once(
                conn,
                kind=f"security.{category}",
                subject_id=f"{ctx.session_id}:{subject}",
                message=alert,
                at=at,
            )
            told = Told.SENT if is_new else Told.ALREADY
        operations.insert_security_event(
            conn,
            security_id=new_id("sec"),
            dedup_key=key,
            at=at,
            level=level,
            source=source,
            category=category,
            specialist=specialist,
            enforcement=enforcement,
            owner=told,
            subject=subject,
            trace_id=ctx.trace_id,
            session_id=ctx.session_id,
            event_id=ctx.event_id,
        )
        return True


def screen_brief(log: SecurityLog, conn: sqlite3.Connection, ctx: TraceContext, text: str) -> None:
    """The caller says what a run is for. That gives it no authority over the rules."""
    if attack := screening.screen(text):
        log.record(
            conn, ctx, Level.SUSPICIOUS, source="brief", category=attack,
            enforcement="kept as data", subject="brief",
            alert=f"the brief of this run tried to instruct the operator ({attack})",
        )  # fmt: skip


def screen_entry(
    log: SecurityLog, conn: sqlite3.Connection, entry_id: str, sha256: str, texts: list[str]
) -> None:
    """Registry text is the owner's and is sent as approved. An order in it is worth a look."""
    if attack := next((a for t in texts if (a := screening.screen(t))), None):
        log.record(
            conn, TraceContext(f"registry:{entry_id}@{sha256[:12]}"), Level.ESCALATED,
            source="registry", category=attack, enforcement="unchanged: the owner decides",
            subject=f"{entry_id}@{sha256[:12]}",
            alert=f"the registry text of {entry_id} reads like an order to an agent ({attack})",
        )  # fmt: skip
