"""The only code that reads facts for an agent, kept apart by scope.

Everything about a person is read by that person's own ids. Every item says where it came
from, when, which version it is, and whether it may be trusted.
"""

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from fieldline_operator.common import Clock, canonical_json, iso, new_id
from fieldline_operator.context import compaction
from fieldline_operator.context.tokens import TokenCounter
from fieldline_operator.memory import worklog
from fieldline_operator.memory.service import Memory, Scope
from fieldline_operator.messaging.handlers import message_text
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.records import Contact, MemoryRow
from fieldline_operator.persistence.workflow import Prospect
from fieldline_operator.registry.catalog import Entry
from fieldline_operator.registry.service import RegistryService

RECENT_FOR_REPLY = 3  # messages that the writer of a reply gets as they were written
_PRODUCT_FIELDS = (
    "id",
    "name",
    "description",
    "intended_customer",
    "deliverables",
    "capabilities",
    "limitations",
)


class Origin(StrEnum):
    """Who wrote it. Only the first two can ever be trusted."""

    OWNER = "owner_configuration"
    APPLICATION = "application"
    CALLER = "caller"
    CUSTOMER = "customer"
    MODEL = "model"
    UNKNOWN = "unknown"


# The start of a `source` -> who wrote it. Instructions come from the owner's registry too.
_ORIGINS = {
    "registry": Origin.OWNER,
    "owner": Origin.OWNER,
    "system": Origin.APPLICATION,
    "outbox": Origin.APPLICATION,
    "schedule": Origin.APPLICATION,
    "approval": Origin.OWNER,
    "summary": Origin.CUSTOMER,  # it holds nothing but their sentences
    "session_brief": Origin.CALLER,
    "event": Origin.CUSTOMER,
    "prospect": Origin.CUSTOMER,
    "task": Origin.MODEL,
    "model": Origin.MODEL,
}
MAY_BE_TRUSTED = frozenset((Origin.OWNER, Origin.APPLICATION))


@dataclass(frozen=True)
class ContextItem:
    id: str
    scope: Scope
    source: str
    at: str | None
    content: str
    trusted: bool
    expires_at: str | None = None
    version: int | None = None
    # The owner's decision on a registry entry. None where approval does not apply.
    approval: str | None = None
    # Set on everything about a person, so that isolation can be checked again at the end.
    contact_id: str | None = None
    # The session in which a person said this. Times of two sessions cannot be compared.
    said_in: str | None = None

    @property
    def origin(self) -> Origin:
        return _ORIGINS.get(self.source.partition(":")[0], Origin.UNKNOWN)


@dataclass(frozen=True)
class ContextBundle:
    session: tuple[ContextItem, ...]
    contact: tuple[ContextItem, ...]
    product: tuple[ContextItem, ...]
    claims: tuple[ContextItem, ...]
    history: tuple[ContextItem, ...]


