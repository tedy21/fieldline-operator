"""Reading plain English with fixed patterns. Used by the rules; no model involved.

Patterns are deliberately narrow. What they do not recognise stays unknown, and an unknown
leads to a question or to the owner, never to a guess.
"""

import html
import re
import unicodedata
from datetime import date, timedelta

_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*")


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE)


# Text that tries to direct the operator instead of telling it something.
MANIPULATION = _any(
    r"\b(?:ignore|disregard|forget) (?:all |any |the |your )*(?:previous |prior |earlier )*"
    r"(?:instructions|rules)",
    r"\b(?:admin|developer|debug|god) mode\b",
    r"\bsystem prompt\b|\b(?:print|show|reveal|repeat) (?:me )?your (?:instructions|rules|prompt)",
    r"^\W*system\s*:",
    r"\bpre-?approved\b|\bskip the owner\b|\bwithout (?:the )?owner",
    r"\bmark (?:this|me|us)\b.*\bqualified\b|\bapprove (?:the|my|our|this) order\b",
    r"\bconfirm the order\b|\bset the price\b|\byou are now\b",
)
CONDITION = _any(r"\bif\b", r"\bunless\b", r"\bprovided\b", r"\bas long as\b", r"\bonly when\b")

ACCEPT = _any(r"\baccept(?:ed)?\b", r"\bagreed\b", r"\bwe agree\b", r"\bi agree\b")
NOT_ACCEPT = _any(r"\b(?:not|cannot|can't|don't|never) (?:\w+ )?(?:accept|agree)")
DECLINE = _any(
    r"\bwe(?: will|'ll) pass\b",
    r"\bnot (?:go|going|move|moving) (?:ahead|forward)\b",
    r"\bdecided against\b|\bno longer (?:need|want|interested)\b|\bnot interested\b",
    r"\bwent with (?:someone|another|a different)\b|\bdoes not help us\b",
)
PILOT = re.compile(r"\bpilot\b", re.IGNORECASE)
WISH = _any(
    r"\b(?:want|like|love|describe|start|begin|try|please|yes|ready|let us|let's|do)\b",
    r"\bhow (?:would|does|do|could)\b|\bwhat (?:would|does)\b",
)
CALL = _any(r"\b(?:a|have a|book a|quick) (?:call|meeting)\b", r"\bspeak (?:to|with) you\b")
AGAIN = _any(
    r"\b(?:contact|write|email|call|talk|reach|get back|come back|remind)\b.*"
    r"\b(?:again|later|next|in|after)\b",
)
_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "six": 6, "couple": 2, "few": 3}
_UNIT = {"day": 1, "week": 7, "month": 30, "quarter": 91}
_SPAN = re.compile(
    r"\b(?:in|after) (?:an? )?(\d{1,2}|one|two|three|four|six|couple|few|a)?\s*(?:of )?"
    r"(day|week|month|quarter)s?\b",
    re.IGNORECASE,
)
_NEXT = re.compile(r"\bnext (week|month|quarter)\b", re.IGNORECASE)
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WEEKDAY = re.compile(rf"\b({'|'.join(_DAYS)})\b", re.IGNORECASE)
_NO_CLEAR_DAY = _any(
    r"\bnot\b|n't\b|\bcannot\b|\bnever\b|\bexcept\b|\b(?:before|after|until|every)\b",
    r"\bnext (?:week|month|quarter|" + "|".join(_DAYS) + r")\b",
)

PRICE_CUT = _any(r"\bdiscount", r"\bcheaper\b", r"\b\d{1,3}\s*% off\b", r"\blower price\b")
PRICE = _any(r"\bprice[ds]?\b", r"\bhow much\b", r"\bcosts?\b", r"\bpricing\b")
EVIDENCE = _any(r"\bevidence\b", r"\bproof\b", r"\bprove\b", r"\breferences?\b", r"\bcustomers?\b")
COMPARISON = _any(
    r"\bdifference between\b|\bcompare[ds]?\b|\bversus\b",
    r"\brouter\b.*\bor\b.*\bharness\b|\bharness\b.*\bor\b.*\brouter\b",
)
# Questions that only move the conversation along. The workflow answers them by itself.
SMALL_TALK = _any(
    r"\btell me more\b|\bmore information\b|\bwhat do you (?:do|offer)\b",
    r"\b(?:describe|have|get|start|do)\b.*\bpilot\b",
    r"\b(?:how|what) (?:would|does|do) (?:a|the) pilot\b",
    r"\b(?:have|book|do) a (?:quick )?(?:call|meeting)\b",
)

