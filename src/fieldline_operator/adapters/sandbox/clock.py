"""Simulated time from a file, so that days can pass in a running operator."""

from datetime import UTC, datetime
from pathlib import Path


class FileClock:
    def __init__(self, path: Path) -> None:
        self._path = path

    def now(self) -> datetime:
        """An unreadable time is an error: a wrong date could send follow-ups to everyone."""
        moment = datetime.fromisoformat(self._path.read_text(encoding="utf-8").strip())
        if moment.tzinfo is None:
            raise ValueError("the simulated time needs a time zone")
        return moment.astimezone(UTC)
