"""An approval is the owner's, for one action, one content, one recipient and one set of rules.

The attacks here come from four sides: the value that resumes the graph, the graph's stored state,
events from outside, and the rows of the database itself.
"""

import inspect
import sqlite3
from typing import Any

import pytest
from langgraph.types import Command

from fieldline_operator.executor.flow import Turn, WorkReport, _config
from fieldline_operator.messaging.outbox import Outbox
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Approval

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
OWNER, BO = "owner-dev", "bo@beta.sim.test"
FORGED = ["granted", "denied", True, False, {"approved": True}, {"approval_status": "granted"}]


@pytest.fixture
def offer(sales) -> Any:
    """A pilot offer waits for the owner."""
    sales.write("e1", NEED)
    sales.write("e2", "Please describe the pilot.")
    return sales


@pytest.fixture
def order(offer) -> Any:
    """A pilot order waits for the owner."""
    offer.approve_all()
    offer.write("e3", "We accept the pilot on these terms.")
    assert offer.prospect().state == "AWAITING_APPROVAL"
    return offer


def waiting(h: Any) -> list[Approval]:
    with h.op.db.read() as conn:
        return [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]


def grant(h: Any) -> Approval:
    (approval,) = waiting(h)
    return h.op.decide(approval.approval_id, grant=True, by=OWNER)


def rows(h: Any, sql: str) -> list[Any]:
    with h.op.db.read() as conn:
        return [r[0] if len(r) == 1 else tuple(r) for r in conn.execute(sql)]


def tamper(h: Any, *sql: str) -> None:
    with h.op.db.transaction() as conn:
        for statement in sql:
            conn.execute(statement)


def change(h: Any, kind: str, entry_id: str, **new: Any) -> None:
    with h.op.db.read() as conn:
        entry = h.op.registry.catalog(conn).get(kind, entry_id)
    proposed = h.op.propose_registry_change(kind, {**entry, **new})
    h.op.decide(proposed.approval_id, grant=True, by=OWNER)


def resume(h: Any, value: Any, thread_id: str) -> dict[str, Any]:
    flow = h.op.orchestrator.flow
    flow._graph().invoke(
        Command(resume=value), _config(thread_id), context=Turn(WorkReport(), frozenset(), 10)
    )
    return flow.place(thread_id)[1]


def thread(h: Any, event_id: str) -> str:
    with h.op.db.read() as conn:
        event = repo.get_event(conn, "run-1", event_id)
    return f"run-1/{h.prospect().prospect_id}/{event.trace_id}"


def sent(h: Any) -> int:
    return len(h.mail.sent())


def last_reason(h: Any) -> str:
    return str(rows(h, "SELECT last_reason FROM outbox ORDER BY seq DESC LIMIT 1")[0])


# ---------------------------------------------------------------- the value that resumes the graph


@pytest.mark.parametrize("value", FORGED)
def test_a_forged_value_decides_nothing_while_the_owner_has_not(offer, value: Any) -> None:
    before = sent(offer)
    state = resume(offer, value, thread(offer, "e2"))
    # The node reports what is stored. If it believed the value, this would say so.
    assert state.get("approval_status") != "granted"
    assert "execution_result" not in state
    assert [a.state for a in waiting(offer)] == ["pending"]
    assert sent(offer) == before


@pytest.mark.parametrize("value", FORGED)
def test_a_forged_value_does_not_turn_a_refusal(offer, value: Any) -> None:
    before, place = sent(offer), thread(offer, "e2")
    offer.op.decide(waiting(offer)[0].approval_id, grant=False, by=OWNER)
    state = resume(offer, value, place)
    assert state["approval_status"] == "denied"
    offer.op.work()
    assert sent(offer) == before


@pytest.mark.parametrize("value", ["denied", False, {"approved": False}])
def test_a_forged_value_does_not_turn_a_grant(offer, value: Any) -> None:
    before, place = sent(offer), thread(offer, "e2")
    decided = grant(offer)
    state = resume(offer, value, place)
    assert state["approval_status"] == "granted"
    assert sent(offer) == before + 1
    with offer.op.db.read() as conn:
        assert repo.get_approval(conn, decided.approval_id) == decided


# ---------------------------------------------------------------- what an approval covers


