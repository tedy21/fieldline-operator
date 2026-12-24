"""Sends each pilot order to the delivery channel that its product names in the registry."""

from collections.abc import Mapping

from fieldline_operator.ports.orders import (
    OrderChannel,
    OrderRefusedError,
    PilotOrder,
    PilotProgress,
)


class DeliveryDesk:
    def __init__(self, channels: Mapping[str, OrderChannel]) -> None:
        self._channels = dict(channels)

    def place(self, order: PilotOrder) -> str:
        channel = self._channels.get(order.channel)
        if channel is None:
            raise OrderRefusedError(f"no delivery channel named {order.channel or 'nothing'}")
        return f"{order.channel}:{channel.place(order)}"

    def find_placed(self, idempotency_key: str) -> str | None:
        """Ask every channel: a product may have changed channels since the order was sent."""
        for name, channel in self._channels.items():
            if reference := channel.find_placed(idempotency_key):
                return f"{name}:{reference}"
        return None

    def progress(self, reference: str) -> PilotProgress | None:
        name, _, inner = reference.partition(":")
        channel = self._channels.get(name)
        return channel.progress(inner) if channel else None
