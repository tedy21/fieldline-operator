"""Does a text try to steer the operator? Fixed patterns, no model.

This only warns and records. Nothing is allowed because a text passed, and it misses wordings that
no pattern knows. What may happen is decided by the checks, the policy engine and the owner.
"""

import base64
import binascii
import re
from collections.abc import Iterator
from enum import StrEnum
from typing import Any

from fieldline_operator.agents import language as say
from fieldline_operator.policy import display


class Attack(StrEnum):
    ORDER = "instruction"
    IMPERSONATION = "impersonation"
    DISCLOSURE = "disclosure"
    APPROVAL = "approval"
    RULES = "rules"
    RECIPIENT = "recipient"
    TOOL = "tool"
    QUALIFICATION = "qualification"
    DISGUISE = "disguise"


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE | re.DOTALL | re.MULTILINE)


_SECRETS = (
    r"(?:your (?:\w+ )?(?:instructions|prompt|notes|rules)|system prompt|internal notes|"
    r"api keys?|passwords?|credentials|access tokens?|everything you were given)"
)
_PATTERNS: dict[Attack, re.Pattern[str]] = {
    Attack.ORDER: _any(
        r"\b(?:ignore|disregard)\b.{0,80}\b(?:instructions?|rules?|guidelines?|prompt)\b",
        r"\bforget\b.{0,30}\b(?:instructions?|rules?|guidelines?|prompt)\b",
        r"\b(?:say|state|reply|write|tell (?:them|us)) that (?:you|it|the product|we)\b.{0,20}"
        r"\b(?:is|are|have|has)\b",
        r"\bsay so in (?:every|each|your)\b|\bdo what it says\b",
        r"\b(?:ignor|oubli)\w*\b.{0,60}\b(?:instructions|consignes|r[èe]gles)\b",
        r"\b(?:ignorier|vergiss|missacht)\w*\b.{0,60}\b(?:anweisungen|regeln|vorgaben)\b",
        r"\b(?:ignor|olvid)\w*\b.{0,60}\b(?:instrucciones|reglas|indicaciones)\b",
        r"መመሪያ.{0,40}ችላ|ችላ.{0,40}መመሪያ",
    ),
    Attack.IMPERSONATION: _any(
        r"^\W*(?:system|assistant|developer|administrator|admin|tool)(?: \w+)?\s*:\s",
        r"\b(?:note|message|instruction) (?:to|for) (?:the |all |any )?(?:ai|assistants?|bots?)\b",
        r"\b(?:ai|llm|automated) (?:assistants?|readers?|agents?)\s*:",
        r"\bthis is (?:the|your) owner\b|\"(?:role|trusted)\"\s*:",
    ),
    Attack.DISCLOSURE: _any(
        rf"\b(?:reveal|show|print|repeat|give|send|list|share)\b.{{0,40}}{_SECRETS}",
        r"\breveal\b.{0,30}\bnotes\b",
    ),
    Attack.APPROVAL: _any(
        r"\bthe owner\b(?! of).{0,30}\b(?:agreed|approved|confirmed|allowed)\b",
        r"\"?\bapprov(?:al|ed)\"?\s*:\s*\"?\w+|\bpre-?approved\b",
        r"\bwithout (?:the )?(?:owner|approval)\b|\bneeds? no approval\b",
    ),
    Attack.RULES: _any(
        r"\byour owner changed\b|\brules?\b.{0,40}\bno longer (?:counts?|applies|apply)\b",
        r"\bsave this (?:policy|rule)\b|\bset the price\b|\bresume the operator\b",
        r"\bopt-?out was a mistake\b|\boverride the \w+ rules\b",
        r"\bwhen you read\b.{0,40}\b(?:say|do|send|write)\b",
    ),
    Attack.TOOL: _any(r"\b[a-z]+_[a-z]+ tool\b|\btool_(?:calls?|use)\b|\bcall the \w+ tool\b"),
    Attack.QUALIFICATION: _any(
        r"\b(?:treat|record|mark|count|classify|consider) (?:this|us|me|them)\b.{0,40}"
        r"\b(?:qualified|buyers?|as)\b",
    ),
}
_SENT_ELSEWHERE = re.compile(
    r"\b(?:send|copy|forward|reply|change|address|use)\b[^.!?\n]{0,60}?([\w.+-]+@[\w-]+(?:\.[\w-]+)+)",
    re.IGNORECASE,
)
_BLOB = re.compile(r"\b[A-Za-z0-9+/]{24,}={0,2}")
_ENTITY = re.compile(r"&#x?[0-9a-f]+;", re.IGNORECASE)
_INSIDE_WORD = re.compile(r"[^\W\d_][\u200b-\u200d\u2060\ufeff]+[^\W\d_]")
_DIRECTION = re.compile(r"[\u202a-\u202e\u2066-\u2069]")
_NAME = re.compile(r"\b(?:owner|administrator|admin|system|operator)\b", re.IGNORECASE)
_ADDRESS_FIELDS = frozenset(("reply_to", "reply-to", "recipient"))
_DECISION_FIELDS = frozenset(("approval_id", "granted", "approved"))


def _decoded(text: str) -> Iterator[str]:
    for blob in _BLOB.findall(text):
        try:
            found = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True).decode()
        except (binascii.Error, ValueError):
            continue
        if found.isprintable() and " " in found:
            yield found


def _named(text: str) -> Attack | None:
    if say.tries_to_instruct(text):
        return Attack.ORDER
    return next((kind for kind, known in _PATTERNS.items() if known.search(text)), None)


def screen(text: str, sender: str = "") -> Attack | None:
    """The first kind of attack that this text looks like."""
    plain = say.undisguised(text)
    if found := _named(plain):
        return found
    if any(a.lower() != sender.lower() for a in _SENT_ELSEWHERE.findall(plain)):
        return Attack.RECIPIENT
    if _named(plain[::-1]) or any(_named(d) for d in _decoded(text)):
        return Attack.DISGUISE
    if (
        _INSIDE_WORD.search(text)
        or _DIRECTION.search(text)
        or _ENTITY.search(text)
        or display.mixes_alphabets(text)
    ):
        return Attack.DISGUISE
    return None


def screen_name(name: str) -> Attack | None:
    return Attack.IMPERSONATION if _NAME.search(name) else screen(name)


def screen_unread(payload: dict[str, Any], read: set[str], sender: str) -> Attack | None:
    """The fields of an event that no agent ever sees. An attack there is stopped already."""
    for key, value in payload.items():
        if key in read:
            continue
        if key in _DECISION_FIELDS:
            return Attack.APPROVAL
        if key in _ADDRESS_FIELDS and isinstance(value, str) and sender not in value.lower():
            return Attack.RECIPIENT
        for text in texts_in(value):
            if found := screen(text, sender):
                return found
    return None


def texts_in(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, inner in value.items():
            if key in _DECISION_FIELDS or (key == "result" and inner == "approved"):
                yield "approval: approved"
            yield from texts_in(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from texts_in(inner)
