"""Memory about sessions and contacts. Product facts are not memory: see context/."""

import sqlite3
from datetime import datetime
from enum import StrEnum

from fieldline_operator.common import Clock, iso, new_id
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import MemoryRow


class Scope(StrEnum):
    SESSION = "session"
    CONTACT = "contact"
    PRODUCT = "product"
    CLAIM = "claim"
    HISTORY = "history"


class Source(StrEnum):
    OWNER = "owner"
    SYSTEM = "system"
    SESSION_BRIEF = "session_brief"
    PROSPECT = "prospect"
    MODEL = "model"


WRITABLE = frozenset({Scope.SESSION, Scope.CONTACT})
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
    ) -> MemoryRow:
        """Append an entry. What a prospect or a model says is marked untrusted, always."""
        if scope not in WRITABLE:
            raise MemoryScopeError(f"{scope} facts come from the registry or the records only")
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
        )
        if replaces and not repo.supersede_memory(conn, replaces, row):
            raise MemoryScopeError(f"{replaces} is not a current entry about this subject")
        repo.insert_memory(conn, row)
        return row

    def current(self, conn: sqlite3.Connection, scope: Scope, subject_id: str) -> list[MemoryRow]:
        return repo.current_memory(conn, scope, subject_id, iso(self._clock.now()))

    def forget_contact(self, conn: sqlite3.Connection, contact_id: str) -> int:
        """Erase what we remember about a person, and the stored text of their events.

        The entries stay as empty tombstones, and an opt-out always survives.
        """
        repo.erase_event_payloads(conn, contact_id)
        return repo.forget_memory(conn, Scope.CONTACT, contact_id, iso(self._clock.now()))
