"""Makes a long conversation short without deciding anything.

    recent messages     stay as they were written
    older messages      the sentences that state something, word for word, with the same id;
                        then, while there is room, the most unusual of those that no pattern reads
    everything          stays in `memory_entries`; `ContextRetriever.original` reads it again

No model writes a summary, so nothing can be invented or reworded. A shortened conversation has to
mean the same to the code that decides which statement counts (`agents/evidence.py`); if it does
not, more of it is kept. A summary is a list of such sentences with their sources. It is a help for
reading: it approves nothing, and orders to the operator are left out of it.
"""

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from typing import Any

from fieldline_operator.agents import evidence
from fieldline_operator.agents import language as say
from fieldline_operator.common import canonical_json, sha256_text
from fieldline_operator.context.tokens import TokenCounter
from fieldline_operator.persistence.records import MemoryRow

VERSION = 1
KEEP_RECENT = 6
# Topics on which several statements can hold at once: the newest few are kept, so that repeating
# one of them cannot push everything else out.
STANDS_BESIDE = frozenset({"our_terms", "preference", "customer_commitment"})
SIDE_BY_SIDE = 5
ITEM_OVERHEAD = 120  # tokens of the labels around one message, where nobody measured them


class Authority(StrEnum):
    """Who stands behind a fact. Only the owner's and the application's records decide anything."""

    CUSTOMER = "customer_stated"
    UNVERIFIED = "unverified_claim"  # a customer about our prices, promises or approvals
    OWNER = "owner_confirmed"
    APPLICATION = "application_record"
    MODEL = "model_inference"


class Status(StrEnum):
    CURRENT = "current"
    SUPERSEDED = "superseded"
    UNCLEAR = "unclear"  # contradicts another one, or is in doubt
    STATED = "stated"  # several can stand side by side


@dataclass(frozen=True)
class Fact:
    fact_id: str
    topic: str
    value: str  # the sentence itself, never a paraphrase
    source: str  # memory entry
    event: str  # the message as the outside world knows it
    said_at: str | None
    recorded_at: str
    authority: str
    status: str
    replaced_by: str | None = None


@dataclass(frozen=True)
class Shortened:
    """`rows` in their old order. `excerpts` and `needed` hold entry ids."""

    rows: tuple[MemoryRow, ...]
    excerpts: frozenset[str] = frozenset()
    needed: frozenset[str] = frozenset()
    left_out: tuple[str, ...] = ()

    @property
    def compacted(self) -> bool:
        return bool(self.excerpts or self.left_out)


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE)


_OUR_SIDE = _any(
    r"\b(?:you|your \w+|the owner|someone from your)\b.*\b(?:agreed|promised|offered|approved|"
    r"confirmed|said|told|guaranteed)\b",
    r"\b(?:we|i) (?:were|was|have been) (?:promised|offered|told|guaranteed)\b",
)
_PREFERS = _any(
    r"\b(?:prefer|rather)\b", r"\bplease (?:only|always|never|do not|don't|use|write|keep)\b",
    r"\b(?:best|easiest) (?:way|time) to (?:reach|contact)\b",
)  # fmt: skip
_WHEN = _any(r"\b(?:start|need|deadline|ready|launch|live|decide|purchase|buy|order|until|by)\b")
_PROMISES = _any(r"\b(?:we|i)(?: will|'ll) (?:send|sign|pay|provide|prepare|order|call)\b")
_FITTING = [pattern for pair in say.FITS.values() for pattern in pair]


def topics_of(sentence: str) -> list[str]:
    """What a sentence speaks about. Empty for small talk."""
    found = []
    if _OUR_SIDE.search(sentence) or say.PRICE_CUT.search(sentence):
        found.append("our_terms")
    if say.is_question(sentence):
        if say.subjects(sentence) or say.PRICE.search(sentence) or say.COMPARISON.search(sentence):
            found.append("question")
        if any(p.search(sentence) for p in _FITTING):
            found.append("need")
        return found
    found += [topic for topic, read in evidence.READERS.items() if read(sentence)]
    if say.TIME.search(sentence) and _WHEN.search(sentence):
        found.append("timeline")
    speaks = (say.NEED, say.NEED_GONE, say.SETTING, *_FITTING)
    if say.subjects(sentence) or any(p.search(sentence) for p in speaks):
        found.append("need")
    if say.HANDLED_TODAY.search(sentence) and found:
        found.append("today")
    if _PREFERS.search(sentence):
        found.append("preference")
    if _PROMISES.search(sentence):
        found.append("customer_commitment")
    decides = (say.ACCEPT, say.NOT_ACCEPT, say.DECLINE, say.CORRECTION, say.PILOT, say.CALL)
    if any(p.search(sentence) for p in decides):
        found.append("decision")
    return found


