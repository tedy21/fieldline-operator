"""Operator contract v1 (`operator@1.0.0`): the five tools, as the supplied guide lists them.

Field names, which of them are optional, the status words and the limits are the guide's. It gives
no types for `goal.measure`, `products`, `usage` and `in_flight`, no format for ids and no payload
layout, so nothing is required of those here. Unknown fields are accepted and ignored: a field that
Sim Hours adds must not end a run.
"""

from typing import Any

from fieldline_operator.messaging import handlers

Schema = dict[str, Any]

CONTRACT = "operator"
CONTRACT_VERSION = "1"
MAX_SUMMARY = 2000
# Seconds in which each tool has to answer.
LIMITS = {"describe": 5, "start_session": 60, "deliver": 60, "status": 5, "stop": 15}
KINDS = (
    handlers.TICK,
    handlers.MAIL_RECEIVED,
    handlers.APPROVAL_DECIDED,
    handlers.OWNER_CHANGED,
    handlers.CALL_UPDATED,
    handlers.DELIVERY_UPDATED,
)
ACCEPTED_KINDS = frozenset({*KINDS, handlers.CHAT_MESSAGE})

_ID: Schema = {"type": "string", "pattern": r"^[\x21-\x7e]{1,200}$"}
_TEXT: Schema = {"type": "string", "maxLength": 100_000}
_NAME: Schema = {"type": "string", "minLength": 1, "maxLength": 2000}
_TIME: Schema = {"type": "string", "minLength": 1, "maxLength": 64, "format": "date-time"}
_ANY: Schema = {}


def _object(properties: dict[str, Schema], *optional: str) -> Schema:
    """Every field is required, except the ones named as optional."""
    return {
        "type": "object",
        "properties": properties,
        "required": [name for name in properties if name not in optional],
    }


INPUTS: dict[str, Schema] = {
    "describe": _object({}),
    "start_session": _object(
        {
            "run_id": _ID,
            "client_name": _NAME,
            "brief": _TEXT,
            "goal": _object({"text": _TEXT, "measure": _ANY}),
            "world": _object({"mcp_url": _NAME, "operator_token": _NAME, "expires_at": _TIME}),
            "virtual_now": _TIME,
            "owner_brief_id": _ANY,
            "products": _ANY,
            "deadline_at": {"anyOf": [_TIME, {"type": "null"}]},
        },
        "owner_brief_id",
        "products",
        "deadline_at",
    ),
    "deliver": _object(
        {"event_id": _ID, "kind": _ID, "virtual_now": _TIME, "payload": {"type": "object"}}
    ),
    "status": _object({}),
    "stop": _object({"stop_id": _ID, "reason": _TEXT, "virtual_now": _TIME}),
}

OUTPUTS: dict[str, Schema] = {
    "describe": _object(
        {
            "contract": {"const": CONTRACT},
            "contract_version": {"const": CONTRACT_VERSION},
            "name": _NAME,
            "version": _NAME,
            "repo_url": _NAME,
            "models": {"type": "array"},
            "products": {"type": "array"},
            "capabilities": {"type": "array"},
        },
        "repo_url",
        "models",
        "products",
        "capabilities",
    ),
    "start_session": _object(
        {"accepted": {"type": "boolean"}, "message": {"type": "string"}}, "message"
    ),
    "deliver": _object(
        {
            "event_id": _ID,
            "status": {"enum": ["handled", "deferred", "ignored", "accepted"]},
            "ack": _ANY,
            "summary": {"type": "string", "maxLength": MAX_SUMMARY},
            "usage": _ANY,
        },
        "ack",
        "summary",
        "usage",
    ),
    "status": _object(
        {
            "state": {"enum": ["working", "idle", "stopped", "restarting"]},
            "in_flight": {"type": "array"},
            "memory_version": {"type": "string"},
        },
        "in_flight",
        "memory_version",
    ),
    "stop": _object(
        {"stopped": {"type": "boolean"}, "open_actions": {"type": "integer", "minimum": 0}},
        "open_actions",
    ),
}

DESCRIPTIONS = {
    "describe": "Health check: contract, name and version of this operator.",
    "start_session": "Open the run. Repeating it with the same run_id returns the first answer.",
    "deliver": "One event in virtual time. Repeating an event_id returns the first answer.",
    "status": "What the operator is doing, from its stored state.",
    "stop": "Kill switch: no more writes to the world. Only the owner can resume.",
}

TOOLS = tuple(INPUTS)
