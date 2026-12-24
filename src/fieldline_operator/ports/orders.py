"""What the outbox and the pilot tracker need from the place that fulfils pilot orders."""

from dataclasses import dataclass
from typing import Protocol

from fieldline_operator.ports.mail import NotSentError


@dataclass(frozen=True)
class PilotOrder:
    idempotency_key: str
    contact_id: str
    product_id: str
    channel: str = ""  # the delivery channel in the product's registry entry
    client_name: str = ""
    request_text: str = ""  # the exact terms the owner approved
    run_id: str = ""
    placed_at: str = ""


@dataclass(frozen=True)
class PilotProgress:
    state: str
    note: str = ""


class OrderRefusedError(NotSentError):
    """The channel answered no. Nothing was placed, and the same order would be refused again."""


class OrderChannel(Protocol):
    """Same rules as a mail service: only NotSentError means it is safe to try again."""

    def place(self, order: PilotOrder) -> str:
        """Record the order once and return its reference."""
        ...

    def find_placed(self, idempotency_key: str) -> str | None:
        """The reference of an order with this key, or None if there is certainly none."""
        ...

    def progress(self, reference: str) -> PilotProgress | None:
        """What the channel says about a placed order. None if it does not know the order."""
        ...
