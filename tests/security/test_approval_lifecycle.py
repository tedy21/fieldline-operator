"""Every way an approval can go, and what becomes of its action. The table in
docs/proposals/approval-lifecycle.md shows the same.

`test_approval_integrity.py` attacks single steps; this file walks through whole lives.
"""

import sqlite3
from collections.abc import Callable
from typing import Any

import pytest

from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Approval
from fieldline_operator.policy.approvals import ApprovalError

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
OWNER, SESSION = "owner-dev", "run-1"
STATES = ("pending", "granted", "denied", "cancelled")


@pytest.fixture
def offer(sales) -> Any:
    """One message was sent, and a pilot offer waits for the owner."""
    sales.write("e1", NEED)
    sales.write("e2", "Please describe the pilot.")
    assert len(sales.mail.sent()) == 1
    return sales


def actions(h: Any) -> list[Approval]:
    with h.op.db.read() as conn:
        found = conn.execute(
            "SELECT approval_id FROM approvals WHERE subject_kind = 'outbox' ORDER BY rowid"
        ).fetchall()
        return [a for (i,) in found if (a := repo.get_approval(conn, i))]


def outbox(h: Any, approval: Approval) -> str:
    return str(h.outbox_state(approval.subject_id))


def notes(h: Any, approval: Approval) -> list[str]:
    with h.op.db.read() as conn:
        return [
            kind for kind, subject, _ in repo.list_notifications(conn)
            if subject in (approval.subject_id, approval.approval_id)
        ]  # fmt: skip


def decide(h: Any, *, grant: bool, **more: Any) -> None:
    h.op.decide(actions(h)[0].approval_id, grant=grant, by=OWNER, **more)


def change(h: Any, kind: str, entry_id: str, **new: Any) -> None:
    with h.op.db.read() as conn:
        entry = h.op.registry.catalog(conn).get(kind, entry_id)
    proposed = h.op.propose_registry_change(kind, {**entry, **new})
    h.op.decide(proposed.approval_id, grant=True, by=OWNER)


def _nothing(h: Any) -> None: ...


def _price(h: Any) -> None:
    change(h, "price", "dh-pilot", amount="999.00")


def _product(h: Any) -> None:
    change(h, "product", "delivery-harness", limitations=["It does much less than before."])


def _rule(h: Any) -> None:
    with h.op.db.read() as conn:
        (rule,) = [
            r for r in h.op.registry.catalog(conn).all("rule") if r["check"] == "price_quote"
        ]
    change(h, "rule", rule["id"], text="Quote prices only on Mondays.")


def _opt_out(h: Any) -> None:
    h.deliver("late", text="Please unsubscribe me.")


def _hold(h: Any) -> None:
    h.deliver("late", text="I think that maybe we should not be in contact, or should we?")


def _newer_message(h: Any) -> None:
    h.deliver("late", text="What does the pilot include? Please describe the pilot again.")


def _stop(h: Any) -> None:
    h.op.stop(by=OWNER, reason="enough")


GRANTED: dict[str, tuple[Callable[[Any], None], str, list[str]]] = {
    # what happens after the grant -> the action's state, what the owner is told about it
    "nothing": (_nothing, "sent", ["action.sent"]),
    "price changes": (_price, "cancelled", ["action.blocked"]),
    "product changes": (_product, "cancelled", ["action.blocked"]),
    "rule changes": (_rule, "cancelled", ["action.blocked"]),
    "newer message": (_newer_message, "cancelled", []),
    "opt-out": (_opt_out, "cancelled", []),
    "unclear wish": (_hold, "cancelled", []),
    "stop": (_stop, "approved", []),  # a plain session waits; a run is over, see the stop tests
}


@pytest.mark.parametrize("name", GRANTED)
def test_a_granted_approval(offer, name: str) -> None:
    event, state, told = GRANTED[name]
    decide(offer, grant=True)
    event(offer)
    offer.op.work()
    offer.op.beat()
    approval = actions(offer)[0]
    assert approval.state == "granted"  # what the owner said stays on record
    assert outbox(offer, approval) == state
    assert len(offer.mail.sent()) == (2 if state == "sent" else 1)
    assert [n for n in notes(offer, approval) if n.startswith("action.")] == told


@pytest.mark.parametrize("event", [_opt_out, _hold], ids=["opt-out", "unclear wish"])
def test_a_waiting_approval_is_withdrawn(offer, event) -> None:
    event(offer)
    offer.op.work()
    (approval,) = actions(offer)
    assert (approval.state, outbox(offer, approval)) == ("cancelled", "cancelled")
    with pytest.raises(ApprovalError, match="already cancelled"):
        decide(offer, grant=True)
    offer.op.work()
    assert len(offer.mail.sent()) == 1