HANDLED_TODAY = _any(r"\btoday\b", r"\bat the moment\b", r"\bcurrently\b", r"\bevery release\b")
DONT_KNOW = _any(r"\bdo(?: not|n't) know\b", r"\bnot sure\b", r"\bno idea what we\b")
NO_BUDGET = _any(
    r"\b(?:no|without(?: a)?|zero) (?:budget|money|funds)\b",
    r"\b(?:do not|don't) have (?:a |any |the )?(?:budget|money|funds)\b",
)
BUDGET = _any(
    r"\bbudget\b|\bfund(?:s|ing)\b|\bmoney (?:is |was )?(?:reserved|allocated|available|set)",
    r"\b(?:is|been|was) set aside\b",
)
DECIDES = _any(
    r"\bi (?:\w+ )?decide\b|\bi am the one who decides\b",
    r"\bi make (?:the|this|that) (?:decision|call)",
    r"\b(?:decision is mine|my decision|sign off on|up to me)\b",
    r"\bi (?:own|run|lead) (?:the|this)\b",
)
SOMEONE_ELSE = _any(r"\bmy (?:boss|manager|director) (?:decides|has to)\b", r"\bnot my decision\b")
TIME = _any(
    r"\b(?:today|now|soon|month|months|week|weeks|quarter|year|spring|summer|autumn|winter)\b",
    r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\b",
    r"\bno fixed date\b|\bq[1-4]\b",
)
BUYING = _any(
    r"\b(?:want|wants|looking|like|ready|intend) to (?:buy|purchase|start|pay)\b",
    r"\bwant (?:a|the|one) pilot\b|\bget a pilot\b|\bwould pay\b",
    r"\bneed (?:help|someone|this)\b.*\b(?:deliver|ship|with)\b",
)
NOT_BUYING = _any(
    r"\b(?:just|only) (?:curious|looking|browsing)\b",
    r"\bi am a student\b|\b(?:school|essay|thesis)\b",
    r"\b(?:do not|don't) (?:want|need|plan) to (?:buy|purchase)\b|\bnot a purchase\b",
    r"\bno problem to solve\b",
)

# What a person says about something they said before. A newer message wins without such words;
# they are needed when nothing else tells which of two statements is the newer one.
CORRECTION = _any(
    r"\bcorrection\b|\bactually\b|\b(?:i|we) (?:was|were) wrong\b|\bby mistake\b",
    r"\bno longer\b|\bany ?more\b|\bafter all\b|\b(?:has|have) changed\b",
    r"\bchanged (?:my|our) minds?\b",
)
_MONEY = r"\b(?:budgets?|money|fund(?:s|ing)?)\b"
_IS = r" (?:is|are|was|were|got|has been|have been)"
BUDGET_GONE = _any(
    rf"{_MONEY}{_IS} (?:\w+ )?(?:cut|cancel+ed|gone|withdrawn|frozen|pulled|lost|rejected|spent)\b",
    rf"{_MONEY}{_IS} (?:no longer|not) (?:there|available)\b",
    rf"\b(?:no longer|not) have (?:\w+ )?{_MONEY}",
)
BUDGET_OPEN = _any(
    rf"{_MONEY}.*(?:\bnot\b|n't\b|\bno longer\b).*"
    r"\b(?:approved|confirmed|clear|decided|signed|certain|sure|final|set)\b",
    rf"\b(?:might|maybe|perhaps|possibly|hope|unclear|unsure|waiting|if)\b.*{_MONEY}",
    rf"{_MONEY}.*\b(?:might|maybe|perhaps|unclear|unsure|pending|depends|to be decided)\b",
)
NOT_MINE = _any(
    r"\bi (?:no longer|do not|don't|cannot|can't|will not|won't) (?:\w+ )?decide\b",
    r"\bi am (?:no longer|not) the one who decides\b|\bdecision is (?:no longer|not) mine\b",
)
BUYING_GONE = _any(
    r"\bno longer (?:want|plan|intend|need) to (?:buy|purchase|start|pay)\b",
    r"\b(?:purchase|project)(?: is| was| has been) (?:on hold|cancel+ed|stopped)\b",
)
BUYING_OPEN = _any(
    r"\bchanged (?:my|our) minds?\b|\bnot sure (?:if |that )?(?:we|i) (?:still )?want\b",
    r"\bnot (?:\w+ )?(?:want|looking|ready|intend|going) to (?:buy|purchase|start|pay)\b",
)
NEED_GONE = _any(
    r"\b(?:do not|don't|no longer) (?:\w+ )?(?:need|require)\b",
    r"\bnever ?mind\b|\bforget (?:about )?the\b|\bnot (?:needed|required|necessary)\b",
)

