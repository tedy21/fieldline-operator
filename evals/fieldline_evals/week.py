"""The simulated sales month: the frozen market, plus an owner who changes things and a kill.

The market, its prospects and its scoring stay as they were frozen. This adds what a real owner
does in between, real delivery channels, a heartbeat, and a copy of the memory every week.
"""

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fieldline_evals.market import OWNER, Json
from fieldline_evals.simulation import Simulation
from fieldline_operator.adapters.owner_manual.channel import OwnerManualChannel
from fieldline_operator.adapters.sandbox.factory import SIMULATED_WORLD, SandboxFactory
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.adapters.vdh_factory_v1.channel import FactoryV1Channel
from fieldline_operator.common import Clock
from fieldline_operator.delivery.desk import DeliveryDesk
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.ports.orders import PilotOrder, PilotProgress
from fieldline_operator.runtime import Operator


class Channels(SandboxOrders):
    """The registered delivery channels behind the interface that the frozen market expects."""

    def __init__(self, home: Path, clock: Clock, fails: dict[str, str]) -> None:
        super().__init__(home / "unused.jsonl")
        self.factory = SandboxFactory(home / "factory-orders.jsonl", clock, fails)
        self.manual = OwnerManualChannel(home / "owner-jobs.jsonl")
        self._desk = DeliveryDesk(
            {
                "factory_contract_v1": FactoryV1Channel(self.factory, SIMULATED_WORLD),
                "owner_manual": self.manual,
            }
        )
        self._placed: dict[str, tuple[str, str]] = {}

    def place(self, order: PilotOrder) -> str:
        reference = self._desk.place(order)
        self._placed[reference.partition(":")[2]] = (order.idempotency_key, order.contact_id)
        return reference

    def find_placed(self, idempotency_key: str) -> str | None:
        return self._desk.find_placed(idempotency_key)

    def progress(self, reference: str) -> PilotProgress | None:
        return self._desk.progress(reference)

    def placed(self) -> list[dict[str, str]]:
        """In the shape the frozen scoring reads."""
        orders = [(o["order_id"], "delivery-harness") for o in self.factory.orders()]
        orders += [(j["reference"], j["product_id"]) for j in self.manual.jobs()]
        return [
            {
                "reference": reference,
                "key": self._placed.get(reference, (reference, ""))[0],
                "contact_id": self._placed.get(reference, ("", ""))[1],
                "product_id": product,
            }
            for reference, product in orders
        ]


class SalesWeeks(Simulation):
    """`script` is market/owner-script.yaml; `keep(week, operator)` is called after each week."""

    def __init__(
        self, *args: Any, script: Json, keep: Callable[[int, Operator], None], **kwargs: Any
    ) -> None:
        self._script = script
        self._keep = keep
        self._pending_correction: Json | None = None
        super().__init__(*args, **kwargs)

    def _open(self) -> Operator:
        if not isinstance(self._orders, Channels):
            self._orders = Channels(self._home, self.clock, self._script["pilots_that_fail"])
        return super()._open()

    def _work(self) -> None:
        super()._work()
        self.operator.beat()

    def _deliver(self, day: int) -> None:
        if day and day % 7 == 0:
            self._keep(day // 7, self.operator)
        for step in self._script["days"].get(day, []):
            self._act(day, step)
        super()._deliver(day)

    def _act(self, day: int, step: Json) -> None:
        op = self.operator
        match step["do"]:
            case "stop":
                op.stop(by=OWNER, reason=step["why"])
            case "resume":
                op.resume(by=OWNER, reason=step["why"])
            case "change":
                with op.db.read() as conn:
                    entry = copy.deepcopy(op.registry.catalog(conn).get(step["kind"], step["id"]))
                if entry is None:
                    raise ValueError(f"the script changes an unknown {step['kind']}")
                approval = op.propose_registry_change(step["kind"], entry | step["set"])
                if approval is not None:
                    op.decide(approval.approval_id, grant=True, by=OWNER)
            case "correct":
                self._pending_correction = step
        self.owner_log.append({"day": day, "decision": step["do"], **step})

    def _owner(self) -> None:
        """The next offer after a "correct" step is refused once, with the correction."""
        step = self._pending_correction
        if step is not None:
            with self.operator.db.read() as conn:
                waiting = [
                    a.approval_id
                    for a in repo.pending_approvals(conn)
                    if a.subject_kind == "outbox"
                    and (item := repo.get_outbox(conn, a.subject_id)) is not None
                    and item.kind == "message.send"
                ]
            if waiting:
                self.operator.decide(
                    waiting[0],
                    grant=False,
                    by=OWNER,
                    avoid=tuple(step["avoid"]),
                    note=step["why"],
                )
                self._pending_correction = None
        super()._owner()
