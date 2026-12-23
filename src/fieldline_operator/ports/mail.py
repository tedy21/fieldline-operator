"""What the outbox needs from a mail service."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class OutgoingMessage:
    idempotency_key: str
    recipient: str
    body: str


class NotSentError(Exception):
    """The service certainly did not send the message. Trying again is safe.

    Any other exception means the outcome is unknown.
    """


class MailTransport(Protocol):
    def send(self, message: OutgoingMessage) -> str:
        """Send once and return the service's reference."""
        ...

    def find_sent(self, idempotency_key: str) -> str | None:
        """The reference of a message already sent with this key, or None if there is
        certainly none. Must raise when the service cannot tell."""
        ...
