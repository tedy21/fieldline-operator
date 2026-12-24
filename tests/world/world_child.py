"""Runs a scenario in a process that really dies where the scenario says so. Not a test module.

Usage: world_child.py HOME SCENARIO. The next process with the same HOME goes on from there.
"""

import os
import signal
import sys
from pathlib import Path

from fieldline_world import scenarios
from fieldline_world.state import WorldStateStore
from fieldline_world.world import LocalWorld


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


if __name__ == "__main__":
    home = Path(sys.argv[1])
    if WorldStateStore(home).exists:
        world = LocalWorld(home, on_crash=die)
    else:
        world = LocalWorld.create(home, scenarios.find(sys.argv[2]), on_crash=die)
    with world:
        world.run_until(world.end)
