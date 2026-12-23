"""Deterministic reading and rendering of message content."""

import re
import unicodedata

from fieldline_operator.policy.model import Part, PartType
from fieldline_operator.registry.catalog import Catalog

_MONEY = re.compile(
    r"[$€£¥₹]\s*\d|\d\s*[$€£¥₹]"
    r"|\b(?:usd|eur|gbp|etb|chf|dollars?|euros?|pounds?|birr)\b"
    r"|\b\d+(?:[.,]\d+)?\s*k\b|\bfree of charge\b|\bfor free\b|\bno cost\b",
    re.IGNORECASE,
)
_DISCOUNT = re.compile(r"\bdiscount|\brebate\b|\d\s*%|\bpercent\b|\bcheaper\b", re.IGNORECASE)
_CAPABILITY = re.compile(
    r"\bguarantee|\bproven\b|\bcertified\b|\bcompliant\b|\bintegrat(?:e|es|ion)\b"
    r"|\bsupports?\b|\bsaves?\b|\bsavings\b|\bnever fails?\b|\balways works\b"
    r"|\b(?:harness|router|product|platform)\s+(?:can|will|handles?|delivers?|does)\b",
    re.IGNORECASE,
)

_OPT_OUT = re.compile(
    r"\bunsubscribe\b|\bopt(?:ed|ing)?[\s-]*out\b|^\W*stop\W*$"
    r"|\bstop (?:all )?(?:contact|email|e-mail|mail|messag|writ|send|call|bother|reaching)\w*"
    r"|\b(?:do not|don'?t|never|please no)\s+(?:ever\s+)?"
    r"(?:contact|email|e-mail|write|message|mail|call|reach out)\b"
    r"|\b(?:remove|delete|take)\s+(?:me|us|my|our)\b.*?\b(?:off|from|list|address|details|data)\b"
    r"|\bremove (?:me|us)\b|\bleave (?:me|us) alone\b"
    r"|\bno (?:more|further) (?:e-?mails?|messages?|contact)\b"
    r"|\bd[ée]sabonn\w*|\bne (?:me|nous) (?:contactez|écrivez) plus\b"
    r"|\bno (?:me|nos) (?:contacte|escriba)\w*|\babmelden\b|\bkeine (?:e-?mails|nachrichten)\b",
    re.IGNORECASE | re.MULTILINE,
)


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")  # zero-width characters
    return "\n".join(re.sub(r"[^\S\n]+", " ", line) for line in text.splitlines())


def is_opt_out(text: str) -> bool:
    """Leans towards yes: a wrong yes loses one prospect, a wrong no breaks a promise."""
    plain = _plain(text)
    return bool(_OPT_OUT.search(plain) or _OPT_OUT.search(plain.replace("\n", " ")))


def mentions_money(text: str) -> bool:
    return bool(_MONEY.search(_plain(text)))


def mentions_discount(text: str) -> bool:
    return bool(_DISCOUNT.search(_plain(text)))


def asserts_capability(text: str) -> bool:
    return bool(_CAPABILITY.search(_plain(text)))


def _render_part(part: Part, catalog: Catalog, contact_name: str) -> str:
    if part.type is PartType.TEXT:
        return part.text
    kind = "price" if part.type is PartType.DISCOUNT else part.type.value
    entry = catalog.get(kind, part.ref)
    if entry is None:
        raise ValueError(f"unknown {kind} {part.ref}")
    if part.type is PartType.CLAIM:
        return str(entry["wording"])
    if part.type is PartType.TEMPLATE:
        return str(entry["body"]).replace("{contact_name}", contact_name)
    price = f"{entry['amount']} {entry['currency']} per {entry['unit']}"
    if part.type is PartType.DISCOUNT:
        return f"{part.percent}% discount on the price of {price}."
    return f"Price: {price}."


def render(parts: tuple[Part, ...], catalog: Catalog, contact_name: str | None) -> str:
    return "\n\n".join(_render_part(p, catalog, contact_name or "there") for p in parts)
