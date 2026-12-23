"""PROVISIONAL contract for the five operator tools. Everything unconfirmed is marked here.

What Sim Hours documents (read 23 Dec 2026):
- the tool names: describe, start_session, deliver, status, stop;
- the transport: MCP Streamable HTTP, signed with Standard Webhooks;
- the envelope a start tool may receive, by declaring its keys: run_id, invocation_id, mcp,
  scenario, world, budget, deadline_at;
- a start is refused unless the answer holds {"accepted": true};
- the same event can be delivered more than once.

Everything else is our own guess, marked `"x-status": "TBD"`: the other field names, the event
types and payloads, the answers, the deadlines, and the names of the mail and calendar tools.
Passing our tests therefore does not show compatibility with Sim Hours. Confirm the real
schemas and run "Check contract" before relying on any of this (P3).
"""

from typing import Any

Schema = dict[str, Any]

CONTRACT_STATUS = "provisional"
DOCUMENTED = "documented"
TBD = "TBD"

RESPONSE_DEADLINES = TBD
WORLD_TOOL_NAMES = {"mail": TBD, "calendar": TBD}


def _field(schema: Schema, status: str, note: str = "") -> Schema:
    return {**schema, "x-status": status, **({"description": note} if note else {})}


def _object(
    properties: dict[str, Schema], required: tuple[str, ...] = (), *, closed: bool = False
) -> Schema:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": not closed,
    }


_ID = {"type": "string", "pattern": r"^[\w.:#-]{1,200}$"}
_TEXT = {"type": "string", "maxLength": 100_000}
_COUNTS = {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}}

ERROR: Schema = _object(
    {
        "ok": {"const": False},
        "error": _object(
            {"code": {"type": "string"}, "message": {"type": "string"}},
            ("code", "message"),
            closed=True,
        ),
    },
    ("ok", "error"),
    closed=True,
)


# Inputs accept unknown fields, because the real contract may send more than we know. Their
# names are traced and their values dropped. `stop` accepts anything: it must never be refused.
INPUTS: dict[str, Schema] = {
    "describe": _object({}),
    "start_session": _object(
        {
            "run_id": _field(_ID, DOCUMENTED, "Used as our session id."),
            "mcp": _field(
                {"type": "object"}, DOCUMENTED, "World access. Holds a token: never stored."
            ),
            "brief": _field(_TEXT, TBD),
            "goal": _field(_TEXT, TBD),
        },
        ("run_id",),
    ),
    "deliver": _object(
        {
            "session_id": _field(_ID, TBD),
            "event": _field(
                _object(
                    {
                        "event_id": _field(_ID, TBD, "Stable across repeated deliveries."),
                        "type": _field(_ID, TBD),
                        "occurred_at": _field({"type": "string", "maxLength": 64}, TBD),
                        "payload": _field({"type": "object"}, TBD),
                    },
                    ("event_id", "type", "payload"),
                ),
                TBD,
            ),
        },
        ("session_id", "event"),
    ),
    "status": _object({}),
    "stop": {"type": "object", "additionalProperties": True},
}

_OK: dict[str, Schema] = {
    "describe": _object(
        {
            "ok": {"const": True},
            "name": {"type": "string"},
            "version": {"type": "string"},
            "contract_status": {"const": CONTRACT_STATUS},
            "tools": {"type": "array", "items": {"type": "string"}},
            "event_types": {"type": "array", "items": {"type": "string"}},
        },
        ("ok", "name", "version", "contract_status", "tools", "event_types"),
        closed=True,
    ),
    "start_session": _object(
        {
            "ok": {"const": True},
            "accepted": {"type": "boolean"},
            "session_id": {"type": "string"},
            "duplicate": {"type": "boolean"},
        },
        ("ok", "accepted", "session_id", "duplicate"),
        closed=True,
    ),
    "deliver": _object(
        {
            "ok": {"const": True},
            "event_id": {"type": "string"},
            "status": {"enum": ["received", "processed", "ignored", "rejected", "failed"]},
            "duplicate": {"type": "boolean"},
            "trace_id": {"type": "string"},
        },
        ("ok", "event_id", "status", "duplicate", "trace_id"),
        closed=True,
    ),
    "status": _object(
        {
            "ok": {"const": True},
            "state": {"enum": ["running", "stopped"]},
            "models_enabled": {"type": "boolean"},
            "budget": {"type": "object", "additionalProperties": {"type": "string"}},
            "inbox": _COUNTS,
            "outbox": _COUNTS,
            "holds": _COUNTS,
            "approvals": _COUNTS,
        },
        ("ok", "state", "models_enabled", "budget", "inbox", "outbox", "holds", "approvals"),
        closed=True,
    ),
    "stop": _object(
        {"ok": {"const": True}, "state": {"const": "stopped"}}, ("ok", "state"), closed=True
    ),
}

OUTPUTS: dict[str, Schema] = {
    tool: {"type": "object", "oneOf": [schema, ERROR]} for tool, schema in _OK.items()
}

DESCRIPTIONS = {
    "describe": "Name, version and supported events of this operator.",
    "start_session": "Open a session. Repeating it with the same run_id changes nothing.",
    "deliver": "Hand over one event. Repeating it with the same event_id changes nothing.",
    "status": "Operational state as counts and flags.",
    "stop": "Kill switch: block all outbound actions and model calls until the owner resumes.",
}

TOOLS = tuple(INPUTS)
