"""Pilot orders as Factory contract v1 calls. How the calls travel is the client's business."""

from collections.abc import Mapping
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from fieldline_operator.adapters.vdh_factory_v1 import contract
from fieldline_operator.ports.orders import OrderRefusedError, PilotOrder, PilotProgress

Json = dict[str, Any]


class UnknownOrderError(LookupError):
    """The factory answered that it has no such order."""


class FactoryClient(Protocol):
    def submit_order(self, arguments: Json) -> Json: ...
    def order_status(self, order_id: str) -> Json: ...


class ContractError(ValueError):
    """The factory's answer is not what contract v1 promises."""


def _problem(schema: Json, value: Any) -> str | None:
    """The place and the rule, never the value."""
    error = next(iter(Draft202012Validator(schema).iter_errors(value)), None)
    if error is None:
        return None
    where = ".".join(str(p) for p in error.absolute_path) or "the message"
    return f"{where} fails {error.validator}"


class FactoryV1Channel:
    def __init__(self, client: FactoryClient, world: Mapping[str, str]) -> None:
        self._client = client
        self._world = dict(world)

    @staticmethod
    def order_id(idempotency_key: str) -> str:
        """The same order always gets the same id, so the factory sees a retry as a retry."""
        return f"fieldline-{idempotency_key[:40]}"

    def place(self, order: PilotOrder) -> str:
        """Checked before it leaves: an invalid order must fail here, loudly, not die over there."""
        order_id = self.order_id(order.idempotency_key)
        arguments: Json = {
            "order_id": order_id,
            "run_id": order.run_id,
            "kind": "new_product",
            "client_name": order.client_name,
            "request_text": order.request_text,
            "world": self._world,
            "virtual_now": order.placed_at,
        }
        if problem := _problem(contract.SUBMIT_ORDER, arguments):
            raise OrderRefusedError(f"not a valid order: {problem}")
        answer = self._client.submit_order(arguments)
        if problem := _problem(contract.SUBMIT_ORDER_RESULT, answer):
            raise ContractError(problem)
        if not answer["accepted"]:
            raise OrderRefusedError("the factory did not accept it")
        return order_id

    def find_placed(self, idempotency_key: str) -> str | None:
        order_id = self.order_id(idempotency_key)
        return order_id if self.progress(order_id) else None

    def progress(self, reference: str) -> PilotProgress | None:
        try:
            answer = self._client.order_status(reference)
        except UnknownOrderError:
            return None
        if problem := _problem(contract.ORDER_STATUS_RESULT, answer):
            raise ContractError(problem)
        return PilotProgress(answer["state"], answer.get("note") or "")
