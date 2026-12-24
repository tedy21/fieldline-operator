"""The caller's side of Operator contract v1: the five tools and nothing else.

`LocalCaller` holds the operator's endpoint in this process, which makes a run repeatable.
`HttpCaller` makes the same calls over signed HTTP to an operator on this machine.
"""

import json
import time
from typing import Protocol
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from mcp.types import TextContent

from fieldline_operator.adapters.simhours import contract
from fieldline_operator.adapters.simhours.endpoint import CallRefusedError, OperatorEndpoint
from fieldline_operator.adapters.simhours.world import WorldTokens
from fieldline_operator.adapters.wire import SignedRequests, call_tool
from fieldline_operator.executor.runner import Runner
from fieldline_operator.runtime import Operator
from fieldline_world.state import Json, WorldError

# Opens nothing. `.invalid` can never resolve, and the word says what it is.
LOCAL_WORLD = {
    "mcp_url": "https://local-world.invalid/mcp",
    "operator_token": "local-world-not-a-credential",
}


class ContractBrokenError(AssertionError):
    """The operator answered something that contract v1 does not allow, or too late."""


class Caller(Protocol):
    def call(self, tool: str, arguments: Json) -> Json: ...


def _checked(tool: str, answer: Json, seconds: float) -> Json:
    problem = next(iter(Draft202012Validator(contract.OUTPUTS[tool]).iter_errors(answer)), None)
    if problem is not None:
        raise ContractBrokenError(f"{tool}: {problem.message}")
    if seconds > contract.LIMITS[tool]:
        raise ContractBrokenError(f"{tool} took {seconds:.1f} s, over {contract.LIMITS[tool]} s")
    return answer


class LocalCaller:
    def __init__(self, operator: Operator) -> None:
        self._runner = Runner(operator, operator.beat)
        self._endpoint = OperatorEndpoint(
            operator, self._runner.wake, tokens=WorldTokens(operator.db.path.parent / "world")
        )
        self.slowest: dict[str, float] = {}

    def call(self, tool: str, arguments: Json) -> Json:
        began = time.monotonic()
        # Through JSON, as over a wire: what cannot be written down cannot be sent.
        answer = json.loads(
            json.dumps(self._endpoint.call(tool, json.loads(json.dumps(arguments))))
        )
        seconds = time.monotonic() - began
        self.slowest[tool] = max(self.slowest.get(tool, 0.0), round(seconds, 3))
        return _checked(tool, answer, seconds)

    def work(self) -> None:
        """What the background thread does in a served operator, until nothing is left to do."""
        self._runner.wake(look=True)
        while self._runner.turn():
            pass


class HttpCaller:
    def __init__(self, url: str, secret: str) -> None:
        if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise WorldError("the local world only calls an operator on this machine")
        self._url = url
        self._secret = secret

    def call(self, tool: str, arguments: Json) -> Json:
        began = time.monotonic()
        result = call_tool(
            self._url,
            tool,
            arguments,
            timeout_s=contract.LIMITS[tool] + 5,
            auth=SignedRequests(self._secret),
        )
        if result.isError:
            text = next((c.text for c in result.content if isinstance(c, TextContent)), "")
            raise CallRefusedError(text)
        return _checked(tool, result.structuredContent or {}, time.monotonic() - began)
