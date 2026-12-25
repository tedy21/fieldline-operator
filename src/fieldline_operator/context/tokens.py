"""How many tokens a text takes. A model's own tokenizer is used where one is configured.

No tokenizer comes with this package, and asking a provider would be a network call. The estimate
below stands in: it counts pieces the way tokenizers split text and leans towards too many. It is
an estimate, not a bound, so every use of it adds a safety margin.
"""

import re
from dataclasses import dataclass, field
from typing import Protocol


class TokenCounter(Protocol):
    name: str
    exact: bool

    def count(self, text: str) -> int: ...


# Capitals in a row, a word, one digit, a run of line ends or of spaces, or one other sign.
_PIECE = re.compile(r"[A-Z]{2,}|[A-Za-z][a-z]*|[0-9]|\n+|  +|[^\sA-Za-z0-9]")
_LETTERS_PER_TOKEN = 6  # ordinary words are one token, long ones are split
_CAPITALS_PER_TOKEN = 2


class EstimatedTokens:
    """Words by length, every digit and sign on its own, and other scripts by their bytes."""

    name = "estimate-v1"
    exact = False

    def count(self, text: str) -> int:
        total = 0
        for piece in _PIECE.findall(text):
            if not piece[0].isascii():
                total += len(piece.encode())
            elif piece[0].isalpha():
                capitals = len(piece) > 1 and piece.isupper()
                total += -(-len(piece) // (_CAPITALS_PER_TOKEN if capitals else _LETTERS_PER_TOKEN))
            else:
                total += len(piece) - 1 if piece[0] == " " else 1
        return total


DEFAULT_WINDOW = 32_000  # for a model whose real window nobody entered: smaller than any we know
MARGIN_PERCENT = {True: 2, False: 20}  # for an exact counter, and for an estimate
OVERHEAD = 64  # what a provider adds around the messages


@dataclass(frozen=True)
class ModelLimits:
    """What one model can take. `counter` is its own tokenizer, if there is one."""

    context_window: int = DEFAULT_WINDOW
    counter: TokenCounter = field(default_factory=EstimatedTokens)

    def __post_init__(self) -> None:
        if self.context_window <= 0:
            raise ValueError("a context window must be positive")

    def needed(self, text: str) -> int:
        """Tokens to plan for: the count, a margin for the tokenizer, and the overhead."""
        count = self.counter.count(text)
        return count + -(-count * MARGIN_PERCENT[self.counter.exact] // 100) + OVERHEAD

    def left(self, text: str, room: int) -> int:
        """How much may still be added to `text`, counted without margin, until `room` is full."""
        percent = 100 + MARGIN_PERCENT[self.counter.exact]
        return max((room - OVERHEAD) * 100 // percent - self.counter.count(text), 0)

    def room(self, reserved_output: int, agent_limit: int | None = None) -> int:
        """The most input that leaves space for the answer, and that this agent may use."""
        free = self.context_window - reserved_output
        return max(min(free, agent_limit) if agent_limit is not None else free, 0)
