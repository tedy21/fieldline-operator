"""The owner does the work by hand. An order is a line in the owner's local job list."""

import json
from pathlib import Path

from fieldline_operator.ports.orders import PilotOrder, PilotProgress


class OwnerManualChannel:
    """The owner reports progress by changing `state` in the file. Until then it is queued."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def jobs(self) -> list[dict[str, str]]:
        if not self._path.exists():
            return []
        return [json.loads(line) for line in self._path.read_text(encoding="utf-8").splitlines()]

    @staticmethod
    def _reference(idempotency_key: str) -> str:
        return f"manual-{idempotency_key[:40]}"

    def place(self, order: PilotOrder) -> str:
        reference = self._reference(order.idempotency_key)
        if self._job(reference) is None:
            job = {
                "reference": reference,
                "client_name": order.client_name,
                "product_id": order.product_id,
                "request_text": order.request_text,
                "placed_at": order.placed_at,
                "state": "queued",
            }
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(job) + "\n")
        return reference

    def find_placed(self, idempotency_key: str) -> str | None:
        reference = self._reference(idempotency_key)
        return reference if self._job(reference) else None

    def progress(self, reference: str) -> PilotProgress | None:
        job = self._job(reference)
        return PilotProgress(job["state"], "reported by the owner") if job else None

    def _job(self, reference: str) -> dict[str, str] | None:
        return next((j for j in self.jobs() if j["reference"] == reference), None)
