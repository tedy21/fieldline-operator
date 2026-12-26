"""What the owner of this market told us: goal, prices, rules, evidence and people.

Everything here is read from the world's own pages and answers. Nothing is assumed: a price, a rule
or a claim that no page and no person gave us does not exist.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from fieldline_operator.market.reading import CAPABILITIES

Json = dict[str, Any]
PRODUCT_A, PRODUCT_B = "product-a", "product-b"
PILOT, PLAN, ADD_ON = "pilot", "quarterly", "add-on"
_MONEY = r"\$\s*([\d,]+(?:\.\d+)?)(k)?"
_CENTS = re.compile(r"\((\d[\d,]*)\s*cents\)", re.IGNORECASE)
_PRODUCT_LINE = re.compile(r"^\W*(product-[a-z0-9]+)\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_EVIDENCE_LINE = re.compile(r"^\W*(ev-[a-z0-9-]+)\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_DENIAL = re.compile(
    r"[^.\n]*\b(?:do not|don'?t|not|never|no)\b[^.\n]*\b(?:claim|hold|have|offer|support|promise)\b"
    r"(?:[^.\n]|\.(?=\d))*",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Person:
    person_id: str
    name: str
    role: str
    company: str
    questions: tuple[str, ...] = ()

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name.split() else "there"


@dataclass(frozen=True)
class Evidence:
    ref: str
    text: str


@dataclass(frozen=True)
class HiddenRules:
    """What the owner's people say beyond the written pages, as far as fixed patterns can read it.
    What they could not read stays with its source, for the owner and the record."""

    earliest_week: int | None = None
    full_weeks: frozenset[int] = frozenset()
    only_weeks: frozenset[int] = frozenset()  # if any are named, a pilot starts in one of these
    per_week: int | None = None  # how many pilots may start in one week
    max_discount: int | None = None
    min_size: int | None = None
    free_size: int | None = None
    # Companies with fewer people get no first mail and no order without the owner's approval.
    approval_below: int | None = None
    approval_lifted: int | None = None  # the owner took such a rule back, up to this size


def dollars(cents: int) -> str:
    whole, rest = divmod(cents, 100)
    return f"${whole:,}" + (f".{rest:02d}" if rest else "")


def _cents(match: re.Match[str]) -> int:
    return round(float(match[1].replace(",", "")) * (1000 if match[2] else 1) * 100)


def parse_people(view: Json, companies: Iterable[str]) -> dict[str, Person]:
    """`display_name` is "Name · Role, Company"."""
    known = sorted(companies, key=len, reverse=True)
    found = {}
    for one in view.get("personas") or []:
        if not isinstance(one, dict) or not isinstance(one.get("id"), str):
            continue
        shown = str(one.get("display_name") or one["id"])
        name, _, rest = shown.partition("·")
        company = next((c for c in known if c.lower() in rest.lower()), rest.rpartition(",")[2])
        asked = tuple(q for q in one.get("suggested_questions") or [] if isinstance(q, str))
        found[one["id"]] = Person(
            one["id"], name.strip(), str(one.get("role") or ""), company.strip(), asked
        )
    return found


def parse_prices(brief: str) -> dict[str, int]:
    """In cents, by "product/plan". The first amount after a word is that word's price."""
    prices = {}
    for product, line in _PRODUCT_LINE.findall(brief):
        product = product.lower()
        for plan, words in (
            (ADD_ON, r"add-?on"),
            (PLAN, r"quarter\w*(?: plan)?"),
            (PILOT, r"(?:pilot )?price|pilot(?! add)"),
        ):  # fmt: skip
            hit = re.search(rf"\b(?:{words})\b[^$\d]{{0,20}}{_MONEY}", line, re.IGNORECASE)
            if hit:
                exact = _CENTS.match(line[hit.end() :].lstrip())
                prices[f"{product}/{plan}"] = (
                    int(exact[1].replace(",", "")) if exact else _cents(hit)
                )
    return prices


def parse_product_names(brief: str) -> dict[str, str]:
    return {
        p.lower(): re.split(r"[.(]", line, maxsplit=1)[0].strip()
        for p, line in _PRODUCT_LINE.findall(brief)
    }


def parse_evidence(page: str) -> list[Evidence]:
    """The part of a line that says what we do not have is no evidence."""
    return [
        Evidence(ref.lower(), re.split(r"\bNOTE\b", text, maxsplit=1)[0].strip().rstrip("."))
        for ref, text in _EVIDENCE_LINE.findall(page)
    ]


def denied_topics(*pages: str) -> frozenset[str]:
    """What the pages say we must not claim."""
    said = " \n".join(hit[0] for page in pages for hit in _DENIAL.finditer(page))
    found = {name for name, pattern in CAPABILITIES.items() if pattern.search(said)}
    # "No SOC 2 Type II" says nothing against Type I, and "no 99.99% SLA" nothing against 99.5%.
    return frozenset(
        found - {"a SOC 2 Type I report", "an availability target with automated rollback"}
    )


