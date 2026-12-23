"""A scripted model provider for tests. It has no network code at all."""

from collections.abc import Callable

from fieldline_operator.ports.model import ModelRequest, ModelResponse


class ScriptedModel:
    def __init__(self, answer: Callable[[ModelRequest], ModelResponse]) -> None:
        self._answer = answer
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest, timeout_s: float) -> ModelResponse:
        self.requests.append(request)
        return self._answer(request)
