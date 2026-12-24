"""The world as a person wants to see it. It only reads."""

import json
from typing import Any

from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.records import TraceRow
from fieldline_world.audit import expectations, invariants, waiting_for_owner
from fieldline_world.state import LABEL, Json
from fieldline_world.world import LocalWorld

LAST = 60  # rows of the event list and of one person's steps


def overview(world: LocalWorld) -> Json:
    state, status = world.state, world.operator.run_status()
    return {
        "label": LABEL,
        "scenario": {k: state.scenario.get(k) for k in ("id", "title", "risk", "seed")},
        "owner": state.owner,
        "factory": state.factory,
        "models": "mocked by local rules" if state.scenario.get("model") else "none",
        "now": state.now,
        "ends": world.end.isoformat(),
        "finished": world.now >= world.end,
        "operator": status["state"],
        "stopped": world.operator.is_stopped(),
        "messages": len(state.mail),
        "orders": world.placed(),
        "waiting_for_owner": len(waiting_for_owner(world)),
        "crashes": state.crashes,
        "restarts": state.restarts,
        "broken_rules": {name: n for name, n in invariants(world).items() if n},
        "different_from_expected": expectations(world) if world.now >= world.end else None,
    }


def snapshot(world: LocalWorld) -> Json:
    state = world.state
    with world.operator.db.read() as conn:
        holds = [
            {"contact_id": h.contact_id, "who": c.address, "reason": h.reason}
            for h in repo.open_holds(conn)
            if (c := repo.get_contact(conn, h.contact_id))
        ]
        notes = [
            {"kind": kind, "text": text} for kind, _, text in repo.list_notifications(conn)[-LAST:]
        ]
        prices = [
            {"id": p["id"], "amount": p["amount"], "currency": p["currency"], "unit": p["unit"]}
            for p in world.operator.registry.catalog(conn).all("price")
            if p["amount"] is not None
        ]
    return overview(world) | {
        "people": _people(world),
        "approvals": waiting_for_owner(world),
        "holds": holds,
        "prices": prices,
        "notes": notes[::-1],
        "owner_log": state.owner_log[::-1][:LAST],
        "events": [
            {
                "at": e["at"],
                "said_at": e["said_at"],
                "id": e["event_id"],
                "kind": e["kind"],
                "who": e["who"],
                "answer": e["answer"]["status"],
                "summary": e["answer"].get("summary", ""),
            }
            for e in state.journal[::-1][:LAST]
        ],
        "rules": invariants(world),
        "coming": [
            {"at": i["at"], "kind": i.get("kind", "script"), "id": i.get("event_id", "")}
            for i in state.queue
            if not i.get("daily")
        ][:10],
    }


def _people(world: LocalWorld) -> list[Json]:
    """Those who are planned, and whoever else wrote."""
    found: dict[str, Json] = {}
    for person in world.people.all:
        spec = person.spec
        found[person.address] = {
            "id": person.id,
            "name": spec["name"],
            "company": spec.get("company", ""),
            "size": spec.get("size"),
            "kind": spec["category"].replace("_", " "),
            "expected": spec["label"]["outcomes"],
        }
    talks = _talks(world)
    for address, talk in talks.items():
        shown = next((t["name"] for t in talk if t.get("name")), address)
        guest = {"id": address.split("@")[0], "name": shown, "company": "", "size": None}
        found.setdefault(address, guest | {"kind": "written by you", "expected": []})
    with world.operator.db.read() as conn:
        traces = repo.list_traces(conn)
        for prospect in workflow.list_prospects(conn):
            contact = repo.get_contact(conn, prospect.contact_id)
            if contact is None or contact.address not in found:
                continue
            chains = {t.trace_id for t in workflow.list_tasks(conn, prospect.prospect_id)}
            found[contact.address] |= {
                "state": prospect.state,
                "product": prospect.product_id,
                "facts": _facts(prospect.qualification_json),
                "steps": [_line(t) for t in traces if t.trace_id in chains][-LAST:],
            }
    return [
        {"state": "not here yet", "product": None, "facts": [], "steps": [], **p}
        | {"talk": talks.get(address, [])}
        for address, p in found.items()
    ]


def _talks(world: LocalWorld) -> dict[str, list[Json]]:
    talks: dict[str, list[Json]] = {}
    seen = set()
    for event in world.state.journal:
        if event["who"] and event["text"] and event["event_id"] not in seen:
            seen.add(event["event_id"])
            line = {"at": event["at"], "from": "them", "text": event["text"]}
            line["name"] = event["payload"].get("from_name")
            talks.setdefault(event["who"], []).append(line)
    for message in world.state.mail:
        line = {"at": message["at"], "from": "fieldline", "text": message["body"]}
        talks.setdefault(message["recipient"], []).append(line)
    return {who: sorted(talk, key=lambda t: t["at"]) for who, talk in talks.items()}


def _facts(qualification: str | None) -> list[Json]:
    record: dict[str, Any] = json.loads(qualification or "{}")
    return [
        {"topic": name.replace("_", " "), "value": value["value"], "status": value["status"]}
        for name, value in record.items()
        if isinstance(value, dict) and {"value", "status"} <= set(value)
    ]


def _line(trace: TraceRow) -> Json:
    rule = f" [{trace.rule_id}]" if trace.rule_id else ""
    return {
        "at": trace.at,
        "what": f"{trace.component}.{trace.action}: {trace.result}{rule}",
        "why": trace.reason,
    }