def as_messages(rows: Iterable[MemoryRow]) -> list[evidence.Message]:
    return [
        evidence.Message(r.entry_id, r.content or "", r.said_at or r.created_at, r.said_in)
        for r in rows
    ]


# ---------------------------------------------------------------- the shorter conversation


def shorten(
    rows: Sequence[MemoryRow], counter: TokenCounter, limit: int, labels: int = ITEM_OVERHEAD
) -> Shortened:
    """Bring a conversation under `limit` tokens, or as close as its meaning allows."""
    size = {r.entry_id: counter.count(r.content or "") + labels for r in rows}
    if sum(size.values()) <= limit:
        return Shortened(tuple(rows))
    recent = _recent(rows, size, limit // 2)
    old, new = list(rows[: len(rows) - recent]), list(rows[len(rows) - recent :])
    short = [r for row in old if (r := _excerpt(row)).content]
    needed = _needed([*short, *new])
    room = limit - sum(size[r.entry_id] for r in new)
    kept: list[MemoryRow] = []
    cost = {r.entry_id: counter.count(r.content or "") + labels for r in short}
    for row in short:
        if row.entry_id in needed:
            kept.append(row)
            room -= cost[row.entry_id]
    # Then the newest of the others, in half of the room that is left. The patterns also take small
    # talk for a fact, and in a long conversation that would leave nothing for what they miss.
    half = room // 2
    for row in reversed(short):
        if row.entry_id not in needed and cost[row.entry_id] <= half:
            kept.append(row)
            half -= cost[row.entry_id]
            room -= cost[row.entry_id]
    kept.sort(key=old_order(old))
    meaning = _meaning(rows)
    fuller = _with_unread(old, kept, rows, counter, room, labels)
    if _meaning([*fuller, *new]) == meaning:
        kept = fuller
    elif _meaning([*kept, *new]) != meaning:
        # The patterns read more in the whole than in the parts. Better too long than wrong.
        whole = _speaking(rows)
        kept = [r for r in old if r.entry_id in whole or r.entry_id in {k.entry_id for k in kept}]
        needed |= whole
        if _meaning([*kept, *new]) != meaning:
            return Shortened(tuple(rows))
    ids = {r.entry_id for r in kept}
    unchanged = {r.entry_id: r.content for r in old}
    return Shortened(
        (*kept, *new),
        frozenset(r.entry_id for r in kept if r.content != unchanged[r.entry_id]),
        frozenset(needed & ids),
        tuple(r.entry_id for r in old if r.entry_id not in ids),
    )


def _with_unread(
    old: Sequence[MemoryRow],
    kept: Sequence[MemoryRow],
    rows: Sequence[MemoryRow],
    counter: TokenCounter,
    room: int,
    labels: int,
) -> list[MemoryRow]:
    """Fill the room that is left with sentences that no pattern reads. The patterns miss unusual
    wording, so what they do not know may still matter."""
    chosen = {r.entry_id: set((r.content or "").split("\n")) for r in kept}
    for sentence, row in unread(old, rows):
        cost = counter.count(sentence) + (0 if row.entry_id in chosen else labels)
        if cost <= room:
            chosen.setdefault(row.entry_id, set()).add(sentence)
            room -= cost
    whole = {r.entry_id: r for r in kept}
    result = []
    for row in old:
        if row.entry_id not in chosen:
            continue
        said = say.sentences(row.content or "")
        lines = [s for s in said if s in chosen[row.entry_id]]
        same = whole.get(row.entry_id)
        if same is not None and same.content == row.content:
            result.append(same)
        elif lines == said and not say.tries_to_instruct(row.content or ""):
            result.append(row)
        else:
            result.append(replace(row, content="\n".join(lines)))
    return result


def unread(old: Sequence[MemoryRow], rows: Sequence[MemoryRow]) -> list[tuple[str, MemoryRow]]:
    """Sentences without a known topic, the most unusual first: small talk repeats its words. Of
    sentences that say the same, only the newest is listed."""
    spread = Counter(w for r in rows for w in _words(r.content or ""))
    newest = {
        " ".join(s.lower().split()): (s, r)
        for r in old
        for s in say.sentences(r.content or "")
        if not topics_of(s)
    }
    found = list(newest.values())

    def unusual(sentence: str) -> float:
        words = _words(sentence)
        return sum(1 / spread[w] for w in words) / len(words) ** 0.5 if words else 0.0

    scored = [(unusual(s), n) for n, (s, _) in enumerate(found)]
    return [found[n] for score, n in sorted(scored, key=lambda x: (-x[0], -x[1])) if score]


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]{3,}", text.lower())) - _COMMON