@pytest.mark.parametrize("event", [_price, _product], ids=["price", "product"])
def test_a_waiting_approval_whose_content_changed(offer, event) -> None:
    """The owner may still say yes, but it is to another text than the one that would go out."""
    event(offer)
    decide(offer, grant=True)
    offer.op.work()
    (approval,) = actions(offer)
    assert outbox(offer, approval) == "cancelled"
    assert "action.blocked" in notes(offer, approval)
    assert len(offer.mail.sent()) == 1


def test_a_newer_message_replaces_a_waiting_approval(offer) -> None:
    offer.write("e3", "What does the pilot include? Please describe the pilot again.")
    first = actions(offer)[0]
    assert (first.state, outbox(offer, first)) == ("cancelled", "cancelled")
    with pytest.raises(ApprovalError):
        decide(offer, grant=True)
    offer.op.work()
    assert all(m["body"] for m in offer.mail.sent())
    assert outbox(offer, first) == "cancelled"


def test_a_refusal_is_final(offer) -> None:
    decide(offer, grant=False)
    offer.op.work()
    (approval,) = actions(offer)
    assert (approval.state, outbox(offer, approval)) == ("denied", "cancelled")
    decide(offer, grant=False)  # saying it twice is not an error
    with pytest.raises(ApprovalError, match="already denied"):
        decide(offer, grant=True)
    offer.op.work()
    offer.op.beat()
    assert len(offer.mail.sent()) == 1


def test_a_correction_asks_again_for_a_new_text(offer) -> None:
    """The only way to a second approval that is built today."""
    decide(offer, grant=False, avoid=("dh-c4",), note="not this one")
    offer.op.work()
    first, second = actions(offer)
    assert (first.state, second.state) == ("denied", "pending")
    assert first.content_sha256 != second.content_sha256 or first.subject_id != second.subject_id
    assert len(offer.mail.sent()) == 1
    offer.op.decide(second.approval_id, grant=True, by=OWNER)
    offer.op.work()
    assert (outbox(offer, first), outbox(offer, second)) == ("cancelled", "sent")


def test_an_invalid_approval_is_not_asked_for_again(offer) -> None:
    """As it is today: the owner is told, and the prospect waits. See the proposal."""
    decide(offer, grant=True)
    _rule(offer)
    offer.op.work()
    offer.clock.advance(days=2)
    offer.op.beat()
    offer.op.work()
    assert len(actions(offer)) == 1
    assert len(offer.mail.sent()) == 1


def test_time_alone_ends_no_approval(offer) -> None:
    """As it is today: nobody has decided on an expiry. The owner is reminded once."""
    offer.clock.advance(days=60)
    offer.op.beat()
    offer.op.beat()
    (approval,) = actions(offer)
    assert notes(offer, approval) == ["attention.approval"]
    decide(offer, grant=True)
    offer.op.work()
    assert outbox(offer, approval) == "sent"


# ---------------------------------------------------------------- the database


@pytest.mark.parametrize("before", ["granted", "denied", "cancelled"])
@pytest.mark.parametrize("after", STATES)
def test_no_decided_approval_can_change(offer, before: str, after: str) -> None:
    approval_id = actions(offer)[0].approval_id
    with offer.op.db.transaction() as conn:
        repo.decide_approval(conn, approval_id, state=before, by=OWNER, at="2027-01-04")
    with (
        pytest.raises(sqlite3.IntegrityError, match="cannot change"),
        offer.op.db.transaction() as conn,
    ):
        conn.execute("UPDATE approvals SET state = ? WHERE approval_id = ?", (after, approval_id))


@pytest.mark.parametrize("state", ["denied", "cancelled", "pending"])
def test_the_outbox_takes_only_a_granted_approval(offer, state: str) -> None:
    """Even if some code marked the action as ready."""
    (approval,) = actions(offer)
    with offer.op.db.transaction() as conn:
        rules = offer.op.registry.catalog(conn).policy_version  # so that only the state is wrong
        if state != "pending":
            repo.decide_approval(
                conn, approval.approval_id, state=state, by=OWNER, at="2027-01-04",
                policy_version=rules,
            )  # fmt: skip
        repo.set_outbox_state(conn, approval.subject_id, "approved", at="2027-01-04", reason="x")
    assert offer.op.outbox.dispatch(approval.subject_id) == "cancelled"
    assert len(offer.mail.sent()) == 1
