"""What the world remembers, in one file that is replaced as a whole. Never the operator's data."""

import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

Json = dict[str, Any]
LABEL = "SYNTHETIC: a local world that we wrote. It is not Sim Hours."
MARKER = "THIS-IS-A-LOCAL-WORLD"
STATE = "world.json"


class WorldError(RuntimeError):
    """Something the person at the keyboard can correct."""


def guard(env: Mapping[str, str]) -> None:
    """Refuse to start next to settings that belong to a real run."""
    if (env.get("FIELDLINE_MODE") or "sim") != "sim":
        raise WorldError(
            "the local world does not run with FIELDLINE_MODE=simhours: unset it first"
        )
    if (env.get("FIELDLINE_MODELS_ENABLED") or "false").lower() != "false":
        raise WorldError("the local world never calls a model: unset FIELDLINE_MODELS_ENABLED")


@dataclass
class State:
    scenario: Json  # the whole definition, so that a stored world does not depend on a file
    started: str
    now: str
    factory: str = "simulated"
    owner: str = "auto"  # or `you`: approvals wait for a person
    people: list[Json] = field(default_factory=list)
    queue: list[Json] = field(default_factory=list)
    journal: list[Json] = field(default_factory=list)
    mail: list[Json] = field(default_factory=list)  # what arrived: when, and for whom
    counters: dict[str, int] = field(default_factory=dict)
    first_seen: dict[str, str] = field(default_factory=dict)  # approval id: when it appeared
    approved: list[str] = field(default_factory=list)  # outbox ids
    owner_log: list[Json] = field(default_factory=list)
    done: list[str] = field(default_factory=list)  # script steps that happened
    orders: dict[str, str] = field(default_factory=dict)  # order: last state that was announced
    stop: Json | None = None
    crashes: int = 0
    restarts: int = 0
    slowest: dict[str, float] = field(default_factory=dict)  # seconds, by contract tool

    def next(self, name: str) -> int:
        self.counters[name] = self.counters.get(name, 0) + 1
        return self.counters[name]


class WorldStateStore:
    def __init__(self, home: Path) -> None:
        self.home = home

    @property
    def exists(self) -> bool:
        return (self.home / STATE).exists()

    def create(self) -> None:
        if self.home.exists() and any(self.home.iterdir()):
            raise WorldError(f"{self.home} is not empty: use `world reset`, or another --home")
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / MARKER).write_text(LABEL + "\n", encoding="utf-8")

    def load(self) -> State:
        if not self.exists:
            raise WorldError(f"there is no world in {self.home}: start with `fieldline world init`")
        return State(**json.loads((self.home / STATE).read_text(encoding="utf-8")))

    def save(self, state: State) -> None:
        fresh = self.home / (STATE + ".new")
        with fresh.open("w", encoding="utf-8") as out:
            json.dump(asdict(state), out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        fresh.replace(self.home / STATE)

    def reset(self) -> None:
        """Delete this world. A folder without the marker is somebody else's."""
        if not self.home.exists():
            return
        if self.home.is_symlink() or not (self.home / MARKER).is_file():
            raise WorldError(f"{self.home} is not a local world, so nothing was deleted")
        shutil.rmtree(self.home)