def old_order(rows: Sequence[MemoryRow]) -> Any:
    place = {r.entry_id: n for n, r in enumerate(rows)}
    return lambda row: place[row.entry_id]


def _recent(rows: Sequence[MemoryRow], size: dict[str, int], room: int) -> int:
    """How many of the newest messages stay whole: at least one."""
    count = 0
    for row in reversed(rows[-KEEP_RECENT:]):
        room -= size[row.entry_id]
        if room < 0 and count:
            break
        count += 1
    return count


def _excerpt(row: MemoryRow) -> MemoryRow:
    """Its sentences that state something. Orders to the operator are no information."""
    said = say.sentences(row.content or "")
    telling = [s for s in said if topics_of(s)]
    everything = telling == said and not say.tries_to_instruct(row.content or "")
    return row if everything else replace(row, content="\n".join(telling))


def _speaking(rows: Sequence[MemoryRow]) -> set[str]:
    return {
        s.source
        for now in evidence.standing(as_messages(rows)).values()
        for s in ((now.latest,) if now.latest else now.outdated)
        if s
    }


def _needed(rows: Sequence[MemoryRow]) -> set[str]:
    """Without these the answer to "what counts now?" would change."""
    messages = as_messages(rows)
    needed = _speaking(rows)
    for now in evidence.standing(messages).values():
        if now.latest and now.outdated:
            needed.add(now.outdated[-1].source)  # shows that it was different before
    said = [(s, m.id) for m in messages for s in evidence.statements(m)]
    needed |= {source for _, source in evidence.open_needs(said)}
    mentions: dict[str, list[str]] = {}
    for message in messages:
        for sentence in say.sentences(message.text):
            for topic in topics_of(sentence):
                mentions.setdefault(topic, []).append(message.id)
    for topic, ids in mentions.items():
        needed |= set(ids[-SIDE_BY_SIDE:] if topic in STANDS_BESIDE else ids[-1:])
    problem = next(
        (m.id for m in messages if say.product_for(" ".join(evidence.statements(m)))), ""
    )
    return needed | ({problem} if problem else set())


def _meaning(rows: Sequence[MemoryRow]) -> dict[str, Any]:
    messages = as_messages(rows)
    said = [(s, m.id) for m in messages for s in evidence.statements(m)]
    return {
        **{t: (n.stance, n.latest) for t, n in evidence.standing(messages).items()},
        "needs": evidence.open_needs(said),
        "product": evidence.wanted_product(messages)[0],
    }


# ---------------------------------------------------------------- the facts


def facts(rows: Sequence[MemoryRow]) -> list[Fact]:
    """Every sentence that states something, with its source and whether it still counts."""
    standing = evidence.standing(as_messages(rows))
    found: list[Fact] = []
    for row in rows:
        for sentence in say.sentences(row.content or ""):
            for topic in topics_of(sentence):
                authority = Authority.UNVERIFIED if topic == "our_terms" else Authority.CUSTOMER
                found.append(
                    Fact(
                        _fact_id(row.entry_id, topic, sentence), topic, sentence, row.entry_id,
                        row.source_ref, row.said_at, row.created_at, authority,
                        _status(topic, sentence, row.entry_id, standing),
                    )
                )  # fmt: skip
    deciding = {f.topic: f.fact_id for f in found if f.status == Status.CURRENT}
    return [
        replace(f, replaced_by=deciding.get(f.topic)) if f.status == Status.SUPERSEDED else f
        for f in found
    ]


def _status(
    topic: str, sentence: str, source: str, standing: dict[str, evidence.Standing]
) -> Status:
    now = standing.get(topic)
    if now is None:
        return Status.STATED
    if now.latest is None:
        return Status.UNCLEAR
    if (now.latest.quote, now.latest.source) == (sentence, source):
        return Status.CURRENT
    outdated = any((s.quote, s.source) == (sentence, source) for s in now.outdated)
    return Status.SUPERSEDED if outdated else Status.STATED


