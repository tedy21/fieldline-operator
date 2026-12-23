"""The global stop. It is stored, so a restart does not clear it."""

import sqlite3
from pathlib import Path

from fieldline_operator.common import Clock, iso
from fieldline_operator.persistence import repositories as repo


class KillSwitch:
    """Stopped when the database flag is set or a file named KILL exists in the home folder.

    The file lets a person stop the operator by hand, without this program.
    """

    def __init__(self, home: Path, clock: Clock) -> None:
        self._file = home / "KILL"
        self._clock = clock

    def is_stopped(self, conn: sqlite3.Connection) -> bool:
        return self._file.exists() or bool(repo.get_system_state(conn).stopped)

    def stop(self, conn: sqlite3.Connection, *, by: str, reason: str) -> None:
        repo.set_stopped(conn, stopped=True, at=iso(self._clock.now()), by=by, reason=reason)

    def write_file(self) -> None:
        self._file.touch()

    def resume(self, conn: sqlite3.Connection, *, by: str, reason: str) -> None:
        repo.set_stopped(conn, stopped=False, at=iso(self._clock.now()), by=by, reason=reason)
        self._file.unlink(missing_ok=True)
