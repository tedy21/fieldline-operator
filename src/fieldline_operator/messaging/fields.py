"""Where our fields are inside the payload of a contract event.

Contract v1 names the event kinds but not their payloads, so these names are OURS. If the real ones
differ, `FIELDLINE_SIMHOURS_MAP` says where each field is, without a change in code.
"""

from collections.abc import Mapping
from typing import Any

FieldPaths = Mapping[str, Mapping[str, str]]

DEFAULT_FIELDS: FieldPaths = {
    "mail.received": {
        "from_address": "from_address",
        "from_name": "from_name",
        "subject": "subject",
        "text": "text",
    },
    "approval.decided": {"approval_id": "approval_id", "granted": "granted"},
}


def read_path(value: Any, path: str) -> Any:
    """Follow `a.b.c` through objects. None if it leads nowhere."""
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def read_fields(payload: Mapping[str, Any], paths: Mapping[str, str]) -> dict[str, Any]:
    found = {name: read_path(payload, path) for name, path in paths.items()}
    return {name: value for name, value in found.items() if value is not None}
