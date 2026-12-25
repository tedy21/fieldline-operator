"""What the gateway needs from a model provider."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

# What providers call an answer that is whole, and one that reached its output limit. Compared in
# lower case. Anything else (a refusal, a filter, a tool call) is not a whole answer either.
NORMAL_FINISH = frozenset({"end_turn", "stop"})
CUT_OFF_FINISH = frozenset({"max_tokens", "length"})
NOT_REPORTED = "not_reported"  # what an adapter passes on when the provider gave no reason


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
    # The provider's own word for why it stopped. An adapter must pass it on: a cut-off answer
    # comes back as a success, and nothing else gives it away. NOT_REPORTED is refused like any
    # other abnormal end. None is for scripted models only: a configured operator refuses it too.
    finish_reason: str | None = None


class ProviderRejectedError(Exception):
    """The provider refused the request and charged nothing (for example a 4xx).

    Any other exception means the request may have been charged.
    """


class ModelProvider(Protocol):
    def complete(self, request: ModelRequest, timeout_s: float) -> ModelResponse: ...
