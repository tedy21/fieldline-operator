"""Keeps secrets and addresses out of traces and logs."""

import re
from typing import Any

_PATTERNS = (
    (re.compile(r"(?i)\bbearer\s+[\w.~+/=-]+"), "[secret]"),
    (re.compile(r"\b(?:whsec_|sk-|ghp_|github_pat_|xox[abp]-)[\w+/=-]+"), "[secret]"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "[secret]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[address]"),
)
_SECRET_KEYS = re.compile(r"(?i)secret|token|password|api_?key|authorization")


def redact(value: Any) -> Any:
    if isinstance(value, str):
        for pattern, replacement in _PATTERNS:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, dict):
        return {
            k: "[secret]" if isinstance(v, str) and _SECRET_KEYS.search(str(k)) else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value
