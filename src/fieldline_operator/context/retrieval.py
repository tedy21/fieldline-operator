"""Reads the facts an agent step may see, kept apart by scope. P2 builds prompts from this."""

import sqlite3
from dataclasses import dataclass

from fieldline_operator.common import canonical_json
from fieldline_operator.memory.service import Memory, Scope
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.registry.service import RegistryService


@dataclass(frozen=True)
class ContextItem:
    id: str
    scope: Scope
    source: str
    at: str | None
    content: str
    trusted: bool
    expires_at: str | None = None


@dataclass(frozen=True)
class ContextBundle:
    session: tuple[ContextItem, ...]
    contact: tuple[ContextItem, ...]
    product: tuple[ContextItem, ...]
    claims: tuple[ContextItem, ...]
    history: tuple[ContextItem, ...]


class ContextRetriever:
    def __init__(self, registry: RegistryService, memory: Memory) -> None:
        self._registry = registry
        self._memory = memory

    def retrieve(
        self, conn: sqlite3.Connection, *, session_id: str, contact_id: str, product_id: str
    ) -> ContextBundle:
        """Only this session, this contact and this product. Claims are included only when
        they may be used; the rest are left out, not marked."""
        catalog = self._registry.catalog(conn)
        versions = {(r.kind, r.entry_id): r.version for r in repo.current_entries(conn)}
        product = catalog.get("product", product_id)
        claims = [
            ContextItem(
                claim["id"],
                Scope.CLAIM,
                f"registry:claim:{claim['id']}@{versions['claim', claim['id']]}",
                None,
                canonical_json({"wording": claim["wording"], "limitations": claim["limitations"]}),
                True,
            )
            for claim in catalog.all("claim")
            if claim["product_id"] == product_id and catalog.usable_claim(claim["id"])
        ]
        return ContextBundle(
            session=self._memories(conn, Scope.SESSION, session_id),
            contact=self._memories(conn, Scope.CONTACT, contact_id),
            product=(
                ContextItem(
                    product_id,
                    Scope.PRODUCT,
                    f"registry:product:{product_id}@{versions['product', product_id]}",
                    None,
                    canonical_json(product),
                    True,
                ),
            )
            if product
            else (),
            claims=tuple(claims),
            history=tuple(
                ContextItem(
                    item.outbox_id,
                    Scope.HISTORY,
                    f"outbox:{item.outbox_id}",
                    None,
                    canonical_json({"kind": item.kind, "state": item.state}),
                    True,
                )
                for item in repo.contact_history(conn, session_id, contact_id)
            ),
        )

    def _memories(
        self, conn: sqlite3.Connection, scope: Scope, subject_id: str
    ) -> tuple[ContextItem, ...]:
        return tuple(
            ContextItem(
                id=row.entry_id,
                scope=scope,
                source=f"{row.source_kind}:{row.source_ref}",
                at=row.created_at,
                content=row.content or "",
                trusted=bool(row.trusted),
                expires_at=row.expires_at,
            )
            for row in self._memory.current(conn, scope, subject_id)
        )