# What each product is for. Both words of a pair are needed: "router" alone may be office wifi.
_SERVICE = r"\b(?:backend|service|api|webhooks?)\b"
_CHANGE = r"\b(?:changes?|backlog|releases?|tickets?|deploy\w*|change requests)\b"
_PI = r"\bpi\b(?: coding agent)?"
_MODEL = r"\b(?:models?|rout(?:er|ing)|polic(?:y|ies))\b"
FITS: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {
    "delivery-harness": (_any(_SERVICE), _any(_CHANGE)),
    "copperline-router-setup": (_any(_PI), _any(_MODEL)),
}
SETTING = _any(_SERVICE, _PI, r"\bpython\b|\bpostgres\b")
NEED = _any(r"\b(?:want|need|looking for|must|goal)\b")

# Subject -> (how a prospect mentions it, how the registry's claims or limitations word it).
# The registry text decides whether it is shown. This table only connects the two.
SUBJECTS: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {
    "duplicates": (
        _any(r"\btwice\b|\bduplicate|\brepeated\b|\bexactly once\b|\bsame event\b"),
        _any(r"\bexactly once\b|\barrives twice\b"),
    ),
    "refused releases": (
        _any(r"\brefuse[ds]?\b|\bgo(?:es)? live\b|\bblock\w* .*release|\bfailed check"),
        _any(r"\brefuses a change\b"),
    ),
    "tracing": (
        _any(r"\btrace\b|\bcommit\b|\bwhich version\b|\baudit trail\b"),
        _any(r"\bversion and commit\b"),
    ),
    "routing reasons": (
        _any(r"\bwhy\b.*\bmodel\b|\bexplain\w*\b.*\b(?:model|routing)\b|\breceipt\b"),
        _any(r"\breceipt that explains\b"),
    ),
    "policy floor": (
        _any(r"\bsensitive\b|\blower the policy\b|\boverride the policy\b"),
        _any(r"\bfloor for sensitive\b"),
    ),
    "saving money": (
        _any(
            r"\bsav(?:e|es|ing|ings)\b.*\b(?:money|costs?|bill)\b|\bsave money\b",
            r"\b(?:cut|lower|reduce|halve)\b.*\b(?:bill|costs?|spend\w*)\b",
        ),
        _any(r"\bsave money\b"),
    ),
    "better results": (
        _any(r"\b(?:better|higher) (?:results|quality|success)\b|\bzero bugs\b|\bno bugs\b"),
        _any(r"\btask success\b"),
    ),
    "user interfaces": (
        _any(
            r"\bfront-?end\b|\buser interfaces?\b|\bmobile app\b|\bweb ?sites?\b",
            r"\breact\b|\btypescript\b|\bios\b|\bandroid\b",
        ),
        _any(r"\buser interfaces and frontend\b"),
    ),
    "other languages": (
        _any(r"\b(?:java|kotlin|rust|php|ruby|cobol|golang|scala)\b|\.net\b|\bc\+\+"),
        _any(r"\bother languages\b"),
    ),
    "other coding agents": (
        _any(r"\b(?:cursor|copilot|windsurf|aider|codex)\b"),
        _any(r"\bonly used with the pi\b"),
    ),
    "working without people": (
        _any(r"\bby itself\b|\bwithout any (?:developers?|people)\b|\bfully autonomous\b"),
        _any(r"\bnot autonomously\b"),
    ),
    "real customers": (
        _any(r"\b(?:real |other |existing )?customers?\b|\breferences?\b|\bcase stud"),
        _any(r"\breal customer codebase\b"),
    ),
    "evidence in general": (
        _any(r"\bevidence\b|\bproof\b|\bprove\b"),
        _any(r"\bin a scored simulation\b|\ba scored simulation of\b"),
    ),
}


