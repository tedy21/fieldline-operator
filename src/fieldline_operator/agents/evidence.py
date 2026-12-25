"""Which statement of a person counts, when they said more than one thing.

    the newest message that speaks about a topic decides
    a "no" after a "yes" takes it back, and the other way round
    no reliable order, or doubt in the newest message -> UNCLEAR: ask, do not choose

Pure functions over the stored messages. Nothing is kept, so a restart, a repeated event or an old
checkpoint cannot leave a second opinion behind. The rules, the check of every answer and the
workflow use the same result. It reads fixed patterns: wording they do not know is not noticed.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from fieldline_operator.agents import language as say

Fact = Mapping[str, str | None]


class Stance(StrEnum):
    YES = "yes"
    NO = "no"
    UNCLEAR = "unclear"


@dataclass(frozen=True)
class Message:
    """One message, given in the order in which it was said."""

    id: str
    text: str
    at: str | None = None
    said_in: str | None = None


@dataclass(frozen=True)
class Statement:
    stance: Stance
    quote: str
    source: str


@dataclass(frozen=True)
class Standing:
    """What counts about one topic now. `latest` is None if it is unclear."""

    stance: Stance
    latest: Statement | None
    outdated: tuple[Statement, ...]


def _budget(sentence: str) -> Stance | None:
    if say.NO_BUDGET.search(sentence) or say.BUDGET_GONE.search(sentence):
        return Stance.NO
    if not say.BUDGET.search(sentence):
        return None
    doubtful = say.BUDGET_OPEN.search(sentence) or say.DONT_KNOW.search(sentence)
    return Stance.UNCLEAR if doubtful else Stance.YES


def _authority(sentence: str) -> Stance | None:
    if say.SOMEONE_ELSE.search(sentence):
        return Stance.NO
    if say.NOT_MINE.search(sentence):
        return Stance.UNCLEAR  # not this person, but nobody was named
    return Stance.YES if say.DECIDES.search(sentence) else None


def _buying(sentence: str) -> Stance | None:
    if say.NOT_BUYING.search(sentence) or say.BUYING_GONE.search(sentence):
        return Stance.NO
    if say.BUYING_OPEN.search(sentence):
        return Stance.UNCLEAR
    return Stance.YES if say.BUYING.search(sentence) else None


READERS: dict[str, Callable[[str], Stance | None]] = {
    "budget": _budget,
    "authority": _authority,
    "buying_intent": _buying,
}
# How a qualification record words each side.
WORDED: dict[str, dict[Stance, str]] = {
    "budget": {Stance.YES: "yes", Stance.NO: "no"},
    "authority": {Stance.YES: "decides", Stance.NO: "someone else decides"},
    "buying_intent": {Stance.YES: "buying", Stance.NO: "not buying"},
}


def statements(message: Message) -> list[str]:
    """Its sentences that say something. A question states nothing."""
    return [s for s in say.sentences(message.text) if not say.is_question(s)]


def standing(messages: Sequence[Message]) -> dict[str, Standing]:
    stated = [(m, statements(m)) for m in messages]  # split once: this is the slow part
    found = {topic: _resolve(stated, read) for topic, read in READERS.items()}
    return {topic: result for topic, result in found.items() if result}


def unclear(messages: Sequence[Message]) -> list[str]:
    return [t for t, s in standing(messages).items() if s.stance is Stance.UNCLEAR]


def _resolve(
    stated: Sequence[tuple[Message, list[str]]], read: Callable[[str], Stance | None]
) -> Standing | None:
    speaking = []
    for message, lines in stated:
        said = [Statement(stance, s, message.id) for s in lines if (stance := read(s))]
        if said:
            speaking.append((message, said))
    if not speaking:
        return None
    message, said = speaking[-1]
    everything = [s for _, group in speaking for s in group]
    decided = _of_one_message(message, said)
    if decided and _order_is_known(message, decided, speaking[:-1]):
        outdated = tuple(s for s in everything if s.stance is not decided.stance)
        return Standing(decided.stance, decided, outdated)
    return Standing(Stance.UNCLEAR, None, tuple(everything))


def _of_one_message(message: Message, said: list[Statement]) -> Statement | None:
    """The last sentence decides if all agree, or if the message says that it corrects itself."""
    last = said[-1]
    agree = {s.stance for s in said} == {last.stance}
    if last.stance is Stance.UNCLEAR or not (agree or _corrects(message, last)):
        return None
    return last


def _corrects(message: Message, last: Statement) -> bool:
    """A word of correction, in the statement itself or before it."""
    lines = statements(message)
    return any(say.CORRECTION.search(s) for s in lines[: lines.index(last.quote) + 1])


def _order_is_known(
    message: Message, last: Statement, earlier: list[tuple[Message, list[Statement]]]
) -> bool:
    against = [m for m, said in earlier if any(s.stance is not last.stance for s in said)]
    if not against:
        return True
    same_moment = any((m.said_in, m.at) == (message.said_in, message.at) for m in against)
    if same_moment and not _corrects(message, last):
        return False
    # The same text as before the contradiction: meant again, or only sent again?
    text, seen = _squash(message.text), [m for m, _ in earlier]
    return not any(_squash(m.text) == text for m in seen[: seen.index(against[-1])])


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


# ---------------------------------------------------------------- needs


def open_needs(said: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """(sentence, source) of the needs that were not taken back later."""
    needs: list[tuple[str, str]] = []
    for sentence, source in said:
        subjects = set(say.subjects(sentence))
        if not subjects:
            continue
        if say.NEED_GONE.search(sentence):
            needs = [n for n in needs if not set(say.subjects(n[0])) <= subjects]
        else:
            needs.append((sentence, source))
    return needs


def wanted_product(messages: Sequence[Message]) -> tuple[str | None, set[str]]:
    """The product of a problem that replaced an earlier one, and the messages it replaced.

    Only if the person says so: a second problem may also come on top of the first.
    """
    named = [(m, p) for m in messages if (p := say.product_for(" ".join(statements(m))))]
    if len({p for _, p in named}) < 2:
        return None, set()
    last, product = named[-1]
    if not any(say.CORRECTION.search(s) for s in statements(last)):
        return None, set()
    return product, {m.id for m, p in named if p != product}


# ---------------------------------------------------------------- against an answer or a record


def rests_on_outdated(quote: str | None, now: Standing) -> bool:
    """Does this quote repeat what was taken back, and not what replaced it?"""
    text = _squash(quote or "")
    current = now.latest is not None and _squash(now.latest.quote) in text
    return not current and any(_squash(s.quote) in text for s in now.outdated)


def _agrees(topic: str, fact: Fact, now: Standing) -> bool:
    if now.stance is Stance.UNCLEAR or rests_on_outdated(fact["quote"], now):
        return False
    # Who decides may be worded in any way. The other two have fixed values.
    return topic == "authority" or fact["value"] == WORDED[topic][now.stance]


def taken_back(record: Mapping[str, Fact], messages: Sequence[Message]) -> list[str]:
    """Topics on which a stored record rests, and which the person sees differently now."""
    changed = [
        topic
        for topic, now in standing(messages).items()
        if record[topic]["status"] == "fact" and not _agrees(topic, record[topic], now)
    ]
    product, _ = wanted_product(messages)
    if product and product != record["product_interest"]["value"]:
        changed.append("problem")
    return changed


def is_late(messages: Sequence[Message], message_id: str, read: set[str]) -> bool:
    """Was a message that was said after this one already read?"""
    ids = [m.id for m in messages]
    return message_id in ids and any(i in read for i in ids[ids.index(message_id) + 1 :])