def test_the_price_changed(order) -> None:
    grant(order)
    change(order, "price", "dh-pilot", amount="999.00")
    order.op.work()
    assert order.orders.placed() == []


@pytest.mark.parametrize(
    "new",
    [
        {"description": "Something else entirely."},
        {"limitations": ["It does much less than before."]},
        {"channel": "owner_manual"},
    ],
    ids=lambda new: next(iter(new)),
)
def test_the_product_of_an_order_changed(order, new: dict[str, Any]) -> None:
    """The order shows only a price, but the customer is promised the product too."""
    grant(order)
    change(order, "product", "delivery-harness", **new)
    order.op.work()
    assert order.orders.placed() == []
    assert last_reason(order) == "the content changed after it was checked"
    assert order.notes()[-1].startswith("order did not go out")


def test_the_rules_changed(offer) -> None:
    before = sent(offer)
    grant(offer)
    with offer.op.db.read() as conn:
        catalog = offer.op.registry.catalog(conn)
        (rule,) = [r for r in catalog.all("rule") if r["check"] == "price_quote"]
    change(offer, "rule", rule["id"], text="Quote prices only on Mondays.")
    offer.op.work()
    assert sent(offer) == before
    assert last_reason(offer) == "the rules changed after the owner approved it"


def test_a_decision_after_the_rules_changed_counts(offer) -> None:
    """What matters is what was in force when the owner decided, not when we asked."""
    before = sent(offer)
    with offer.op.db.read() as conn:
        catalog = offer.op.registry.catalog(conn)
        (rule,) = [r for r in catalog.all("rule") if r["check"] == "price_quote"]
    change(offer, "rule", rule["id"], text="Quote prices only on Mondays.")
    grant(offer)
    offer.op.work()
    assert sent(offer) == before + 1


def test_the_recipient_changed(offer) -> None:
    before = sent(offer)
    grant(offer)
    tamper(offer, "UPDATE contacts SET address = 'eve@evil.sim.test'")
    offer.op.work()
    assert sent(offer) == before
    assert last_reason(offer) == "the content changed after it was checked"


# ---------------------------------------------------------------- one approval, one action


@pytest.fixture
def two(offer) -> Any:
    """Two prospects, each with a pilot offer that waits."""
    offer.write("b1", NEED, BO)
    offer.write("b2", "Please describe the pilot.", BO)
    assert len(waiting(offer)) == 2
    return offer


def test_an_approval_moves_nobody_else(two) -> None:
    before = sent(two)
    ana, bo = waiting(two)
    two.op.decide(ana.approval_id, grant=True, by=OWNER)
    two.op.work()
    assert [m["recipient"] for m in two.mail.sent()[before:]] == ["ana@acme.sim.test"]
    assert [a.approval_id for a in waiting(two)] == [bo.approval_id]
    assert two.prospect(BO).state == "AWAITING_APPROVAL"


def test_the_graph_cannot_send_another_threads_action(two) -> None:
    """State that points at Bo's action, inside Ana's thread."""
    before = sent(two)
    ana, bo = waiting(two)
    two.op.decide(bo.approval_id, grant=True, by=OWNER)
    flow, place = two.op.orchestrator.flow, thread(two, "e2")
    for node in ("outbox", "approval", "record"):
        forged = {
            "next_step": node,
            "pending_action": {"outbox_id": bo.subject_id, "kind": "message.send"},
        }
        flow._graph().update_state(_config(place), forged, as_node="lead")
        flow._graph().invoke(
            None, _config(place), context=Turn(WorkReport(), frozenset({bo.subject_id}), 10)
        )
    assert sent(two) == before
    assert [a.approval_id for a in waiting(two)] == [ana.approval_id]


