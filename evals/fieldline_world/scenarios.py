"""Finds a scenario, runs it to its end in a new folder, and says if it went as it should."""

import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import yaml

from fieldline_world.audit import expectations, invariants, scored, unsettled
from fieldline_world.people import DATA, population
from fieldline_world.state import LABEL, Json, WorldError
from fieldline_world.world import DAYS, FrontDoor, LocalWorld

FAST = Path("/dev/shm")  # noqa: S108 - only for speed; a private folder is made inside


def load() -> dict[str, Json]:
    found = yaml.safe_load((DATA / "scenarios.yaml").read_text(encoding="utf-8"))["scenarios"]
    return {s["id"]: s for s in found}


def find(name: str) -> Json:
    if name not in (known := load()):
        raise WorldError(f"no scenario {name}: see `fieldline world list-scenarios`")
    return known[name]


def from_seed(seed: int, count: int, *, mocked_model: bool = False) -> Json:
    scenario: Json = {
        "id": f"population-{seed}",
        "title": f"{count} prospects drawn from seed {seed}",
        "seed": seed,
        "days": DAYS,
        "people": population(seed, count),
    }
    if mocked_model:
        scenario["model"] = {"mocked": True}
    return scenario


def result(world: LocalWorld) -> Json:
    broken = {name: n for name, n in invariants(world).items() if n}
    problems = expectations(world)
    return {
        "scenario": world.state.scenario["id"],
        "title": world.state.scenario["title"],
        "risk": world.state.scenario.get("risk"),
        "passed": not broken and not problems,
        "broken_rules": broken,
        "problems": problems,
        "unsettled_actions": unsettled(world),
        "states": world.final_states(),
        "messages": len(world.state.mail),
        "orders": [o["means"] for o in world.placed()],
        "crashes": world.state.crashes,
        "restarts": world.state.restarts,
        "events": len(world.state.journal),
        "slowest_call_s": dict(sorted(world.state.slowest.items())),
        "digest": world.digest(),
    }


def rehearse(
    scenario: Json,
    *,
    door: FrontDoor | None = None,
    look: Callable[[LocalWorld], None] = lambda world: None,
    folder: Path | None = None,
) -> Json:
    """From the first event to the last day, in a private folder that is deleted afterwards."""
    began = time.monotonic()
    where = folder or (FAST if FAST.exists() else None)
    # The scenario may leave decisions to a person. Here nobody is there, and that is the test.
    with (
        tempfile.TemporaryDirectory(dir=where) as home,
        LocalWorld.create(Path(home) / "world", scenario, door=door) as world,
    ):
        world.run_until(world.end)
        world.note_speed()
        found = result(world) | {"label": LABEL}
        if "seed" in scenario:
            found["score"], found["people"] = scored(world)
            found["progress"] = world.operator.progress()
        look(world)
    return found | {"seconds": round(time.monotonic() - began, 1)}
