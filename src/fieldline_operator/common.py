"""Small shared helpers: ids, hashes, canonical JSON and time."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class RunClock:
    """The caller's simulated time while there is a run, the clock underneath otherwise."""

    def __init__(self, real: Clock) -> None:
        self._real = real
        self._virtual: datetime | None = None

    def now(self) -> datetime:
        return self._virtual or self._real.now()

    def real_now(self) -> datetime:
        return self._real.now()

    def earliest(self) -> datetime:
        """For a token whose expiry could be in either time: nothing is expired too early."""
        return min(self.now(), self.real_now())

    def set(self, moment: datetime | None) -> None:
        self._virtual = moment


def iso(moment: datetime) -> str:
    """Fixed-width UTC timestamps, so they sort as text."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))
