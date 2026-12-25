"""Who sent an event, decided before anything reads what it says.

A sender counts as identified if our own field holds one address, or if the usual other names for
that field hold exactly one, and it belongs to somebody we know. Everything else is not a guess
we may make: the caller then has to treat the message as if it could be from anybody.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Any

from fieldline_operator.messaging.contacts import AddressError, address_hash, normalize_address

# Names of fields, without case, `_` and `-`.
SENDERS = frozenset({
    "from", "fromaddress", "fromemail", "frommail", "sender", "senderaddress", "senderemail",
    "replyto", "email", "emailaddress", "mail", "mailaddress", "address", "contact",
    "contactemail", "author", "envelopefrom", "returnpath", "mailfrom", "customer", "prospect",
    "lead", "person", "user",
})  # fmt: skip
RECIPIENTS = frozenset({"to", "cc", "bcc", "recipient", "recipients", "toaddress", "toemail"})
TEXTS = frozenset({
    "text", "body", "subject", "message", "content", "html", "plain", "plaintext", "bodytext",
    "textbody", "htmlbody", "snippet",
})  # fmt: skip
# Bounded, so that a long line without an address stays cheap.
_FOUND = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){1,8}")


@dataclass(frozen=True)
class Sender:
    address: str | None  # in our own field, and readable
    others: tuple[str, ...]  # under other names, or beside it


def _plain(name: Any) -> str:
    return re.sub(r"[^a-z]", "", str(name).lower())


def _walk(value: Any, name: str = "") -> Iterator[tuple[str, Any]]:
    """Every field with its plain name, also nested ones, except those that name recipients."""
    stack = [(name, value)]
    while stack:
        found, inside = stack.pop()
        yield found, inside
        if isinstance(inside, dict):
            stack += [(_plain(k), v) for k, v in inside.items() if _plain(k) not in RECIPIENTS]
        elif isinstance(inside, (list, tuple)):
            stack += [(found, v) for v in inside]


def _addresses(value: Any) -> dict[str, str]:
    """By hash, so that two spellings of one address are one."""
    found = {}
    for _, inside in _walk(value):
        if isinstance(inside, str):
            for text in _FOUND.findall(inside.lower()):
                try:
                    found[address_hash(text)] = normalize_address(text)
                except AddressError:
                    continue
    return found


def sender_of(payload: Any, own_field: Any) -> Sender:
    """`own_field` is the value where the sender has to be."""
    address = None
    if isinstance(own_field, str):
        inside = _addresses(own_field)
        try:
            candidate = normalize_address(parseaddr(own_field)[1])
        except AddressError:
            candidate = None
        # Two addresses and no <...> that says which one it is: nobody can tell.
        if candidate and ("<" in own_field or len(inside) <= 1):
            address = candidate
    others = _addresses(own_field) if address is None else {}
    for name, value in _walk(payload):
        if name in SENDERS:
            others |= _addresses(value)
    if address is not None:
        others.pop(address_hash(address), None)
        if isinstance(own_field, str):  # a display name may contain any address
            for digest in _addresses(own_field):
                others.pop(digest, None)
    return Sender(address, tuple(others.values()))


def has_text_field(payload: Any) -> bool:
    return any(name in TEXTS and value is not None for name, value in _walk(payload))


def looks_like_a_message(payload: Any) -> bool:
    """For kinds of event that we do not know."""
    if not isinstance(payload, dict):
        return bool(_addresses(payload))
    return any(
        (name in SENDERS or name in TEXTS) and value not in (None, "", [], {})
        for name, value in _walk(payload)
    ) or bool(_addresses(payload))
