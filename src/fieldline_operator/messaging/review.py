"""What the owner sees before saying yes. Every line comes from our own records.

The action, its recipient, product and price are read from the stored action and the registry, the
same way the outbox reads them when it sends. Nothing here is taken from what a model or a person
says about the action. Their words are shown too, always marked with a bar.
"""

import json
import sqlite3
import textwrap
from typing import Any

from fieldline_operator.messaging import attribution
from fieldline_operator.messaging.contacts import messages_code
from fieldline_operator.messaging.outbox import Outbox
from fieldline_operator.persistence import operations, workflow
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Approval, Contact, OutboxItem, SendPause
from fieldline_operator.policy.display import quoted, visible
from fieldline_operator.registry.catalog import Catalog

ACTIONS = {"message.send": "send one mail", "pilot.order": "PLACE A PILOT ORDER"}
_READ = ("subject", "text")
_GONE = "(the text is not stored here any more: look in your mailbox)"
FACTS = ("main_problem", "budget", "authority", "buying_intent")


def summary(
    conn: sqlite3.Connection, catalog: Catalog, outbox: Outbox, approval: Approval
) -> list[tuple[str, str]]:
    """(label, value), in a fixed order."""
    item = repo.get_outbox(conn, approval.subject_id)
    contact = repo.get_contact(conn, item.contact_id) if item else None
    if item is None or contact is None:
        return [("Approval", approval.approval_id), ("Action", "UNKNOWN: do not approve")]
    request = json.loads(item.request_json)
    parts = request["parts"]
    written = any(p["type"] == "text" for p in parts)
    lines = [
        ("Approval", approval.approval_id),
        ("Action", ACTIONS.get(item.kind, f"{item.kind} (unknown: do not approve)")),
        ("Recipient", contact.address),
        ("Customer", _customer(conn, item, contact)),
        ("Product", _products(catalog, request) or "none"),
        ("Price", _prices(catalog, parts) or "no price in this action"),
        ("Claims", ", ".join(p["ref"] for p in parts if p["type"] == "claim") or "none"),
        ("Free text", "YES, written by an agent, not approved wording" if written else "none"),
        ("Rule", f"{approval.rule_id}: {approval.reason}"),
        ("They said", _basis(conn, item)),
        ("Warnings", _warnings(conn, item)),
    ]
    if not outbox.is_unchanged(conn, item):
        lines.append(("CHANGED", "not what was asked for any more: it will not be sent"))
    return [(label, visible(value)) for label, value in lines]


def card(
    conn: sqlite3.Connection, catalog: Catalog, outbox: Outbox, approval: Approval
) -> list[str]:
    """The summary, the exact text that would leave, and the last words of the person."""
    lines = [
        f"{label + ':':<11} {value}" for label, value in summary(conn, catalog, outbox, approval)
    ]
    text = outbox.preview(conn, approval.subject_id)
    item = repo.get_outbox(conn, approval.subject_id)
    return [*lines, "Exact text:", *quoted(text), *(_unread(conn, item, approval) if item else [])]


def _unread(conn: sqlite3.Connection, item: OutboxItem, approval: Approval) -> list[str]:
    """In full: a yes to this mail is also a yes to going on after these words."""
    newest = repo.last_message_seq(conn, item.recipient_hash)
    covered = repo.last_covered_seq(conn, item.recipient_hash)
    lines = messages(conn, item.recipient_hash, after=covered)
    head = ["What they wrote since your last approval, in full:"]
    if newest > approval.through_seq:
        head.append("OVERTAKEN: they wrote again after this was asked. It cannot be approved.")
    return [*head, *lines] if lines else []


def messages(conn: sqlite3.Connection, digest: str, *, after: int = 0) -> list[str]:
    """The original words of each message, in the order they came, whatever was made of them."""
    lines = []
    for message in repo.contact_messages(conn, digest, after):
        when = message.received_at[:16]
        lines.append(f"[{when}] message {visible(message.event_id)}")
        lines += quoted(_original(conn, message.session_id, message.event_id))
    return lines


def _original(conn: sqlite3.Connection, session_id: str, name: str) -> str:
    """What came under this name. `+` marks a second address or the owner's own finding."""
    name = name.removesuffix("+owner").rstrip("+")
    if odd := repo.get_odd_event(conn, name):
        why = "OTHER CONTENT under a used id" if odd.why == "conflict" else odd.why
        return f"({why})\n{odd.payload_text or _GONE}"
    event = repo.get_event(conn, session_id, name)
    return _words(event.payload_json if event else None)