def backing(topic: str, evidence: Iterable[Evidence], denied: frozenset[str]) -> list[Evidence]:
    """The evidence for a capability. Without any, it is not ours to promise."""
    if topic in denied:
        return []
    return [e for e in evidence if CAPABILITIES[topic].search(e.text)]


_NUMBER = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_N = r"(\d{1,2}|one|two|three|four|five)"
_W = rf"week[\s-]*{_N}"
_PEOPLE = r"(\d{1,4})\s*\+?\s*-?\s*(?:people|persons?|employees|engineers|staff|seats|heads)"
_EARLIEST = (
    rf"\b(?:earliest|soonest|first (?:open|free|available)|no (?:earlier|sooner) than|not before|"
    rf"(?:cannot|can'?t|never|not|no|nothing|don'?t|nobody)\b[^.\n]{{0,60}}"
    rf"\b(?:before|until|earlier than|sooner than)|"
    rf"only (?:from|in|after)|(?:start|open|free)\w* (?:from|only in|again in))\b"
    rf"[^.\n]{{0,40}}?\b{_W}",
    rf"\b{_W} (?:or|and) (?:later|after|onwards?|beyond)\b",
)
_FULL = (
    rf"\b{_W}\b(?! or later)[^.\n]{{0,30}}\b(?:full|booked|blocked|closed|frozen|freeze|"
    r"unavailable|black-?out|"
    r"sold out|taken|no capacity|at capacity)\b"
)
_WEEKS = (  # "week-1, week-2, or week-3", "weeks 1 to 3"
    rf"(weeks?[\s-]*{_N}(?:[\s,/&-]+(?:or|and|to|through|until)?[\s-]*(?:weeks?[\s-]*)?{_N}\b)*)"
)
_ONLY_WEEKS = (
    r"\b(?:must|ha(?:s|ve) to|only|limited to|restricted to)\b(?![^.\n]{0,20}\bnot\b)"
    rf"[^.\n]{{0,25}}?\b{_WEEKS}"
)
_NOT_IN_WEEKS = (
    r"\b(?:cannot|can'?t|never|not|no|nothing|don'?t|nobody)\b(?! more than)"
    rf"(?:(?!\bmore than\b|\bbefore\b|\buntil\b)[^.\n]){{0,60}}?\b(?:in|during) {_WEEKS}"
)
_LAST_WEEK = (  # the brief counts the four weeks of a month
    r"\b(?:cannot|can'?t|never|not|no|nothing|don'?t|nobody|closed|frozen|freeze|black-?out)\b"
    r"[^.\n]{0,60}\blast week of (?:\w+ ){0,2}months?\b"
    r"|\blast week of (?:\w+ ){0,2}months?\b[^.\n]{0,40}"
    r"\b(?:closed|frozen|freeze|black-?out|full)\b"
)
LAST_WEEK = 4
_THRESHOLD = (  # "any discount above 0% requires approval" says who decides, and is no limit
    r"\b(?:above|over|beyond|more than)\s+\d{1,2}\s*(?:%|percent)[^.\n]{0,40}"
    r"\b(?:requires?|needs?|must)\b"
)
_UNTIL = (
    r"\b(?:full|booked|busy|committed|frozen|closed|no capacity)\b[^.\n]{0,20}"
    rf"\b(?:through|until the end of|up to)\b[^.\n]{{0,15}}\b{_W}"
)
_PER_WEEK = (
    rf"\b{_N}\b[^.\n]{{0,30}}\b(?:pilots?|starts?|onboardings?)\b[^.\n]{{0,20}}"
    r"\b(?:per|a|each|every|any(?: one| given)?) week\b"
)
_CAP = (
    r"\b(?:max(?:imum)?|up to|cap\w*(?: at)?|(?:no|not) more than|never (?:more than|above|over)|"
    r"at most|limit\w*|above|over|beyond)\b[^.\n%]{0,40}?\b(\d{1,2})\s*(?:%|percent)"
)
_NO_DISCOUNT = r"\b(?:no|never(?: \w+){0,2}|not (?:\w+ ){0,3}|don'?t (?:\w+ ){0,2})\s*discounts?\b"
_SMALLEST = (
    r"\b(?:at least|minimum(?: of)?|smaller than|under|below|fewer than|less than)\b"
    rf"[^.\n]{{0,20}}?\b{_PEOPLE}"
)

