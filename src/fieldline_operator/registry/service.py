"""Runtime registry: versioned entries in SQLite, changed only through an owner approval."""

import json
import sqlite3
from pathlib import Path

from fieldline_operator.common import Clock, canonical_json, iso, new_id
from fieldline_operator.memory import lessons
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import RegistryChange, RegistryEntry
from fieldline_operator.registry.catalog import (
    KINDS,
    Catalog,
    Entry,
    RegistryError,
    entry_hash,
    load_entries,
    validate_entry,
)


class RegistryService:
    def __init__(self, registry_dir: Path, clock: Clock) -> None:
        self._dir = registry_dir
        self._clock = clock

    def catalog(self, conn: sqlite3.Connection) -> Catalog:
        entries: dict[str, dict[str, Entry]] = {kind: {} for kind in KINDS}
        for row in repo.current_entries(conn):
            entries[row.kind][row.entry_id] = json.loads(row.content_json)
        return Catalog(entries, lessons.avoided_claims(conn))

    def bootstrap(self, conn: sqlite3.Connection) -> int:
        """First start only: the reviewed seed files become version 1."""
        if repo.current_entries(conn):
            return 0
        loaded = load_entries(self._dir)
        Catalog(loaded)
        count = 0
        for kind, entries in loaded.items():
            for entry in entries.values():
                self._insert(conn, kind, entry, version=1, source="seed")
                count += 1
        return count

    def seed_differences(self, conn: sqlite3.Connection) -> list[tuple[str, Entry]]:
        """Seed entries that differ from the version in force. They need an approval to apply."""
        current = {(r.kind, r.entry_id): r.sha256 for r in repo.current_entries(conn)}
        return [
            (kind, entry)
            for kind, entries in load_entries(self._dir).items()
            for entry in entries.values()
            if current.get((kind, entry["id"])) != entry_hash(entry)
        ]

    def propose(self, conn: sqlite3.Connection, kind: str, entry: Entry) -> RegistryChange | None:
        """Record a validated change. None means this exact change was already proposed."""
        validate_entry(self._dir / "schemas", kind, entry)
        self.catalog(conn).with_entry(kind, entry)
        change = RegistryChange(
            change_id=new_id("chg"),
            kind=kind,
            entry_id=entry["id"],
            base_version=self._version(conn, kind, entry["id"]),
            content_json=canonical_json(entry),
            sha256=entry_hash(entry),
            state="pending",
        )
        inserted = repo.insert_change(conn, change, iso(self._clock.now()))
        return change if inserted else None

    def apply(self, conn: sqlite3.Connection, change_id: str) -> RegistryEntry:
        """Put an approved change in force, re-checked against the registry as it is now."""
        change = repo.get_change(conn, change_id)
        if change is None or change.state != "pending":
            raise RegistryError(f"change {change_id} is not pending")
        if self._version(conn, change.kind, change.entry_id) != change.base_version:
            raise RegistryError(f"{change.kind} {change.entry_id} changed since this was proposed")
        entry: Entry = json.loads(change.content_json)
        self.catalog(conn).with_entry(change.kind, entry)
        row = self._insert(
            conn, change.kind, entry, version=change.base_version + 1, source=change_id
        )
        repo.set_change_state(conn, change_id, "applied")
        return row

    @staticmethod
    def _version(conn: sqlite3.Connection, kind: str, entry_id: str) -> int:
        for row in repo.current_entries(conn):
            if (row.kind, row.entry_id) == (kind, entry_id):
                return row.version
        return 0

    def _insert(
        self, conn: sqlite3.Connection, kind: str, entry: Entry, *, version: int, source: str
    ) -> RegistryEntry:
        row = RegistryEntry(kind, entry["id"], version, canonical_json(entry), entry_hash(entry))
        repo.insert_entry(conn, row, source=source, at=iso(self._clock.now()))
        return row