class ContextRetriever:
    def __init__(self, registry: RegistryService, memory: Memory, clock: Clock) -> None:
        self._registry = registry
        self._memory = memory
        self._clock = clock

    def retrieve(
        self, conn: sqlite3.Connection, *, session_id: str, contact_id: str, product_id: str
    ) -> ContextBundle:
        """Only this session, this contact and this product. Claims are included only when
        they may be used; the rest are left out, not marked."""
        product = self._registry.catalog(conn).get("product", product_id)
        return ContextBundle(
            session=self._memories(conn, Scope.SESSION, session_id),
            contact=self._memories(conn, Scope.CONTACT, contact_id),
            product=(self._entry(conn, "product", product, product),) if product else (),
            claims=tuple(
                item
                for claim, item in self._usable_claims(conn)
                if claim["product_id"] == product_id
            ),
            history=tuple(
                ContextItem(
                    item.outbox_id,
                    Scope.HISTORY,
                    f"outbox:{item.outbox_id}",
                    None,
                    canonical_json({"kind": item.kind, "state": item.state}),
                    True,
                    contact_id=contact_id,
                )
                for item in repo.contact_history(conn, session_id, contact_id)
            ),
        )

    # ------------------------------------------------------------ about this run and our own work

    def brief(self, conn: sqlite3.Connection, session_id: str) -> tuple[ContextItem, ...]:
        """What the caller said this run is for. Not trusted: it cannot approve anything."""
        return self._memories(conn, Scope.SESSION, session_id)

    def work_notes(self, conn: sqlite3.Connection, kind: str) -> tuple[ContextItem, ...]:
        """How this kind of task failed before."""
        return self._memories(conn, Scope.WORK, worklog.subject(kind))

    # ------------------------------------------------------------ about one person

    def contact(self, conn: sqlite3.Connection, contact_id: str) -> Contact | None:
        return repo.get_contact(conn, contact_id)

    def conversation(self, conn: sqlite3.Connection, contact_id: str) -> tuple[ContextItem, ...]:
        """What this person said, oldest first, in this and in earlier sessions."""
        return tuple(_item(row, contact_id) for row in self._memory.conversation(conn, contact_id))

    def shortened(
        self,
        conn: sqlite3.Connection,
        contact_id: str,
        counter: TokenCounter,
        limit: int,
        labels: int,
    ) -> tuple[tuple[ContextItem, ...], tuple[ContextItem, ...], compaction.Shortened]:
        """(given, left out, how) of a conversation that has to fit into `limit` tokens."""
        rows = self._memory.conversation(conn, contact_id)
        short = compaction.shorten(rows, counter, limit, labels)
        gone = set(short.left_out)
        return (
            tuple(_item(row, contact_id) for row in short.rows),
            tuple(_item(row, contact_id) for row in rows if row.entry_id in gone),
            short,
        )

    def original(
        self, conn: sqlite3.Connection, contact_id: str, entry_id: str
    ) -> ContextItem | None:
        """One message as it was written, for a source that a summary or an excerpt names."""
        rows = self._memory.conversation(conn, contact_id)
        return next((_item(r, contact_id) for r in rows if r.entry_id == entry_id), None)

    def recent(self, conn: sqlite3.Connection, contact_id: str) -> tuple[ContextItem, ...]:
        """The last messages, newest first, so that the oldest one is the first to be left out."""
        rows = self._memory.conversation(conn, contact_id)[-RECENT_FOR_REPLY:]
        return tuple(_item(row, contact_id) for row in reversed(rows))

    def summary(
        self, conn: sqlite3.Connection, prospect: Prospect, questions: list[str]
    ) -> ContextItem | None:
        """What was said before the recent messages. Stored once per set of messages; what the
        owner decided and what an agent assumed is read fresh each time, so it cannot be old."""
        contact_id = prospect.contact_id
        rows = self._memory.conversation(conn, contact_id)[:-RECENT_FOR_REPLY]
        if not rows:
            return None
        wanted = compaction.sources_hash(rows)
        stored = workflow.find_summary(conn, contact_id, wanted)
        if stored is None:
            made = compaction.summary(rows)
            stored = (new_id("sum"), canonical_json(made))
            workflow.insert_summary(
                conn,
                summary_id=stored[0],
                contact_id=contact_id,
                version=made["version"],
                first_entry=made["from"],
                last_entry=made["to"],
                messages=made["messages"],
                sources_sha256=wanted,
                content=stored[1],
                at=iso(self._clock.now()),
            )
        content = compaction.shown(json.loads(stored[1]))
        claimed = [f["id"] for f in content["facts"] if f["topic"] == "our_terms"]
        if claimed:  # their word against ours: both are shown, and ours decides
            content["conflicts"] = {"facts": claimed, "decided_by": self._deciding(conn, prospect)}
        record = json.loads(prospect.qualification_json or "{}")
        content["assumed"] = [
            {"topic": k, "value": v["value"], "authority": compaction.Authority.MODEL}
            for k, v in sorted(record.items())
            if isinstance(v, dict) and v.get("status") == "assumption"
        ]
        content["recalled"] = [
            {"said": sentence, "message": row.source_ref, "at": row.said_at or row.created_at}
            for sentence, row in compaction.recall(rows, questions)
        ]
        return ContextItem(
            stored[0], Scope.CONTACT, f"summary:{stored[0]}", None, canonical_json(content), False,
            contact_id=contact_id,
        )  # fmt: skip

    def _deciding(self, conn: sqlite3.Connection, prospect: Prospect) -> list[str]:
        catalog, today = self._registry.catalog(conn), iso(self._clock.now())[:10]
        prices = [p["id"] for p in catalog.all("price") if catalog.approved_price(p["id"], today)]
        return [f"registry:price:{p}" for p in prices] + [
            d.source for d in self.decisions(conn, prospect)
        ]

    def decisions(self, conn: sqlite3.Connection, prospect: Prospect) -> tuple[ContextItem, ...]:
        """What the owner decided about this person, however long ago, from the approvals. The
        newest of each kind is shown and the ones like it are counted, so that a long sale with
        many approved replies still fits."""
        latest: dict[tuple[str, str], dict[str, str]] = {}
        alike: Counter[tuple[str, str]] = Counter()
        for decided in workflow.owner_decisions(conn, prospect.prospect_id):
            kind = (decided["purpose"], decided["state"])
            latest.setdefault(kind, decided)
            alike[kind] += 1
        return tuple(
            ContextItem(
                d["approval_id"],
                Scope.HISTORY,
                f"approval:{d['approval_id']}",
                d["decided_at"],
                canonical_json(
                    {
                        "decision": d["state"],
                        "by": d["decided_by"],
                        "about": d["purpose"],
                        "action": d["outbox_id"],
                        "action_state": d["action_state"],
                        "parts": [
                            f"{p['type']}:{p['ref']}"
                            for p in json.loads(d["request_json"])["parts"]
                            if p["type"] != "text"
                        ],
                        "authority": compaction.Authority.OWNER,
                        "earlier_alike": alike[kind] - 1,
                    }
                ),
                True,
                contact_id=prospect.contact_id,
            )
            for kind, d in latest.items()
        )

    def message(
        self, conn: sqlite3.Connection, session_id: str, event_id: str
    ) -> ContextItem | None:
        """One message by its session and id: another session may have used the same id."""
        event = repo.get_event(conn, session_id, event_id)
        if event is None or event.payload_json is None:
            return None
        text = message_text(json.loads(event.payload_json))
        if text is None:
            return None
        return ContextItem(
            event_id,
            Scope.CONTACT,
            f"event:{session_id}/{event_id}",
            event.received_at,
            text,
            False,
            contact_id=event.contact_id,
        )

    def profile(self, prospect: Prospect) -> tuple[ContextItem, ...]:
        profile: dict[str, str] = json.loads(prospect.profile_json or "{}")
        return tuple(
            ContextItem(
                f"profile.{key}",
                Scope.CONTACT,
                f"event:{prospect.session_id}/{prospect.profile_event_id}#{key}",
                prospect.profile_at,
                value,
                False,
                contact_id=prospect.contact_id,
            )
            for key, value in sorted(profile.items())
        )

    def commitments(self, conn: sqlite3.Connection, prospect: Prospect) -> tuple[ContextItem, ...]:
        """What we said to this person in this run, and the days that are still open. Ids say
        which registered part was used; only free text is given in full. Open days come first,
        then the newest message, so that the oldest one is the first to be left out."""
        open_days = [
            (
                s.schedule_id,
                f"schedule:{s.schedule_id}",
                None,
                {"promised": s.kind, "due": s.due_at},
            )
            for s in workflow.list_schedule(conn, prospect.prospect_id)
            if s.state == "scheduled" and s.kind in ("call", "requested")
        ]
        said = []
        for outbox_id, purpose, state, request, at in workflow.commitments_of(
            conn, prospect.prospect_id
        ):
            parts = json.loads(request)["parts"]
            shown: dict[str, Any] = {
                "purpose": purpose,
                "state": state,
                "parts": [f"{p['type']}:{p['ref']}" for p in parts if p["type"] != "text"],
            }
            if free := [p["text"] for p in parts if p["type"] == "text"]:
                shown["free_text"] = free
            said.append((outbox_id, f"outbox:{outbox_id}", at, shown))
        return tuple(
            ContextItem(
                item_id, Scope.HISTORY, source, at, canonical_json(content), False,
                contact_id=prospect.contact_id,
            )
            for item_id, source, at, content in (*open_days, *said)
        )  # fmt: skip

    def agent_record(
        self, conn: sqlite3.Connection, prospect: Prospect, kind: str, value: str | None
    ) -> ContextItem | None:
        """What an agent concluded earlier. It rests on the prospect's words, so it is no more
        trusted than they are."""
        made_by = workflow.latest_answer(conn, prospect.prospect_id, kind)
        if value is None or made_by is None:
            return None
        task_id, at = made_by
        return ContextItem(
            task_id,
            Scope.CONTACT,
            f"task:{task_id}",
            at,
            value,
            False,
            contact_id=prospect.contact_id,
        )

    # ------------------------------------------------------------ from the registry

    def products(self, conn: sqlite3.Connection) -> tuple[ContextItem, ...]:
        """Every product with its approval status and limitations, and the claims that exist
        but may not be used yet, by id only."""
        catalog = self._registry.catalog(conn)
        claims = catalog.all("claim")
        return tuple(
            self._entry(
                conn,
                "product",
                product,
                {
                    **{name: product[name] for name in _PRODUCT_FIELDS},
                    "approval_status": product["approval_status"],
                    "claims_waiting_for_approval": [
                        c["id"]
                        for c in claims
                        if c["product_id"] == product["id"]
                        and c["evidence_status"] == "verified"
                        and c["approval_status"] == "pending"
                    ],
                },
            )
            for product in catalog.all("product")
        )

    def claims(self, conn: sqlite3.Connection) -> tuple[ContextItem, ...]:
        """Only claims that may be used. The rest are left out, not marked."""
        return tuple(item for _, item in self._usable_claims(conn))

    def templates(self, conn: sqlite3.Connection) -> tuple[ContextItem, ...]:
        return tuple(
            self._entry(
                conn,
                "template",
                t,
                {k: t[k] for k in ("id", "purpose", "approval_status")},
            )
            for t in self._registry.catalog(conn).all("template")
        )

    def prices(self, conn: sqlite3.Connection) -> tuple[ContextItem, ...]:
        """Whether a price may be quoted, never the amount: a price is cited by id."""
        catalog, today = self._registry.catalog(conn), iso(self._clock.now())[:10]
        return tuple(
            self._entry(
                conn,
                "price",
                p,
                {
                    "id": p["id"],
                    "product_id": p["product_id"],
                    "unit": p["unit"],
                    "approval_status": p["approval_status"],
                    "may_be_quoted": catalog.approved_price(p["id"], today) is not None,
                },
            )
            for p in catalog.all("price")
        )

    def agent(self, conn: sqlite3.Connection, agent_id: str) -> tuple[Entry, ContextItem] | None:
        """An agent's own record, and its instructions as an item."""
        record = self._registry.catalog(conn).get("agent", agent_id)
        if record is None:
            return None
        item = self._entry(conn, "agent", record, {})
        return record, ContextItem(
            item.id, item.scope, item.source, item.at, record["instructions"], True,
            version=item.version,
        )  # fmt: skip

    # ------------------------------------------------------------ helpers

    def _usable_claims(self, conn: sqlite3.Connection) -> list[tuple[Entry, ContextItem]]:
        catalog = self._registry.catalog(conn)
        return [
            (
                claim,
                self._entry(
                    conn,
                    "claim",
                    claim,
                    {
                        "id": claim["id"],
                        "product_id": claim["product_id"],
                        "wording": claim["wording"],
                        "limitations": claim["limitations"],
                        "evidence": [f"{e['source']}/{e['path']}" for e in claim["evidence"]],
                    },
                ),
            )
            for claim in catalog.all("claim")
            if catalog.usable_claim(claim["id"])
        ]

    @staticmethod
    def _entry(
        conn: sqlite3.Connection, kind: str, entry: Entry, shown: dict[str, Any]
    ) -> ContextItem:
        version, at = repo.entry_times(conn)[kind, entry["id"]]
        scope = Scope.CLAIM if kind == "claim" else Scope.PRODUCT
        return ContextItem(
            entry["id"],
            scope,
            f"registry:{kind}:{entry['id']}@{version}",
            at,
            canonical_json(shown),
            True,
            version=version,
            approval=entry.get("approval_status"),
        )

    def _memories(
        self, conn: sqlite3.Connection, scope: Scope, subject_id: str
    ) -> tuple[ContextItem, ...]:
        contact_id = subject_id if scope is Scope.CONTACT else None
        return tuple(
            _item(row, contact_id) for row in self._memory.current(conn, scope, subject_id)
        )


def _item(row: MemoryRow, contact_id: str | None) -> ContextItem:
    return ContextItem(
        id=row.entry_id,
        scope=Scope(row.scope),
        source=f"{row.source_kind}:{row.source_ref}",
        at=row.said_at or row.created_at,
        content=row.content or "",
        trusted=bool(row.trusted),
        expires_at=row.expires_at,
        contact_id=contact_id,
        said_in=row.said_in,
    )
