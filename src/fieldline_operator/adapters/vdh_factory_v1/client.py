"""Signed calls to the front door of the Week 2 harness, over the network.

An order is tried once here. After any failure the outbox asks `order_status` before it sends again,
and the harness takes an `order_id` once per run. A failed connection is not reported as
`NotSentError`, although nothing left: that would end an approved order after three heartbeats
without a harness. Asking has no such limit, so the order waits until the harness is back.
"""

import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from mcp.types import CallToolResult, TextContent

from fieldline_operator.adapters.vdh_factory_v1 import contract
from fieldline_operator.adapters.vdh_factory_v1.channel import UnknownOrderError
from fieldline_operator.adapters.wire import (
    NoAnswerError,
    SignedRequests,
    call_tool,
    content,
    url_problem,
)
from fieldline_operator.config import ConfigError
from fieldline_operator.ports.mail import NotSentError
from fieldline_operator.ports.orders import OrderRefusedError

Json = dict[str, Any]
# Together shorter than the time that a stop waits for a write under way.
DESCRIBE_S = 3.0
SUBMIT_S = 8.0
STATUS_S = 5.0


def load_world(path: Path) -> dict[str, str]:
    """The client's world that the factory builds in: an address and two tokens, in a private file.

    Nothing of its content may appear in an error.
    """
    try:
        if stat.S_IMODE(os.stat(path).st_mode) & 0o077:
            raise ConfigError(f"{path} holds tokens and others can read it: chmod 600")
        found = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise ConfigError(f"{path} cannot be read") from None
    schema = contract.SUBMIT_ORDER["properties"]["world"]
    if not Draft202012Validator(schema).is_valid(found):
        raise ConfigError(f"{path} needs {', '.join(schema['required'])}, each a text")
    return dict(found)


class FactoryHttpClient:
    def __init__(self, url: str, secret: str, stopped: Callable[[], bool]) -> None:
        if problem := url_problem(url, "VDH_FRONTDOOR_URL"):
            raise ConfigError(problem)
        try:
            self._auth = SignedRequests(secret)
        except ValueError as exc:
            raise ConfigError(f"VDH_WEBHOOK_SECRET: {exc}") from None
        self._url = url
        self._stopped = stopped

    def submit_order(self, arguments: Json) -> Json:
        spoken = content("describe", self._call("describe", {}, DESCRIBE_S))
        if spoken.get("contract_version") != contract.VERSION:
            raise OrderRefusedError("the factory does not speak contract version 1")
        if self._stopped():  # it may have come while we asked
            raise NotSentError("the operator is stopped")
        result = self._call("submit_order", arguments, SUBMIT_S)
        if result.isError:  # no code for "nothing happened" is documented
            raise NoAnswerError("submit_order answered with an error")
        return content("submit_order", result)

    def order_status(self, order_id: str) -> Json:
        result = self._call("order_status", {"order_id": order_id}, STATUS_S)
        if result.isError:
            # The contract has no code for this. The words are those of the Week 2 harness.
            said = " ".join(c.text for c in result.content if isinstance(c, TextContent))
            if f"unknown order_id {order_id}" in said:
                raise UnknownOrderError(order_id)
            raise NoAnswerError("order_status answered with an error")
        return content("order_status", result)

    def _call(self, tool: str, arguments: Json, timeout_s: float) -> CallToolResult:
        return call_tool(self._url, tool, arguments, timeout_s=timeout_s, auth=self._auth)