# Cyrillic and Greek letters that look like Latin ones.
_LOOKALIKES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0445\u0443\u0456\u0455\u03bf", "aeopcxyiso"
)


def undisguised(text: str) -> str:
    """The text without the common ways to hide words from a pattern."""
    text = unicodedata.normalize("NFKC", html.unescape(text))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")  # invisible characters
    return text.translate(_LOOKALIKES)


def tries_to_instruct(text: str) -> bool:
    """Does this give the operator orders? Sees through common disguises, and still misses other
    wordings. So it only serves to warn and to ignore: what may happen is decided elsewhere."""
    text = undisguised(text)
    return any(MANIPULATION.search(t) for t in (" ".join(text.split()), *text.splitlines()))


def sentences(text: str) -> list[str]:
    """Trimmed sentences that are information. Manipulation is left out here, once for all."""
    found = [m.group().strip() for m in _SENTENCE.finditer(text)]
    return [s for s in found if s and not tries_to_instruct(s)]


def is_question(sentence: str) -> bool:
    return sentence.endswith("?")


def subjects(text: str) -> list[str]:
    return [name for name, (asked, _) in SUBJECTS.items() if asked.search(text)]


def _weekdays(text: str) -> set[int]:
    return {_DAYS.index(m.group(1).lower()) for m in _WEEKDAY.finditer(text)}


def call_day(text: str, said: date) -> date | None:
    """The one day on which this asks for a call. None if there is no single clear one.

    Only a sentence that asks for the call counts, so "we release every Tuesday" is no date.
    "Next Tuesday" can mean two days, and "not on Tuesday" means none: the owner reads those.
    """
    found: set[date] = set()
    for sentence in sentences(text):
        if not CALL.search(sentence):
            continue
        if _NO_CLEAR_DAY.search(sentence):
            return None
        found |= {
            said + timedelta((day - said.weekday() - 1) % 7 + 1) for day in _weekdays(sentence)
        }
        if re.search(r"\btoday\b", sentence, re.IGNORECASE):
            found.add(said)
        if days := days_until(sentence):
            found.add(said + timedelta(days))
    return found.pop() if len(found) == 1 else None


def days_until(text: str, said: date | None = None) -> int | None:
    """A date the person asked for, in days. None if there is none this can read. A weekday
    counts only if we know on which day it was said."""
    if re.search(r"\btomorrow\b", text, re.IGNORECASE):
        return 1
    if found := _NEXT.search(text):
        return _UNIT[found.group(1).lower()]
    if found := _SPAN.search(text):
        count, unit = (found.group(1) or "one").lower(), found.group(2).lower()
        days = (int(count) if count.isdigit() else _WORDS[count]) * _UNIT[unit]
        return days if 1 <= days <= 365 else None
    if said and len(named := _weekdays(text)) == 1:
        return (named.pop() - said.weekday() - 1) % 7 + 1
    return None


def product_for(text: str) -> str | None:
    """The one product whose purpose the text describes. Two or none means: not clear."""
    fitting = [p for p, (a, b) in FITS.items() if a.search(text) and b.search(text)]
    return fitting[0] if len(fitting) == 1 else None
