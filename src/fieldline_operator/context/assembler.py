"""The Context Assembler: the one place where an agent's context is put together.

    task + agent record -> recipe -> read (retrieval) -> isolation check -> section budgets
                        -> assembled context + a record of what was supplied

A recipe lists what a task may see; it lives in the agent's registry record. Each section has
its own budget, so a long conversation can never push out product limits or approval status.
Whole items are dropped, never cut: half an entry could hide a limitation. Only a long conversation
is shortened, sentence by sentence (`compaction.py`). The whole then has to fit in tokens.
Whatever is dropped is recorded, and the agent is told. If something required does not fit,
nothing is assembled.
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from time import perf_counter
from typing import Any

from fieldline_operator.agents.retry import output_limit
from fieldline_operator.common import Clock, canonical_json, iso, new_id, sha256_text
from fieldline_operator.context.retrieval import MAY_BE_TRUSTED, ContextItem, ContextRetriever
from fieldline_operator.context.tokens import ModelLimits
from fieldline_operator.memory.service import Scope
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.workflow import ContextRecord, Prospect, Task


class ContextError(ValueError):
    """This context must not or cannot be built. Trying again would not help."""


class Section(StrEnum):
    PROSPECT = "prospect"
    CONVERSATION = "conversation"
    PRODUCT = "product"
    CLAIMS = "claims"
    TASK = "task"


# Recipe name -> its section. Instructions and help are always supplied, never requested.
SECTION_OF: dict[str, Section] = {
    "instructions": Section.TASK,
    "request": Section.TASK,
    "help": Section.TASK,
    "templates": Section.TASK,
    "brief": Section.TASK,
    "work": Section.TASK,
    "commitments": Section.TASK,
    "decisions": Section.TASK,
    "products": Section.PRODUCT,
    "prices": Section.PRODUCT,
    "claims": Section.CLAIMS,
    "message": Section.CONVERSATION,
    "conversation": Section.CONVERSATION,
    "recent": Section.CONVERSATION,
    "summary": Section.CONVERSATION,
    "qualification": Section.PROSPECT,
    "solution": Section.PROSPECT,
    "profile": Section.PROSPECT,
}
ALWAYS = ("instructions", "request", "help")
# Only these may be shortened, by leaving out whole items. All else must fit, or it fails.
DROPPABLE = frozenset(
    {"conversation", "claims", "profile", "brief", "work", "commitments", "recent"}
)
# What a person wrote themselves. A helper gets the question it was asked, not the
# conversation behind it.
HIDDEN_FROM_HELPERS = frozenset(
    {"message", "conversation", "profile", "commitments", "decisions", "recent", "summary"}
)
# What leaves first when the whole is too long in tokens. Inside one recipe the last item goes
# first; a conversation loses its oldest message and never its newest. Nothing else may leave.
LEAVES_FIRST = ("work", "brief", "claims", "commitments", "recent", "conversation", "profile")
SPARE = 4  # ids are random, so the labels of one message differ a little from the next
INPUT_TOKENS = 12_000  # for an agent record that names no limit
CONVERSATION_TOKENS = 6_000
# Replies that present a product. Others need one only to answer a question.
_OFFERS = frozenset({"propose", "pilot", "answer"})
# (task kind, recipe) that makes no sense without content.
MUST_EXIST = frozenset(
    {("read", "message"), ("solve", "qualification"), ("solve", "products"), ("assess", "products")}
)


@dataclass(frozen=True)
class SuppliedItem:
    recipe: str
    item: ContextItem
    excerpt: bool = False  # only the sentences that state something
    needed: bool = False  # without it, what counts now would change

    @property
    def id(self) -> str:
        return self.item.id

    @property
    def content(self) -> str:
        return self.item.content

    @property
    def section(self) -> Section:
        return SECTION_OF[self.recipe]

    def manifest(self) -> dict[str, Any]:
        """Everything but the text itself."""
        return {
            "section": self.section,
            "recipe": self.recipe,
            "id": self.item.id,
            "source": self.item.source,
            "at": self.item.at,
            "version": self.item.version,
            "origin": self.item.origin,
            "trusted": self.item.trusted,
            "approval": self.item.approval,
            "excerpt": self.excerpt,
            "chars": len(self.item.content),
            "sha256": sha256_text(self.item.content),
        }


@dataclass(frozen=True)
class Assembled:
    context_id: str
    items: tuple[SuppliedItem, ...]
    dropped: tuple[SuppliedItem, ...]
    max_output_tokens: int
    max_input_tokens: int | None = None
    # Numbers and ids for the trace, never text.
    report: dict[str, Any] = field(default_factory=dict)

    def of(self, recipe: str) -> tuple[SuppliedItem, ...]:
        return tuple(i for i in self.items if i.recipe == recipe)


Limits = Callable[[str], tuple[str | None, ModelLimits]]  # agent -> its model and that one's limits
Wire = Callable[[Task, Assembled], str]  # everything that would be sent to a model
Reader = Callable[[sqlite3.Connection, Prospect, Task], tuple[ContextItem, ...]]


class ContextAssembler:
    def __init__(
        self, retriever: ContextRetriever, clock: Clock, limits: Limits, wire: Wire
    ) -> None:
        self._limits = limits
        self._wire = wire
        self._read = retriever
        self._clock = clock
        self._readers: dict[str, Reader] = {
            "request": self._request,
            "help": self._help,
            "templates": self._templates,
            "products": self._products,
            "prices": self._prices,
            "claims": self._claims,
            "brief": lambda conn, prospect, task: self._read.brief(conn, task.session_id),
            "work": lambda conn, prospect, task: self._read.work_notes(conn, task.kind),
            "message": self._message,
            "conversation": lambda conn, prospect, task: self._read.conversation(
                conn, prospect.contact_id
            ),
            "decisions": lambda conn, prospect, task: self._read.decisions(conn, prospect),
            "recent": lambda conn, prospect, task: self._read.recent(conn, prospect.contact_id),
            "summary": self._summary,
            "commitments": lambda conn, prospect, task: self._read.commitments(conn, prospect),
            "profile": lambda conn, prospect, task: self._read.profile(prospect),
            "qualification": lambda conn, prospect, task: _one(
                self._read.agent_record(conn, prospect, "qualify", prospect.qualification_json)
            ),
            "solution": lambda conn, prospect, task: _one(
                self._read.agent_record(conn, prospect, "solve", prospect.solution_json)
            ),
        }

    def assemble(self, conn: sqlite3.Connection, task: Task) -> Assembled:
        """Build and record the context for one attempt, in the caller's transaction."""
        prospect = self._check_subject(conn, task)
        found = self._read.agent(conn, task.agent)
        recipe = found[0]["tasks"].get(task.kind) if found else None
        if found is None or recipe is None:
            raise ContextError("no registered agent for this task")
        record, instructions = found
        began = perf_counter()
        model, limits = self._limits(task.agent)
        tokens = record.get("context_tokens", {})
        most = tokens.get("input", INPUT_TOKENS)
        answer = output_limit(task, recipe["max_output_tokens"], limits, most)
        room = limits.room(answer, most)
        gone: list[SuppliedItem] = []
        place: int | None = None

        items = [SuppliedItem("instructions", instructions)]
        for name in dict.fromkeys((*ALWAYS[1:], *recipe["context"])):
            if task.parent_task_id and name in HIDDEN_FROM_HELPERS:
                continue
            if name == "conversation":
                place = len(items)
                continue
            read = self._readers[name](conn, prospect, task)
            if not read and (task.kind, name) in MUST_EXIST:
                raise ContextError(f"required context is missing: {name}")
            items += [SuppliedItem(name, item) for item in read]
        if place is not None:
            # Last, so that it is shortened to the room that the others really leave. What was
            # chosen for its meaning would otherwise be dropped again for its age.
            others = Assembled("", tuple(items), (), answer, room)
            wire = self._wire(task, others)
            share = min(tokens.get("conversation", CONVERSATION_TOKENS), limits.left(wire, room))
            labels = self._labels(conn, prospect, task, others, limits, wire)
            given, gone = self._conversation(conn, prospect, limits, share, labels)
            items[place:place] = given
        _check_isolation(items, prospect)

        kept, dropped = fit(items, record["section_budgets"])
        read_ms = (perf_counter() - began) * 1000
        draft = Assembled(new_id("ctx"), tuple(kept), (*gone, *dropped), answer, room)
        assembled, needed = self._fit_tokens(task, draft, limits, room)
        assembled.report.update(
            model=model or "none: the rules decide",
            token_counter=limits.counter.name,
            context_window=limits.context_window,
            budget_tokens=room,
            estimated_input_tokens=needed,
            reserved_output_tokens=answer,
            records_read=len(items) + len(gone),
            recent_messages=sum(
                i.recipe in ("message", "recent", "conversation") and not i.excerpt
                for i in assembled.items
            ),
            excerpts=sum(i.excerpt for i in assembled.items),
            summaries=len(assembled.of("summary")),
            left_out=len(assembled.dropped),
            compacted=bool(gone or any(i.excerpt for i in items) or assembled.of("summary")),
            retrieval_ms=round(read_ms, 1),
        )
        self._save(conn, task, assembled, record["section_budgets"])
        return assembled

    def _labels(
        self,
        conn: sqlite3.Connection,
        prospect: Prospect,
        task: Task,
        others: Assembled,
        limits: ModelLimits,
        wire: str,
    ) -> int:
        """Tokens around one message: its id, source and time. Measured, because ids differ."""
        sample = self._read.recent(conn, prospect.contact_id)
        if not sample:
            return 0
        items = tuple(SuppliedItem("conversation", i, excerpt=True) for i in sample)
        count = limits.counter.count
        added = count(self._wire(task, replace(others, items=(*others.items, *items)))) - count(
            wire
        )
        return max(added - sum(count(i.content) for i in sample), 0) // len(sample) + SPARE

    def _conversation(
        self,
        conn: sqlite3.Connection,
        prospect: Prospect,
        limits: ModelLimits,
        share: int,
        labels: int,
    ) -> tuple[list[SuppliedItem], list[SuppliedItem]]:
        given, gone, how = self._read.shortened(
            conn, prospect.contact_id, limits.counter, share, labels
        )
        return (
            [
                SuppliedItem("conversation", i, i.id in how.excerpts, i.id in how.needed)
                for i in given
            ],
            [SuppliedItem("conversation", i) for i in gone],
        )

    def _summary(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        questions = json.loads(task.input_json or "{}").get("questions", [])
        return _one(self._read.summary(conn, prospect, [q["quote"] for q in questions]))

    def _fit_tokens(
        self, task: Task, draft: Assembled, limits: ModelLimits, room: int
    ) -> tuple[Assembled, int]:
        """Measure what would really be sent, labels and schema included, and leave out whole
        items until it fits. What an answer needs is never left out: then nothing is sent."""
        while (needed := limits.needed(self._wire(task, draft))) > room:
            victim = _leaves_next(draft.items)
            if victim is None:
                raise ContextError(f"required context does not fit: {needed} of {room} tokens")
            draft = replace(
                draft,
                items=tuple(i for i in draft.items if i is not victim),
                dropped=(*draft.dropped, victim),
            )
        return draft, needed

    def _check_subject(self, conn: sqlite3.Connection, task: Task) -> Prospect:
        """The task, prospect, session and contact must belong together, and contact must
        still be allowed."""
        prospect = workflow.get_prospect(conn, task.prospect_id)
        if prospect is None or prospect.session_id != task.session_id:
            raise ContextError("the task and the prospect do not belong together")
        contact = self._read.contact(conn, prospect.contact_id)
        if contact is None:
            raise ContextError("unknown contact")
        if repo.is_opted_out(conn, contact.address_hash):
            raise ContextError("this contact opted out")
        if repo.is_on_hold(conn, contact.address_hash):
            raise ContextError("this contact is on hold")
        return prospect

    # ------------------------------------------------------------ readers that need the task

    def _message(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        event_id = json.loads(task.input_json or "{}").get("event_id", "")
        return _one(self._read.message(conn, task.session_id, event_id))

    def _templates(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        """Without the questions that this reply may not ask: the check would refuse them."""
        topics = json.loads(task.input_json or "{}").get("topics", [])
        return tuple(
            i
            for i in self._read.templates(conn)
            if not i.id.startswith("ask-") or i.id.removeprefix("ask-") in topics
        )

    def _products(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        about = _about(task)
        return tuple(i for i in self._read.products(conn) if about is None or i.id in about)

    def _prices(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        about = _about(task)
        return tuple(
            i
            for i in self._read.prices(conn)
            if about is None or json.loads(i.content)["product_id"] in about
        )

    def _claims(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        """Claims of the product under discussion come first, so they are the last to go."""
        ours = prospect.product_id
        about = _about(task)
        found = [
            i
            for i in self._read.claims(conn)
            if about is None or json.loads(i.content)["product_id"] in about
        ]
        wanted = json.loads(task.input_json or "{}")
        if task.kind == "compose" and not wanted.get("questions"):
            # A proposal may only use the claims of its solution, and a pilot offer states terms.
            if wanted.get("purpose") == "pilot":
                return ()
            if wanted.get("purpose") == "propose":
                chosen = json.loads(prospect.solution_json or "{}").get("claim_ids", [])
                found = [i for i in found if i.id in chosen]
        return tuple(
            sorted(
                found,
                key=lambda i: (json.loads(i.content)["product_id"] != ours, i.id),
            )
        )

    def _request(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        if task.input_json is None:
            raise ContextError("the request was erased")
        return _one(self._from_task(task, prospect, "request", task.input_json))

    def _help(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        return tuple(
            self._from_task(task, prospect, f"help/{n}", canonical_json(answer))
            for n, answer in enumerate(json.loads(task.help_json))
        )

    @staticmethod
    def _from_task(task: Task, prospect: Prospect, part: str, content: str) -> ContextItem:
        # It can quote the prospect or another agent, so it is not trusted.
        return ContextItem(
            part,
            Scope.CONTACT,
            f"task:{task.task_id}/{part}",
            task.updated_at,
            content,
            False,
            contact_id=prospect.contact_id,
        )

    def _save(
        self,
        conn: sqlite3.Connection,
        task: Task,
        assembled: Assembled,
        budgets: dict[str, int],
    ) -> None:
        manifest = canonical_json(
            {
                "agent": task.agent,
                "kind": task.kind,
                "items": [i.manifest() for i in assembled.items],
                "dropped": [i.manifest() for i in assembled.dropped],
                "budgets": budgets,
            }
        )
        workflow.insert_context(
            conn,
            ContextRecord(
                assembled.context_id,
                task.task_id,
                task.prospect_id,
                task.attempts,
                task.help_rounds,
                manifest,
                sha256_text(manifest),
                iso(self._clock.now()),
            ),
        )


def fit(
    items: list[SuppliedItem], budgets: dict[str, int]
) -> tuple[list[SuppliedItem], list[SuppliedItem]]:
    """Apply each section's own budget. Same input, same result; nothing is borrowed.

    Order of dropping: the oldest messages (never the newest one), then the last of the other
    droppable items. Everything else is required.
    """
    kept, dropped = list(items), []
    for section in Section:
        while (size := sum(len(i.content) for i in kept if i.section is section)) > budgets[
            section
        ]:
            victim = _next_to_drop([i for i in kept if i.section is section])
            if victim is None:
                raise ContextError(
                    f"required {section} context does not fit: {size} of {budgets[section]}"
                )
            kept.remove(victim)
            dropped.append(victim)
    return kept, dropped


def _next_to_drop(section: list[SuppliedItem]) -> SuppliedItem | None:
    messages = [i for i in section if i.recipe == "conversation"]
    if messages:
        return next((i for i in messages[:-1] if not i.needed), None)
    others = [i for i in section if i.recipe in DROPPABLE]
    return others[-1] if others else None


def _leaves_next(items: tuple[SuppliedItem, ...]) -> SuppliedItem | None:
    for recipe in LEAVES_FIRST:
        group = [i for i in items if i.recipe == recipe]
        if recipe == "conversation":
            group = [i for i in group[:-1] if not i.needed][:1]
        if group:
            return group[-1]
    return None


def _check_isolation(items: list[SuppliedItem], prospect: Prospect) -> None:
    """A second look, independent of the queries: every personal item names its person."""
    for supplied in items:
        item = supplied.item
        personal = item.scope in (Scope.CONTACT, Scope.HISTORY)
        if personal and item.contact_id != prospect.contact_id:
            raise ContextError(f"isolation: {supplied.recipe} belongs to someone else")
        if item.trusted and item.origin not in MAY_BE_TRUSTED:
            raise ContextError(f"trust: {supplied.recipe} was written by {item.origin}")


def _about(task: Task) -> frozenset[str] | None:
    """Which products a reply is about. None means all of them.

    Only writing a reply is narrowed. Choosing a product, and judging a question about one, need
    the whole range. Whatever is shown is shown whole, with its limits and approval status.
    """
    if task.kind != "compose":
        return None
    wanted = json.loads(task.input_json or "{}")
    questions, product_id = wanted.get("questions", []), wanted.get("product_id")
    if any(q["kind"] == "comparison" for q in questions):
        return None
    if questions or wanted.get("purpose") in _OFFERS:
        return frozenset({product_id}) if product_id else None
    return frozenset()  # it asks, reminds or says goodbye: nothing about a product


def _one(item: ContextItem | None) -> tuple[ContextItem, ...]:
    return (item,) if item else ()


def verify_record(record: ContextRecord) -> bool:
    """Is this stored record still what was written? An erased record is not."""
    return record.manifest_sha256 == sha256_text(record.manifest_json)
