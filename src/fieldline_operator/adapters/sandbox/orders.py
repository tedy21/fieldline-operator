"""Simulated pilot orders: lines in a local file. Nothing is bought, built or charged."""

import json
from pathlib import Path

from fieldline_operator.ports.orders import PilotOrder, PilotProgress


class SandboxOrders:
    def __init__(self, path: Path) -> None:
        self._path = path

    def place(self, order: PilotOrder) -> str:
        reference = f"simulated-order-{len(self.placed()) + 1}"
        record = {
            "reference": reference,
            "key": order.idempotency_key,
            "contact_id": order.contact_id,
            "product_id": order.product_id,
            "simulated": True,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        return reference

    def find_placed(self, idempotency_key: str) -> str | None:
        return next((o["reference"] for o in self.placed() if o["key"] == idempotency_key), None)

    def progress(self, reference: str) -> PilotProgress | None:
        known = any(o["reference"] == reference for o in self.placed())
        return PilotProgress("queued", "simulated: nobody builds this") if known else None

    def placed(self) -> list[dict[str, str]]:
        if not self._path.exists():
            return []
        return [json.loads(line) for line in self._path.read_text(encoding="utf-8").splitlines()]
