"""Where LangGraph keeps its place: `graph.db`, beside the operator's own database.

It is a separate file on purpose. Nothing in it is a business fact, so it is in no backup, and
deleting it while the operator is off loses only the place: the flow then starts at its first node
again and reads from `operator.db` what is still to do. For the same reason a damaged file is put
aside and a new one begun, instead of stopping the operator.
"""

import sqlite3
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver

from fieldline_operator.persistence.db import BUSY_TIMEOUT_MS

_PARTS = ("", "-wal", "-shm")


class Checkpoints:
    """Opened at the first use, so that the owner's commands never touch the file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._saver: SqliteSaver | None = None

    def saver(self) -> SqliteSaver:
        if self._saver is None:
            conn = sqlite3.connect(
                self.path, check_same_thread=False, timeout=BUSY_TIMEOUT_MS / 1000
            )
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = FULL")
                # Plain values only: a file that somebody changed must not create other objects.
                serde = JsonPlusSerializer(pickle_fallback=False, allowed_msgpack_modules=None)
                saver = SqliteSaver(conn, serde=serde)
                saver.setup()
            except BaseException:
                conn.close()
                raise
            self._saver = saver
        return self._saver

    def damaged(self) -> bool:
        """Is this file broken? A file that is only busy, or a full disk, is not."""
        if not self.path.exists():
            return False
        try:
            conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_MS / 1000)
            try:
                return bool(conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok")
            finally:
                conn.close()
        except sqlite3.OperationalError:
            return False
        except sqlite3.DatabaseError:
            return True

    def set_aside(self) -> Path:
        """Keep the damaged file for a look, and let the next use begin a new one."""
        self.close()
        aside = self.path.with_name(self.path.name + ".damaged")
        for part in _PARTS:
            source = self.path.with_name(self.path.name + part)
            target = aside.with_name(aside.name + part)
            target.unlink(missing_ok=True)
            if source.exists():
                source.replace(target)
        return aside

    def forget(self, thread_id: str) -> None:
        self.saver().delete_thread(thread_id)

    def threads(self) -> dict[str, datetime | None]:
        """Every thread and when it last moved, in real time. None if that cannot be read."""
        saver = self.saver()
        rows = saver.conn.execute(
            "SELECT thread_id, MAX(checkpoint_id) FROM checkpoints GROUP BY thread_id"
        ).fetchall()
        return {thread_id: _moment(checkpoint_id) for thread_id, checkpoint_id in rows}

    def prune(self, thread_ids: Collection[str]) -> int:
        """Delete these threads and give the space back. Returns the bytes that were freed."""
        before = self.size()
        for thread_id in thread_ids:
            self.forget(thread_id)
        conn = self.saver().conn
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return before - self.size()

    def size(self) -> int:
        files = (self.path.with_name(self.path.name + part) for part in _PARTS)
        return sum(file.stat().st_size for file in files if file.exists())

    def close(self) -> None:
        if self._saver is not None:
            self._saver.conn.close()
            self._saver = None


def _moment(checkpoint_id: str) -> datetime | None:
    """LangGraph's checkpoint ids are UUIDs of version 6, which begin with their time."""
    try:
        value = UUID(checkpoint_id)
    except ValueError:
        return None
    if value.version != 6:
        return None
    ticks = (value.int >> 80) << 12 | (value.int >> 64) & 0xFFF
    return datetime(1582, 10, 15, tzinfo=UTC) + timedelta(microseconds=ticks // 10)
