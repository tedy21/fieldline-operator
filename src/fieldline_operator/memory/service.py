"""What the operator remembers, by scope.

    contact   what one person said (untrusted)       session   the brief of one run
    work      how the operator last ran (trusted)    business  what the owner corrected (trusted)

Product facts are not memory: they come from the registry only.
"""

import sqlite3
from datetime import datetime
from enum import StrEnum

from fieldline_operator.common import Clock, iso, new_id
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.records import MemoryRow


class Scope(StrEnum):
    SESSION = "session"
    CONTACT = "contact"
    WORK = "work"
    BUSINESS = "business"
    PRODUCT = "product"
    CLAIM = "claim"
    HISTORY = "history"


class Source(StrEnum):
    OWNER = "owner"
    SYSTEM = "system"
    SESSION_BRIEF = "session_brief"
    PROSPECT = "prospect"
    MODEL = "model"


WRITABLE = frozenset({Scope.SESSION, Scope.CONTACT, Scope.WORK, Scope.BUSINESS})
TRUSTED = frozenset({Source.OWNER, Source.SYSTEM})


class MemoryScopeError(ValueError):
    """The scope is read-only, or the entry to replace is not there."""


class Memory:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def write(
        self,
        conn: sqlite3.Connection,
        *,
        scope: Scope,
        subject_id: str,
        source: Source,
        source_ref: str,
        content: str,
        expires_at: datetime | None = None,
        replaces: str | None = None,
        said_at: str | None = None,
        said_in: str | None = None,
    ) -> MemoryRow:
        """Append an entry. What a prospect or a model says is marked untrusted, always."""
        if scope not in WRITABLE:
            raise MemoryScopeError(f"{scope} facts come from the registry or the records only")
        if scope in (Scope.WORK, Scope.BUSINESS) and source not in TRUSTED:
            raise MemoryScopeError(f"{source} may not write {scope} memory")
        row = MemoryRow(
            entry_id=new_id("mem"),
            scope=scope,
            subject_id=subject_id,
            source_kind=source,
            source_ref=source_ref,
            trusted=int(source in TRUSTED),
            content=content,
            created_at=iso(self._clock.now()),
            expires_at=iso(expires_at) if expires_at else None,
            said_at=said_at,
            said_in=said_in,
        )
        if replaces and not repo.supersede_memory(conn, replaces, row):
            raise MemoryScopeError(f"{replaces} is not a current entry about this subject")
        repo.insert_memory(conn, row)
        return row

    def current(self, conn: sqlite3.Connection, scope: Scope, subject_id: str) -> list[MemoryRow]:
        return repo.current_memory(conn, scope, subject_id, iso(self._clock.now()))

    def conversation(self, conn: sqlite3.Connection, contact_id: str) -> list[MemoryRow]:
        """What this person wrote, in the order in which it was said.

        Inside one session its clock decides, so a message that arrives late takes its real place.
        Two sessions can have two virtual clocks. One runs after the other, so they stay in the
        order in which they arrived.
        """
        rows = [
            r
            for r in self.current(conn, Scope.CONTACT, contact_id)
            if r.source_kind == Source.PROSPECT
        ]
        sessions = list(dict.fromkeys(r.said_in for r in rows))
        return sorted(rows, key=lambda r: (sessions.index(r.said_in), r.said_at or r.created_at))

    def replace(
        self,
        conn: sqlite3.Connection,
        *,
        scope: Scope,
        subject_id: str,
        source: Source,
        source_ref: str,
        content: str,
    ) -> MemoryRow:
        """Write the newest version of a fact. Older ones stay in the table, but are not current."""
        old = self.current(conn, scope, subject_id)
        return self.write(
            conn,
            scope=scope,
            subject_id=subject_id,
            source=source,
            source_ref=source_ref,
            content=content,
            replaces=old[-1].entry_id if old else None,
        )

    def forget_entry(self, conn: sqlite3.Connection, scope: Scope, entry_id: str) -> bool:
        return repo.forget_memory_entry(conn, entry_id, scope, iso(self._clock.now()))

    def forget_contact(self, conn: sqlite3.Connection, contact_id: str) -> int:
        """Erase what we remember about a person, their stored events and their task records.

        The entries stay as empty tombstones, and an opt-out always survives.
        """
        repo.erase_event_payloads(conn, contact_id)
        workflow.erase_contact_texts(conn, contact_id)
        return repo.forget_memory(conn, Scope.CONTACT, contact_id, iso(self._clock.now()))
