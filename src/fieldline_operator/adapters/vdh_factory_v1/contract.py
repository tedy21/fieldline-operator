"""Factory contract v1: its version and the two calls a pilot needs. Transcribed from the
Week 2 harness (`src/vdh/frontdoor/contract.py`), which stays the authority. Nothing is imported
from there."""

from typing import Any

Schema = dict[str, Any]
VERSION = "1"
STATES = ["queued", "discovering", "building", "testing", "deploying", "live", "failed"]
_TEXT: Schema = {"type": "string", "minLength": 1}

SUBMIT_ORDER: Schema = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "order_id", "run_id", "kind", "client_name", "request_text", "world", "virtual_now",
    ],
    "properties": {
        "order_id": _TEXT,
        "run_id": _TEXT,
        "kind": {"enum": ["new_product", "change"]},
        "product_id": _TEXT,
        "client_name": _TEXT,
        "request_text": _TEXT,
        "world": {
            "type": "object",
            "required": ["mcp_url", "factory_token", "app_token"],
            "properties": {"mcp_url": _TEXT, "factory_token": _TEXT, "app_token": _TEXT},
        },
        "virtual_now": _TEXT,
        "model_gateway": {"type": "object"},
    },
    "if": {"properties": {"kind": {"const": "change"}}},
    "then": {"required": ["product_id"]},
}  # fmt: skip

SUBMIT_ORDER_RESULT: Schema = {
    "type": "object",
    "required": ["accepted", "message"],
    "properties": {
        "accepted": {"type": "boolean"},
        "product_id": {"type": ["string", "null"]},
        "message": {"type": "string"},
    },
}

ORDER_STATUS_RESULT: Schema = {
    "type": "object",
    "required": ["state"],
    "properties": {
        "state": {"enum": STATES},
        "stage": {"type": ["string", "null"]},
        "note": {"type": ["string", "null"]},
        "release": {},
    },
}
