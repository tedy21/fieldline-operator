"""Deterministic reading and rendering of message content."""

import re
import unicodedata
from enum import StrEnum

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


# Signs of an unhappy reader that are not a plain request to stop.
_UNEASY = re.compile(
    r"\bnot interested\b|\bno,? thanks?\b|\benough\b|\bspam\w*|\bharass\w*|\bannoy\w*"
    r"|\bgdpr\b|\bprivacy\b|\bdata protection\b|\blawyer\b|\blegal action\b|\breport (?:you|this)\b"
    r"|\b(?:please|just|now) stop\b|\bstop (?:this|it|that|now|please)\b|\bgo away\b|\bfed up\b"
    r"|\btoo many\b|\bblock(?:ed|ing)? you\b|\bwho gave you\b|\bhow did you get\b"
    r"|\bnever asked\b|\bdid(?:n't| not) (?:ask|sign up)\b|\bplease don'?t\b|\bleave\b.*\balone\b"
    r"|\bnot (?:now|this|at this)\b|\bhear from you\b|\bremove\b|\bdelete\b"
    # Polite, indirect ways to ask for less or no contact.
    r"|\bnot (?:to )?be (?:contacted|in contact|in touch)\b|\b(?:do not|don'?t) write\b"
    r"|\b(?:some|more) space\b|\bkeep (?:writing|e-?mailing|messaging|contacting|sending)\b"
    r"|\bwhy am i (?:getting|receiving)\b"
    r"|\b(?:want|like|wish|need) to (?:receive|get) (?:these|your)\b"
    r"|\b(?:pause|end|stop|continue|leave) (?:this|the|our) "
    r"(?:conversation|contact|exchange|thread)\b"
    r"|\bhold off\b|\bwe are done here\b|\blose my (?:address|number|contact)\b"
    r"|\bbit much\b|\bfewer (?:of (?:these|your)|e-?mails?|messages?|mails?)\b"
    r"|\bnot talk (?:any ?more|again|any longer)\b|\bwithout your (?:e-?mails?|messages?|mails?)\b",
    re.IGNORECASE,
)
# Words that show a text is English. A message with almost none of them is one this code cannot
# read, in whatever language, so a person has to.
_ENGLISH = frozenset(
    """
    about after all and any are ask been before best but call could day did does from get give
    good great has hello help hey hi how if interested its just kind know let like look looking
    meet meeting more much my need next not okay ok our out please question questions regards see
    should some soon sounds sure talk team tell than thank thanks that the their them then there
    these they this time too use very want week were what when where which who why with work works
    would yes you your
    """.split()  # noqa: SIM905
)
# Common in English and in other languages too ("no me escribas", "do mnie"), so no evidence.
_SHARED = frozenset(
    [
        "a",
        "also",
        "am",
        "an",
        "as",
        "at",
        "be",
        "best",
        "by",
        "can",
        "die",
        "do",
        "for",
        "go",
        "had",
        "have",
        "i",
        "in",
        "is",
        "it",
        "me",
        "no",
        "of",
        "on",
        "one",
        "or",
        "per",
        "send",
        "so",
        "to",
        "us",
        "was",
        "we",
        "will",
    ]
)
MIN_ENGLISH_SHARE = 0.2


class ContactWish(StrEnum):
    OPT_OUT = "opt_out"
    UNCLEAR = "unclear"
    NO_OBJECTION = "no_objection"


def _is_readable(line: str) -> bool:
    words = [w.split("'")[0] for w in re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", line.lower())]
    telling = [w for w in words if w not in _SHARED]
    english = sum(w in _ENGLISH for w in telling)
    return bool(telling) and english / len(telling) >= MIN_ENGLISH_SHARE


def contact_wish(text: str) -> ContactWish:
    """Does the sender still want to hear from us? Anything this cannot read is UNCLEAR."""
    if is_opt_out(text):
        return ContactWish.OPT_OUT
    plain = _plain(text)
    lines = [line for line in plain.splitlines() if len(line.split()) >= 4]
    if (
        _UNEASY.search(plain.replace("\n", " "))
        or not _is_readable(plain)
        or not all(_is_readable(line) for line in lines)
    ):
        return ContactWish.UNCLEAR
    return ContactWish.NO_OBJECTION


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
    if part.type is PartType.PRODUCT:
        return "\n".join(
            [
                f"{entry['name']}: {entry['description']}",
                "What you get:",
                *[f"- {text}" for text in entry["deliverables"]],
                "Limits:",
                *[f"- {text}" for text in entry["limitations"]],
            ]
        )
    price = f"{entry['amount']} {entry['currency']} per {entry['unit']}"
    if part.type is PartType.DISCOUNT:
        return f"{part.percent}% discount on the price of {price}."
    return f"Price: {price}."


def render(parts: tuple[Part, ...], catalog: Catalog, contact_name: str | None) -> str:
    return "\n\n".join(_render_part(p, catalog, contact_name or "there") for p in parts)