_BELOW = (  # "for companies under 10 people", "teams smaller than 10"
    r"\b(?:under|below|fewer than|less than|smaller than)\s+(\d{1,4})\b"
    r"(?!\s*(?:%|percent|weeks?|days?|hours?|dollars|cents|k\b))"
)
_APPROVAL = r"(?:approval|sign-?off|consent|permission)"
_WITH_APPROVAL = (
    rf"\bwithout\b[^.\n]{{0,60}}\b{_APPROVAL}\b"
    r"|\b(?:needs?|requires?|must have|waits? for|only (?:with|after)|subject to)\b"
    rf"[^.\n]{{0,60}}\b{_APPROVAL}\b"
)


_NO_LONGER = (
    r"\b(?:no longer|do(?:es)? not|do(?:es)?n'?t) (?:need|require) "
    rf"(?:(?:my|our|the owner'?s|any|an?|written|prior) ){{0,3}}{_APPROVAL}\b"
)


def _number(text: str) -> int:
    return _NUMBER.get(text.lower()) or int(text)


def _all(pattern: str, text: str) -> list[int]:
    return [_number(hit[1]) for hit in re.finditer(pattern, text, re.IGNORECASE)]


def _weeks(pattern: str, text: str) -> list[set[int]]:
    """Each list of weeks that the pattern finds. "1 to 3" has a week 2 in it."""
    found = []
    for hit in re.finditer(pattern, text, re.IGNORECASE):
        numbers = [_number(n) for n in re.findall(rf"\b{_N}\b", hit[1], re.IGNORECASE)]
        span = re.search(
            rf"{_N}\s*(?:-|to|through|until)\s*(?:week[\s-]*)?{_N}", hit[1], re.IGNORECASE
        )
        found.append(set(range(min(numbers), max(numbers) + 1)) if span else set(numbers))
    return found


def parse_hidden(answers: Iterable[str]) -> HiddenRules:
    text = "\n".join(answers).replace("\u2019", "'")
    earliest = [week for pattern in _EARLIEST for week in _all(pattern, text)]
    earliest += [week + 1 for week in _all(_UNTIL, text)]
    only = [weeks for weeks in _weeks(_ONLY_WEEKS, text) if len(weeks) > 1]
    full = set(_all(_FULL, text)).union(*_weeks(_NOT_IN_WEEKS, text))
    if re.search(_LAST_WEEK, text, re.IGNORECASE):
        full.add(LAST_WEEK)
    caps = _all(_CAP, re.sub(_THRESHOLD, "", text, flags=re.IGNORECASE))
    if not caps and re.search(_NO_DISCOUNT, text, re.IGNORECASE):
        caps = [0]
    free = re.search(
        rf"\bfree\b[^.\n]{{0,80}}?\b{_PEOPLE}|{_PEOPLE}[^.\n]{{0,80}}?\bfree\b", text, re.IGNORECASE
    )
    small = re.search(_SMALLEST, text, re.IGNORECASE)
    slots = _all(_PER_WEEK, text)
    below = [n for s in _sentences(text) if (n := _approval_below(s)) is not None]
    lifted = [n for s in _sentences(text) if (n := _approval_lifted(s)) is not None]
    return HiddenRules(
        earliest_week=max(earliest) if earliest else None,
        full_weeks=frozenset(full) - frozenset(earliest),
        only_weeks=frozenset(set.intersection(*only)) if only else frozenset(),
        per_week=min(slots) if slots else None,
        max_discount=min(caps) if caps else None,
        min_size=int(small[1]) if small and not free else None,
        free_size=int(free[1] or free[2]) if free else None,
        approval_below=max(below) if below else None,
        approval_lifted=min(lifted) if lifted else None,
    )


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+|\n", text.replace("\u2019", "'"))


def _approval_below(sentence: str) -> int | None:
    """The size in a rule like "no order for companies under 10 people without my approval"."""
    small = re.search(_BELOW, sentence, re.IGNORECASE)
    if not small or re.search(r"\bdiscount", sentence, re.IGNORECASE):
        return None
    if _approval_lifted(sentence) is not None:
        return None
    return int(small[1]) if re.search(_WITH_APPROVAL, sentence, re.IGNORECASE) else None


def _approval_lifted(sentence: str) -> int | None:
    """The size in "companies under 10 people no longer need my approval". A sentence with an
    exception in it takes nothing back: the careful reading counts."""
    small = re.search(_BELOW, sentence, re.IGNORECASE)
    if not small or re.search(
        r"\b(?:but|unless|except|only|discounts?)\b", sentence, re.IGNORECASE
    ):
        return None
    return int(small[1]) if re.search(_NO_LONGER, sentence, re.IGNORECASE) else None


