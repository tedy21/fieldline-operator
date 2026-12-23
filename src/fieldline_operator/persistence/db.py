"""SQLite connections, transactions and versioned migrations."""

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

BUSY_TIMEOUT_MS = 5000


class MigrationError(RuntimeError):
    """The database and the code disagree about the schema."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def packaged_migrations() -> list[Migration]:
    folder = resources.files("fieldline_operator.persistence") / "migrations"
    found = [
        Migration(int(item.name.split("_", 1)[0]), item.name, item.read_text(encoding="utf-8"))
        for item in folder.iterdir()
        if item.name.endswith(".sql")
    ]
    return sorted(found, key=lambda m: m.version)


class Database:
    """One SQLite file. Every transaction uses its own connection, so there is no shared
    connection state between threads and nothing half-open survives an exception."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """A write transaction: all of it commits, or none of it does."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """A consistent read-only snapshot."""
        conn = self._connect()
        try:
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")
            yield conn
        finally:
            conn.close()

    def backup(self, target: Path) -> None:
        """A consistent copy, safe while the operator is running."""
        if target.exists():
            raise FileExistsError(target)
        source = self._connect()
        try:
            copy = sqlite3.connect(target)
            try:
                source.backup(copy)
            finally:
                copy.close()
        finally:
            source.close()

    def migrate(self, migrations: list[Migration] | None = None) -> list[int]:
        """Apply missing migrations in order and return the versions applied now."""
        wanted = packaged_migrations() if migrations is None else migrations
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL, sha256 TEXT NOT NULL, "
                "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            applied = {
                row["version"]: row["sha256"]
                for row in conn.execute("SELECT version, sha256 FROM schema_migrations")
            }
            unknown = set(applied) - {m.version for m in wanted}
            if unknown:
                raise MigrationError(f"database is newer than the code: {sorted(unknown)}")
            done = []
            for migration in wanted:
                if migration.version in applied:
                    if applied[migration.version] != migration.sha256:
                        raise MigrationError(f"{migration.name} changed after it was applied")
                    continue
                self._apply(conn, migration)
                done.append(migration.version)
            return done
        finally:
            conn.close()

    @staticmethod
    def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
        try:
            # executescript runs the explicit BEGIN; the version row joins that transaction.
            conn.executescript("BEGIN IMMEDIATE;\n" + migration.sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, sha256) VALUES (?, ?, ?)",
                (migration.version, migration.name, migration.sha256),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(f"{migration.name} failed: {exc}") from exc
