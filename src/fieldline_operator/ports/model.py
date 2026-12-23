"""What the gateway needs from a model provider."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class ModelRequest:
    model: str
    system: str
    prompt: str
    max_output_tokens: int


@dataclass(frozen=True)
class ModelResponse:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None = None


class ProviderRejectedError(Exception):
    """The provider refused the request and charged nothing (for example a 4xx).

    Any other exception means the request may have been charged.
    """


class ModelProvider(Protocol):
    def complete(self, request: ModelRequest, timeout_s: float) -> ModelResponse: ...
