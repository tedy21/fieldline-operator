"""Typed rows returned by the repositories."""

import sqlite3
from dataclasses import dataclass, fields
from typing import Any, Self

from fieldline_operator.common import sha256_json


@dataclass(frozen=True)
class Record:
    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Self:
        values: dict[str, Any] = {f.name: row[f.name] for f in fields(cls)}
        return cls(**values)


@dataclass(frozen=True)
class SystemState(Record):
    stopped: int
    changed_at: str | None
    changed_by: str | None
    reason: str | None
    reply_review: str


@dataclass(frozen=True)
class Contact(Record):
    contact_id: str
    address: str
    address_hash: str
    name: str | None


@dataclass(frozen=True)
class ContactHold(Record):
    hold_id: int
    address_hash: str
    contact_id: str
    session_id: str
    source_event_id: str | None
    reason: str


@dataclass(frozen=True)
class AddressBlock(Record):
    address_hash: str
    ref: str
    reason: str
    created_at: str


@dataclass(frozen=True)
class ContactMessage(Record):
    seq: int
    address_hash: str
    session_id: str
    event_id: str
    sha256: str
    received_at: str


@dataclass(frozen=True)
class SendPause(Record):
    ref: str
    session_id: str
    event_id: str
    reason: str
    created_at: str
    lifted_by: str | None
    lifted_at: str | None

    def code(self) -> str:
        """Shown with the message. The owner's answer has to repeat it."""
        return sha256_json([self.ref, self.reason, self.created_at])[:12]


@dataclass(frozen=True)
class OddEvent(Record):
    ref: str
    session_id: str
    why: str
    type: str
    payload_text: str | None
    sha256: str
    contact_id: str | None
    received_at: str


@dataclass(frozen=True)
class InboxEvent(Record):
    session_id: str
    event_id: str
    type: str
    payload_json: str | None
    payload_sha256: str
    status: str
    attempts: int
    trace_id: str
    contact_id: str | None
    last_error: str | None
    occurred_at: str | None
    received_at: str


@dataclass(frozen=True)
class RegistryEntry(Record):
    kind: str
    entry_id: str
    version: int
    content_json: str
    sha256: str


@dataclass(frozen=True)
class RegistryChange(Record):
    change_id: str
    kind: str
    entry_id: str
    base_version: int
    content_json: str
    sha256: str
    state: str


@dataclass(frozen=True)
class Approval(Record):
    approval_id: str
    subject_kind: str
    subject_id: str
    rule_id: str
    policy_version: str
    requested_by: str
    reason: str
    content_sha256: str
    state: str
    trace_id: str
    session_id: str
    decided_by: str | None
    decided_policy_version: str | None = None
    through_seq: int = 0


@dataclass(frozen=True)
class OutboxItem(Record):
    seq: int
    outbox_id: str
    idem_key: str
    session_id: str
    kind: str
    contact_id: str
    recipient_hash: str
    request_json: str
    content_sha256: str
    requires_approval: int
    state: str
    attempts: int
    external_ref: str | None
    last_reason: str | None
    trace_id: str
    event_id: str | None


@dataclass(frozen=True)
class MemoryRow(Record):
    entry_id: str
    scope: str
    subject_id: str
    source_kind: str
    source_ref: str
    trusted: int
    content: str | None
    created_at: str
    expires_at: str | None
    said_at: str | None = None
    said_in: str | None = None


@dataclass(frozen=True)
class TraceRow(Record):
    seq: int
    trace_id: str
    event_id: str | None
    session_id: str
    at: str
    component: str
    action: str
    result: str
    reason: str
    rule_id: str | None
    details_json: str