def _fact_id(source: str, topic: str, sentence: str) -> str:
    return f"fct_{sha256_text(canonical_json([source, topic, sentence]))[:24]}"


def sources_hash(rows: Sequence[MemoryRow]) -> str:
    """Another message, another text or another order gives another summary."""
    return sha256_text(canonical_json([VERSION, *[[r.entry_id, r.content] for r in rows]]))


def summary(rows: Sequence[MemoryRow]) -> dict[str, Any]:
    """What is stored: all facts, and which messages they were read from."""
    return {
        "version": VERSION,
        "from": rows[0].entry_id,
        "to": rows[-1].entry_id,
        "messages": len(rows),
        "gave_orders": [r.entry_id for r in rows if say.tries_to_instruct(r.content or "")],
        "facts": [asdict(f) for f in facts(rows)],
        "unread": [
            {
                "said": s,
                "message": r.source_ref,
                "at": r.said_at or r.created_at,
                "authority": Authority.UNVERIFIED,  # nobody read it: it may be about our terms
            }
            for s, r in unread(rows, rows)
            if len(s) <= LONGEST
        ][:UNREAD],
    }


_WORD = re.compile(r"[a-z]{4,}")
_COMMON = frozenset({
    "about", "could", "does", "from", "have", "hello", "please", "thank", "thanks", "that",
    "their", "there", "they", "this", "were", "what", "when", "where", "which", "will", "with",
    "would", "your",
})  # fmt: skip
RECALLED = 3
UNREAD = 8  # sentences without a known topic that a summary repeats
LONGEST = 500  # characters. A longer sentence is named, not repeated: one mail could fill a summary


def recall(rows: Sequence[MemoryRow], questions: Iterable[str]) -> list[tuple[str, MemoryRow]]:
    """Older sentences that share the rarest words with an open question, best first."""
    wanted = set(_WORD.findall(" ".join(questions).lower())) - _COMMON
    said = [(s, r) for r in rows for s in say.sentences(r.content or "") if len(s) <= LONGEST]
    words = [set(_WORD.findall(s.lower())) & wanted for s, _ in said]
    spread = {w: sum(w in found for found in words) for w in wanted}
    scored = [(sum(1 / spread[w] for w in found), n) for n, found in enumerate(words) if found]
    return [said[n] for _, n in sorted(scored, key=lambda x: (-x[0], -x[1]))[:RECALLED]]


def shown(found: dict[str, Any]) -> dict[str, Any]:
    """The part of a stored summary that an agent gets: what counts, what is in doubt, and what
    was different before. The rest is counted, and can be read again."""
    every = found["facts"]
    keep: list[dict[str, Any]] = []
    for topic in dict.fromkeys(f["topic"] for f in every):
        group = [f for f in every if f["topic"] == topic]
        deciding = [f for f in group if f["status"] in (Status.CURRENT, Status.UNCLEAR)]
        before = [f for f in group if f["status"] == Status.SUPERSEDED][-1:]
        stated = [f for f in group if f["status"] == Status.STATED]
        stated = stated[-SIDE_BY_SIDE:] if topic in STANDS_BESIDE | {"need"} else stated[-1:]
        keep += [*before, *deciding[-SIDE_BY_SIDE:], *([] if deciding else stated)]
    known = {f["topic"] for f in every}
    return {
        "summary_of": {k: found[k] for k in ("messages", "from", "to", "version")},
        "facts": [
            {
                "id": f["fact_id"],
                "topic": f["topic"],
                **(
                    {"said": f["value"]}
                    if len(f["value"]) <= LONGEST
                    else {"said": None, "characters": len(f["value"])}
                ),
                "authority": f["authority"],
                "status": f["status"],
                "message": f["event"],
                "at": f["said_at"] or f["recorded_at"],
                **({"replaced_by": f["replaced_by"]} if f["replaced_by"] else {}),
            }
            for f in keep
        ],
        "facts_not_shown": len(every) - len(keep),
        "also_said": found["unread"],
        "unknown": [t for t in ("need", *evidence.READERS, "timeline") if t not in known],
        "messages_with_orders_ignored": len(found["gave_orders"]),
    }
