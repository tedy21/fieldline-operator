"""The Context Assembler: the one place where an agent's context is put together.

    task + agent record -> recipe -> read (retrieval) -> isolation check -> section budgets
                        -> assembled context + a record of what was supplied

A recipe lists what a task may see; it lives in the agent's registry record. Each section has
its own budget, so a long conversation can never push out product limits or approval status.
Whole items are dropped, never cut: half an entry could hide a limitation. Whatever is dropped
is recorded, and the agent is told. If something required does not fit, nothing is assembled.
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from fieldline_operator.common import Clock, canonical_json, iso, new_id, sha256_text
from fieldline_operator.context.retrieval import ContextItem, ContextRetriever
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
    "products": Section.PRODUCT,
    "prices": Section.PRODUCT,
    "claims": Section.CLAIMS,
    "message": Section.CONVERSATION,
    "conversation": Section.CONVERSATION,
    "qualification": Section.PROSPECT,
    "solution": Section.PROSPECT,
    "profile": Section.PROSPECT,
}
ALWAYS = ("instructions", "request", "help")
# Only these may be shortened, by leaving out whole items. All else must fit, or it fails.
DROPPABLE = frozenset({"conversation", "claims", "profile", "brief", "work"})
# What a person wrote themselves. A helper gets the question it was asked, not the
# conversation behind it.
HIDDEN_FROM_HELPERS = frozenset({"message", "conversation", "profile"})
# (task kind, recipe) that makes no sense without content.
MUST_EXIST = frozenset(
    {("read", "message"), ("solve", "qualification"), ("solve", "products"), ("assess", "products")}
)


@dataclass(frozen=True)
class SuppliedItem:
    recipe: str
    item: ContextItem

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
            "trusted": self.item.trusted,
            "approval": self.item.approval,
            "chars": len(self.item.content),
            "sha256": sha256_text(self.item.content),
        }


@dataclass(frozen=True)
class Assembled:
    context_id: str
    items: tuple[SuppliedItem, ...]
    dropped: tuple[SuppliedItem, ...]
    max_output_tokens: int

    def of(self, recipe: str) -> tuple[SuppliedItem, ...]:
        return tuple(i for i in self.items if i.recipe == recipe)


Reader = Callable[[sqlite3.Connection, Prospect, Task], tuple[ContextItem, ...]]


class ContextAssembler:
    def __init__(self, retriever: ContextRetriever, clock: Clock) -> None:
        self._read = retriever
        self._clock = clock
        self._readers: dict[str, Reader] = {
            "request": self._request,
            "help": self._help,
            "templates": lambda conn, prospect, task: self._read.templates(conn),
            "products": lambda conn, prospect, task: self._read.products(conn),
            "prices": lambda conn, prospect, task: self._read.prices(conn),
            "claims": self._claims,
            "brief": lambda conn, prospect, task: self._read.brief(conn, task.session_id),
            "work": lambda conn, prospect, task: self._read.work_notes(conn, task.kind),
            "message": self._message,
            "conversation": lambda conn, prospect, task: self._read.conversation(
                conn, prospect.contact_id
            ),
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

        items = [SuppliedItem("instructions", instructions)]
        for name in dict.fromkeys((*ALWAYS[1:], *recipe["context"])):
            if task.parent_task_id and name in HIDDEN_FROM_HELPERS:
                continue
            read = self._readers[name](conn, prospect, task)
            if not read and (task.kind, name) in MUST_EXIST:
                raise ContextError(f"required context is missing: {name}")
            items += [SuppliedItem(name, item) for item in read]
        _check_isolation(items, prospect)

        kept, dropped = fit(items, record["section_budgets"])
        assembled = Assembled(
            new_id("ctx"), tuple(kept), tuple(dropped), recipe["max_output_tokens"]
        )
        self._save(conn, task, assembled, record["section_budgets"])
        return assembled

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

    def _claims(
        self, conn: sqlite3.Connection, prospect: Prospect, task: Task
    ) -> tuple[ContextItem, ...]:
        """Claims of the product under discussion come first, so they are the last to go."""
        ours = prospect.product_id
        return tuple(
            sorted(
                self._read.claims(conn),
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
        return messages[0] if len(messages) > 1 else None
    others = [i for i in section if i.recipe in DROPPABLE]
    return others[-1] if others else None


def _check_isolation(items: list[SuppliedItem], prospect: Prospect) -> None:
    """A second look, independent of the queries: every personal item names its person."""
    for supplied in items:
        item = supplied.item
        personal = item.scope in (Scope.CONTACT, Scope.HISTORY)
        if personal and item.contact_id != prospect.contact_id:
            raise ContextError(f"isolation: {supplied.recipe} belongs to someone else")


def _one(item: ContextItem | None) -> tuple[ContextItem, ...]:
    return (item,) if item else ()


def verify_record(record: ContextRecord) -> bool:
    """Is this stored record still what was written? An erased record is not."""
    return record.manifest_sha256 == sha256_text(record.manifest_json)
