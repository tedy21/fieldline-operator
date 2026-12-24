"""What contract v1 leaves open, as data: payload layouts and the names of the world's tools.

    events:                             # only where the layout differs from ours
      mail.received: {from_address: sender.email, text: body.plain}
    tools:
      send_message:                     # required to reach a world
        tool: <their tool>
        arguments: {<their argument>: recipient | body | idempotency_key}
        result: <path to their reference>
      find_message:                     # without it, an uncertain send waits for the owner
        tool: <their tool>
        arguments: {<their argument>: idempotency_key}
        result: <path; null there means that no such message exists>

No tool name is built in, because none is documented.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from fieldline_operator.adapters.simhours.world import WorldAnswerError, WorldClient
from fieldline_operator.messaging.fields import DEFAULT_FIELDS, FieldPaths, read_path
from fieldline_operator.ports.mail import OutgoingMessage


class MappingError(ValueError):
    pass


@dataclass(frozen=True)
class ToolBinding:
    tool: str
    arguments: Mapping[str, str]
    result: str


@dataclass(frozen=True)
class SimHoursMap:
    events: FieldPaths = field(default_factory=dict)
    send_message: ToolBinding | None = None
    find_message: ToolBinding | None = None


_NAME = {"type": "string", "minLength": 1}


def _binding(*ours: str) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["tool", "arguments", "result"],
        "properties": {
            "tool": _NAME,
            "arguments": {"type": "object", "additionalProperties": {"enum": list(ours)}},
            "result": _NAME,
        },
    }


SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "events": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                kind: {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": dict.fromkeys(fields, _NAME),
                }
                for kind, fields in DEFAULT_FIELDS.items()
            },
        },
        "tools": {
            "type": "object",
            "additionalProperties": False,
            "required": ["send_message"],
            "properties": {
                "send_message": _binding("recipient", "body", "idempotency_key"),
                "find_message": _binding("idempotency_key"),
            },
        },
    },
}


def load_map(path: Path) -> SimHoursMap:
    try:
        found = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise MappingError(f"{path} cannot be read") from exc
    problem = next(iter(Draft202012Validator(SCHEMA).iter_errors(found)), None)
    if problem is not None:
        raise MappingError(f"{path}: {problem.json_path} fails {problem.validator}")
    tools = {name: ToolBinding(**binding) for name, binding in found.get("tools", {}).items()}
    events = {
        kind: {**DEFAULT_FIELDS[kind], **paths} for kind, paths in found.get("events", {}).items()
    }
    return SimHoursMap(events, tools.get("send_message"), tools.get("find_message"))


class WorldMail:
    """The mail port over the world's own tools."""

    def __init__(self, client: WorldClient, send: ToolBinding, find: ToolBinding | None) -> None:
        self._client = client
        self._send = send
        self._find = find

    def send(self, message: OutgoingMessage) -> str:
        arguments = {
            theirs: getattr(message, ours) for theirs, ours in self._send.arguments.items()
        }
        reference = read_path(self._client.write(self._send.tool, arguments), self._send.result)
        if not isinstance(reference, str | int) or isinstance(reference, bool) or reference == "":
            raise WorldAnswerError("the world's answer holds no reference")
        return str(reference)

    def find_sent(self, idempotency_key: str) -> str | None:
        if self._find is None:
            raise WorldAnswerError("the world has no known way to look a message up")
        arguments = dict.fromkeys(self._find.arguments, idempotency_key)
        answer = self._client.read(self._find.tool, arguments)
        parent, _, last = self._find.result.rpartition(".")
        holder = read_path(answer, parent) if parent else answer
        # A missing field may be a wrong map, and "not found" would send the message again.
        if not isinstance(holder, dict) or last not in holder:
            raise WorldAnswerError("the world's answer does not say if the message exists")
        return str(holder[last]) if holder[last] is not None else None