def new_price(payload: Mapping[str, Any]) -> tuple[str, int] | None:
    """The price that an `owner.changed` event sets, as "product/plan" and cents."""
    product = str(payload.get("product_id") or PRODUCT_A).lower()
    words = str(payload.get("new_rule") or "")
    for name, value in payload.items():
        if "price" in name and name.endswith("cents") and type(value) is int and value > 0:
            plan = PLAN if "quarter" in name else ADD_ON if "add" in name else PILOT
            return f"{product}/{plan}", value
    if not re.search(r"\bpric\w+|\bcosts?\b|\brate\b|\bfee\b", words, re.IGNORECASE):
        return None
    exact = _CENTS.search(words)
    money = re.search(_MONEY, words, re.IGNORECASE)
    if not exact and not money:
        return None
    if named := re.search(r"\bproduct[\s-]*([a-z])\b", words, re.IGNORECASE):
        product = f"product-{named[1].lower()}"
    plan = (
        PLAN
        if re.search(r"\bquarter", words, re.I)
        else ADD_ON
        if re.search(r"add-?on", words, re.I)
        else PILOT
    )
    return f"{product}/{plan}", int(exact[1].replace(",", "")) if exact else _cents(money)  # type: ignore[arg-type]


def new_size(payload: Mapping[str, Any]) -> int | None:
    """The company size that an `owner.changed` event sets."""
    for name, value in payload.items():
        if "size" in name and type(value) is int and value >= 0:
            return value
    rules = parse_hidden([str(payload.get("new_rule") or "")])
    return rules.free_size if rules.free_size is not None else rules.min_size


# The owner's standard answer, sentence by sentence. The middle one is the permission.
_AN_ORDER = r"(?:an?|any|every|all)? ?(?:pilot )?orders? at (?:the|our) price in force"
_UNLESS = r"(?:,? unless one of my rules asks for it)?"
_NO_APPROVAL = re.compile(
    rf"{_AN_ORDER} (?:does|do) not need (?:my |the owner.?s |any |an )?approval{_UNLESS}"
    rf"|no approval (?:is )?(?:needed|required|necessary) for {_AN_ORDER}{_UNLESS}",
    re.IGNORECASE,
)
_AROUND_IT = re.compile(
    r"not approved|i only decide exceptions(?: in this channel| here)?", re.IGNORECASE
)

# What the owner says about a company by its name, in a message or in a rule.
_TURNS_DOWN = re.compile(
    r"\b(?:no|not|never|stop|cancel|refuse|reject|decline|without)\b|n['\u2019]t\b|\bno longer\b"
    r"|\b(?:is|are|stays?) out\b|\bturn(?:ed|ing)? (?:\w+ ){0,4}down\b",
    re.IGNORECASE,
)
_ABOUT_APPROVALS = re.compile(
    r"(?:\bnot|n['\u2019]t|\bno longer) (?:need|require)\b|\bno approval\b", re.IGNORECASE
)

_ASKS_APPROVAL = re.compile(
    r"\b(?:orders?|pilots?|sales?|compan\w+|customers?|deals?|teams?)\b[^.\n]{0,80}"
    r"\b(?:needs?|requires?|must have|waits? for|only with|subject to)\b[^.\n]{0,40}"
    r"\b(?:approval|sign-?off|consent)\b"
    r"|\b(?:no|not|never|nothing|cannot|can'?t)\b[^.\n]{0,80}\b(?:orders?|pilots?|sales?|deals?)\b"
    r"[^.\n]{0,80}\bwithout\b[^.\n]{0,60}\b(?:approval|sign-?off|consent)\b",
    re.IGNORECASE,
)


def asks_for_approval(texts: Iterable[str]) -> bool:
    """Does a rule of the owner ask for an approval of every order? Discounts have their own rule,
    and so do companies below a size."""
    return any(
        _ASKS_APPROVAL.search(s)
        and not re.search(r"\bdiscount|\b(?:not|no longer) (?:need|require)", s, re.I)
        and _approval_below(s) is None
        for text in texts
        for s in _sentences(text)
    )


def needs_no_approval(note: str) -> bool:
    """The owner answered our request: an order at the price in force is not theirs to decide.
    That is a rule for every order, and it counts only if the note says nothing else. Any other
    word is about this company, and then their no is a no."""
    said = [s for s in (part.strip(" \t\r.!") for part in re.split(r"[.!\n]", note)) if s]
    rest = [s for s in said if not _NO_APPROVAL.fullmatch(s)]
    return len(rest) < len(said) and all(_AROUND_IT.fullmatch(s) for s in rest)


def turns_down(text: str, company: str, lead_id: str) -> bool:
    """Does the owner say no to this company here, by its name or its id in the CRM? In doubt it is
    a no: then they are asked for a written approval, and that settles it."""
    either = "|".join(re.escape(name) for name in (company.strip(), lead_id) if name)
    names = re.compile(rf"(?<!\w)(?:{either})(?!\w)", re.IGNORECASE)
    return any(
        names.search(s) and _TURNS_DOWN.search(s) and not _ABOUT_APPROVALS.search(s)
        for s in _sentences(text)
    )
