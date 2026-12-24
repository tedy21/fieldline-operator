"""Runs the real front door of the Week 2 harness: its own code, in its own Python.

No pipeline runner is given, so an order is stored and stays `queued`. Nothing is built, no model is
called and no network is used. Started by `tests/integration/test_week2_harness.py`.
"""

import sys
from pathlib import Path

import uvicorn
from vdh.config import Settings
from vdh.frontdoor.server import build_app, create_front_door

home, port = Path(sys.argv[1]), int(sys.argv[2])
door = create_front_door(Settings(vdh_home=home))
uvicorn.run(build_app(door), host="127.0.0.1", port=port, log_config=None, lifespan="on")