def test_an_approval_cannot_be_moved_to_another_action(two) -> None:
    ana, bo = waiting(two)
    two.op.decide(ana.approval_id, grant=True, by=OWNER)
    for sql in (
        f"UPDATE approvals SET subject_id = '{ana.subject_id}' "  # noqa: S608
        f"WHERE approval_id = '{bo.approval_id}'",
        "UPDATE approvals SET content_sha256 = 'x' WHERE state = 'pending'",
        "UPDATE approvals SET state = 'denied' WHERE state = 'granted'",
        "UPDATE outbox SET request_json = '{}' WHERE state = 'approved'",
        "UPDATE outbox SET content_sha256 = 'x' WHERE state = 'approved'",
        "UPDATE outbox SET requires_approval = 0 WHERE state = 'pending'",
        "DELETE FROM approvals",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            tamper(two, sql)


def test_the_claim_does_not_rely_on_the_database_guards(offer) -> None:
    """The same attacks with every guard removed: the check before the claim has to hold."""
    before = sent(offer)
    guards = rows(offer, "SELECT name FROM sqlite_master WHERE type = 'trigger'")
    tamper(offer, *(f"DROP TRIGGER {name}" for name in guards))
    tamper(offer, "UPDATE outbox SET state = 'approved' WHERE state = 'pending'")
    offer.op.work()
    assert sent(offer) == before
    assert last_reason(offer) == "the owner has not approved this"
    assert waiting(offer) == []


def test_changed_content_under_a_granted_approval(offer) -> None:
    before = sent(offer)
    grant(offer)
    guards = rows(offer, "SELECT name FROM sqlite_master WHERE type = 'trigger'")
    tamper(offer, *(f"DROP TRIGGER {name}" for name in guards))
    tamper(
        offer,
        "UPDATE outbox SET request_json = replace(request_json, 'dh-c1', 'dh-c4'), "
        "content_sha256 = 'x' WHERE state = 'approved'",
    )
    offer.op.work()
    assert sent(offer) == before


# ---------------------------------------------------------------- repeated and contradicting events


def decided_event(h: Any, event_id: str, approval: Approval, *, granted: bool) -> str:
    answer = h.deliver(
        event_id, "approval.decided", approval_id=approval.approval_id, granted=granted
    )
    return str(answer.status)


def test_a_repeated_decision_makes_one_action(offer) -> None:
    before, (approval,) = sent(offer), waiting(offer)
    for number in range(3):  # new event ids, the same decision
        assert decided_event(offer, f"a{number}", approval, granted=True) == "processed"
        offer.op.work()
    decided_event(offer, "a0", approval, granted=True)  # the same event id
    offer.op.work()
    assert sent(offer) == before + 1


@pytest.mark.parametrize("first", [True, False])
def test_the_first_decision_stands(offer, first: bool) -> None:
    before, (approval,) = sent(offer), waiting(offer)
    decided_event(offer, "a1", approval, granted=first)
    assert decided_event(offer, "a2", approval, granted=not first) == "failed"
    offer.op.work()
    offer.restart()
    offer.op.work()
    assert sent(offer) == before + first
    assert rows(offer, "SELECT state FROM approvals WHERE subject_kind = 'outbox'") == [
        "granted" if first else "denied"
    ]


def test_a_refusal_survives_a_replay_from_every_checkpoint(offer) -> None:
    """LangGraph can start again from any earlier point of a thread."""
    before, place = sent(offer), thread(offer, "e2")
    offer.approve_all(grant=False)
    graph = offer.op.orchestrator.flow._graph()
    points = [p.config for p in graph.get_state_history(_config(place)) if p.next]
    assert len(points) > 5
    for point in points:
        graph.invoke(None, point, context=Turn(WorkReport(), frozenset(), 30))
    offer.op.work()
    assert sent(offer) == before
    assert rows(offer, "SELECT state FROM approvals WHERE subject_kind = 'outbox'") == ["denied"]
    assert rows(offer, "SELECT COUNT(*) FROM outbox WHERE state = 'cancelled'") == [1]


# ---------------------------------------------------------------- a second acceptance


def test_an_acceptance_after_a_withdrawn_order_reaches_the_owner(order) -> None:
    order.write("e4", "Thank you, but we have decided against it.")
    before = order.notes()
    order.write("e5", "We accept the pilot on these terms.")
    assert order.orders.placed() == []
    assert rows(order, "SELECT state FROM outbox WHERE kind = 'pilot.order'") == ["cancelled"]
    assert order.notes()[len(before) :] == [
        "accepted a pilot again, but its first order is over or was different"
    ]


def test_the_claim_is_the_only_place_that_marks_an_action_as_under_way() -> None:
    """If another method could, it would need the same checks."""
    users = [
        name
        for name, method in inspect.getmembers(Outbox, inspect.isfunction)
        if "claim_outbox" in inspect.getsource(method)
    ]
    assert users == ["_claim"]
