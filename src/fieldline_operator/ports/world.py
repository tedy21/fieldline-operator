"""The tools of a world outside, as the core sees them. An adapter carries the calls."""

from typing import Any, Protocol

Json = dict[str, Any]


class WorldRefusedError(RuntimeError):
    """The world answered that it did not carry the call out. `code` is its own word for why."""

    def __init__(self, tool: str, code: str) -> None:
        super().__init__(f"{tool} was refused: {code}")
        self.code = code


class WorldTools(Protocol):
    """`NotSentError` says that a call certainly did nothing. Any other error leaves that open."""

    def read(self, tool: str, arguments: Json) -> Json: ...

    def write(self, tool: str, arguments: Json) -> Json: ...
