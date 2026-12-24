"""The global stop, and the gate that every action passes on its way out.

A stop is stored, so a restart does not clear it. The gate lets a stop wait for a request that is
already under way, also if that request belongs to another process.
"""

import fcntl
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fieldline_operator.common import Clock, iso
from fieldline_operator.persistence import repositories as repo

_POLL_S = 0.02


class KillSwitch:
    """Stopped when the database flag is set or a file named KILL exists in the home folder.

    The file lets a person stop the operator by hand, without this program.
    """

    def __init__(self, home: Path, clock: Clock) -> None:
        self._file = home / "KILL"
        self._clock = clock

    def is_stopped(self, conn: sqlite3.Connection) -> bool:
        return self._file.exists() or self.is_recorded(conn)

    def is_recorded(self, conn: sqlite3.Connection) -> bool:
        """False while only the file says so."""
        return bool(repo.get_system_state(conn).stopped)

    def stop(self, conn: sqlite3.Connection, *, by: str, reason: str) -> None:
        repo.set_stopped(conn, stopped=True, at=iso(self._clock.now()), by=by, reason=reason)

    def write_file(self) -> None:
        self._file.touch()

    def resume(self, conn: sqlite3.Connection, *, by: str, reason: str) -> None:
        """The stop must be recorded before: if this transaction fails, the file is gone."""
        repo.set_stopped(conn, stopped=False, at=iso(self._clock.now()), by=by, reason=reason)
        self._file.unlink(missing_ok=True)


class WriteGate:
    """Held by whoever hands an action over. The system opens it when that process dies."""

    def __init__(self, home: Path) -> None:
        self._path = home / "write.lock"
        self._mine = threading.RLock()
        self._held = False

    @contextmanager
    def hold(self) -> Iterator[None]:
        with self._mine, self._path.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self._held = True
            try:
                yield
            finally:
                self._held = False

    def wait(self, timeout_s: float) -> bool:
        """Wait until nothing is being handed over. False if something still is."""
        until = time.monotonic() + max(0.0, timeout_s)
        if not self._mine.acquire(timeout=max(0.0, timeout_s)):
            return False
        try:
            if self._held:  # by this very thread, so waiting would never end
                return False
            with self._path.open("a") as handle:
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        if time.monotonic() >= until:
                            return False
                        time.sleep(_POLL_S)
                    else:
                        return True
        finally:
            self._mine.release()
