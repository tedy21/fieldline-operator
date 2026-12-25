"""What the models have cost this week, in a small file of its own."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from fieldline_operator.gateway.gateway import MICRO
from fieldline_operator.ports.model import ProviderRejectedError


def micro(usd: Decimal) -> int:
    return int((usd * MICRO).to_integral_value(ROUND_CEILING))


class WeeklyAllowance:
    """Our own book of what was spent since Monday, 00:00 UTC. Shared by every process that uses
    the file. A call without a known price stays in it at the most that it can have cost."""

    def __init__(
        self,
        path: Path,
        usd: Decimal,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),  # money needs the real time
    ) -> None:
        self._path = path
        self._limit = micro(usd)
        self._now = now

    def _open(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS spend (id INTEGER PRIMARY KEY, week TEXT NOT NULL, "
            "at TEXT NOT NULL, model TEXT NOT NULL, microusd INTEGER NOT NULL, "
            "input_tokens INTEGER, output_tokens INTEGER)"
        )
        return conn

    def _week(self) -> str:
        now = self._now().astimezone(UTC)
        return (now - timedelta(days=now.weekday())).date().isoformat()

    def reserve(self, model: str, most: int, reported: int) -> int:
        """`reported`: what the provider says this key has used this week."""
        with closing(self._open()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            booked = conn.execute(
                "SELECT coalesce(sum(microusd), 0) FROM spend WHERE week = ?", (self._week(),)
            ).fetchone()[0]
            if max(booked, reported) + most > self._limit:
                conn.execute("ROLLBACK")
                raise ProviderRejectedError("the weekly allowance is used up")
            cursor = conn.execute(
                "INSERT INTO spend (week, at, model, microusd) VALUES (?, ?, ?, ?)",
                (self._week(), self._now().isoformat(), model, most),
            )
            conn.execute("COMMIT")
            return int(cursor.lastrowid or 0)

    def settle(self, entry: int, cost: int, tokens: tuple[int, int] | None = None) -> None:
        with closing(self._open()) as conn:
            conn.execute(
                "UPDATE spend SET microusd = ?, input_tokens = ?, output_tokens = ? WHERE id = ?",
                (cost, *(tokens or (None, None)), entry),
            )