def pause_card(conn: sqlite3.Connection, pause: SendPause) -> list[str]:
    """What the owner needs to say that mail may go on."""
    answer = f"fieldline resume-sending {pause.ref} --seen {pause.code()}"
    return [
        f"{visible(pause.ref)}  since {pause.created_at[:16]}",
        f"    Why:     {visible(pause.reason)}. ALL automated mail and orders wait.",
        "    Message:",
        *(f"        {t}" for t in quoted(_original(conn, pause.session_id, pause.event_id))),
        "    Next:    If you know who it was, say so. They are then on hold until you answer.",
        f"    Answer:  {answer} --from <address>",
        f"             {answer} --nobody-we-write-to",
    ]


def _words(payload_json: str | None) -> str:
    if payload_json is None:
        return _GONE
    payload = json.loads(payload_json)
    texts = [payload.get("subject"), payload.get("text")]
    shown = "\n\n".join(t for t in texts if isinstance(t, str))
    # A message in an unknown form is shown as it came, and so is one with more words elsewhere.
    more = attribution.has_text_field({k: v for k, v in payload.items() if k not in _READ})
    return shown if shown and not more else f"{shown}\n\nAs it came: {payload_json}".strip()


def hold_card(
    conn: sqlite3.Connection, outbox: Outbox, *, who: str, digest: str, reasons: list[str]
) -> list[str]:
    """Everything the owner needs to answer a hold, and the code that names what they saw."""
    lines = [f"{who}"]
    lines += [f"    Why:     {visible(reason)}" for reason in reasons]
    lines.append("    Messages:")
    lines += [f"        {line}" for line in messages(conn, digest) or ["(none here)"]]
    if stopped := outbox.last_held_back(conn, digest):
        lines += ["    Mail that the hold took back:", *(f"        {t}" for t in quoted(stopped))]
    code = messages_code(conn, digest)
    lines += [
        "    Next:    `contact-ok` sends nothing. The messages are read, an answer is written, and",
        "             it waits for you with its exact text. `opt-out` ends the contact for good.",
        f"    Answer:  fieldline review {who} contact-ok --seen {code}",
        f"             fieldline review {who} opt-out",
    ]
    return lines


def last_words(rows: list[Any]) -> list[str]:
    """A withdrawal in words that no pattern knows can still be seen here."""
    return [visible(textwrap.shorten(r.content or "", 300)) for r in rows[-3:]]


def _customer(conn: sqlite3.Connection, item: OutboxItem, contact: Contact) -> str:
    action = workflow.get_action(conn, item.outbox_id)
    sale = f", sale {action.prospect_id}" if action else ""
    name = f', calls themselves "{contact.name}"' if contact.name else ""
    return f"{contact.contact_id}{sale}{name}"


def _products(catalog: Catalog, request: dict[str, Any]) -> str:
    ids = [p["ref"] for p in request["parts"] if p["type"] == "product"]
    ids += [request["product_id"]] if request["product_id"] else []
    ids += [
        entry["product_id"]
        for p in request["parts"]
        if p["type"] in ("price", "discount") and (entry := catalog.get("price", p["ref"]))
    ]
    named = []
    for product_id in dict.fromkeys(ids):
        product = catalog.get("product", product_id)
        named.append(f"{product['name']} ({product_id})" if product else f"UNKNOWN ({product_id})")
    return ", ".join(named)


def _prices(catalog: Catalog, parts: list[dict[str, Any]]) -> str:
    shown = []
    for part in parts:
        if part["type"] not in ("price", "discount"):
            continue
        price = catalog.get("price", part["ref"])
        text = f"{price['amount']} {price['currency']} per {price['unit']}" if price else "UNKNOWN"
        if part["type"] == "discount":
            text += f", MINUS {part['percent']}%"
        shown.append(f"{text} ({part['ref']})")
    return ", ".join(shown)


def _basis(conn: sqlite3.Connection, item: OutboxItem) -> str:
    """Customer statements stay that: nobody has verified them."""
    action = workflow.get_action(conn, item.outbox_id)
    prospect = workflow.get_prospect(conn, action.prospect_id) if action else None
    record = json.loads((prospect.qualification_json if prospect else None) or "{}")
    known = [
        f"{name.replace('_', ' ')} [{record[name]['source']}]"
        for name in FACTS
        if record.get(name, {}).get("status") == "fact"
    ]
    if not known:
        return "nothing on record"
    read = (
        ". READ BY A MODEL, check it below."
        if operations.read_by_model(conn, item.contact_id)
        else ""
    )
    return f"{', '.join(known)} (their word, not verified){read}"


def _warnings(conn: sqlite3.Connection, item: OutboxItem) -> str:
    found = operations.security_categories(conn, item.contact_id)
    warnings = [f"looked like an attack: {', '.join(found)}"] if found else []
    if repo.open_pauses(conn):
        warnings.append("ALL MAIL IS PAUSED, also after a yes here: see `fieldline pauses`")
    return "; ".join(warnings) or "none"
