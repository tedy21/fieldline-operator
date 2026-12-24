"""A simulated factory behind contract v1: a local file, no harness, no network, no build.

It is as strict as the contract and idempotent on `order_id`. An order moves one state per
simulated day, so tracking has something to find.
"""

import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from fieldline_operator.adapters.vdh_factory_v1 import contract
from fieldline_operator.adapters.vdh_factory_v1.channel import UnknownOrderError
from fieldline_operator.common import Clock

Json = dict[str, Any]
# Obviously not real, and `.invalid` can never resolve. A live order needs the client's own world,
# which nobody has defined yet.
SIMULATED_WORLD = {
    "mcp_url": "https://world.simulated.invalid/mcp",
    "factory_token": "simulated",
    "app_token": "simulated",
}


class SandboxFactory:
    def __init__(self, path: Path, clock: Clock, fails: Mapping[str, str] | None = None) -> None:
        """`fails` maps a client name to the state in which its order breaks."""
        self._path = path
        self._clock = clock
        self._fails = dict(fails or {})

    def orders(self) -> list[Json]:
        if not self._path.exists():
            return []
        return [json.loads(line) for line in self._path.read_text(encoding="utf-8").splitlines()]

    def submit_order(self, arguments: Json) -> Json:
        problem = next(
            iter(Draft202012Validator(contract.SUBMIT_ORDER).iter_errors(arguments)), None
        )
        if problem is not None:
            return {"accepted": False, "product_id": None, "message": "invalid order"}
        known = next((o for o in self.orders() if o["order_id"] == arguments["order_id"]), None)
        if known is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({**arguments, "simulated": True}) + "\n")
        return {"accepted": True, "product_id": None, "message": "accepted (simulated)"}

    def order_status(self, order_id: str) -> Json:
        order = next((o for o in self.orders() if o["order_id"] == order_id), None)
        if order is None:
            raise UnknownOrderError(order_id)
        age = self._clock.now() - datetime.fromisoformat(order["virtual_now"])
        path = contract.STATES[:-1]
        step = min(max(age.days, 0), len(path) - 1)
        breaks = self._fails.get(order["client_name"])
        if breaks in path and step >= path.index(breaks):
            return {"state": "failed", "stage": breaks, "note": f"simulated failure while {breaks}"}
        return {"state": path[step], "stage": path[step], "note": "simulated"}
