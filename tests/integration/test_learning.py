"""Later work reflects the owner's corrections, and forecasts are scored against what happened."""

import json
from typing import Any

import pytest
import yaml

from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.memory.service import MemoryScopeError, Scope, Source
from fieldline_operator.persistence import operations
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.approvals import ApprovalError

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
OWNER = "owner-dev"


@pytest.fixture
def careful(make_harness, sales_settings) -> Any:
    """The product waits for approval, so the owner reads every proposal before it leaves."""
    path = sales_settings.registry_dir / "products" / "entries.yaml"
    text = path.read_text().replace("approval_status: approved", "approval_status: pending")
    text = text.replace(f"approved_by: {OWNER}", "approved_by: null")
    text = text.replace("approved_on: '2027-01-01'", "approved_on: null")
    path.write_text(text)
    return make_harness(using=sales_settings)


def _claims(h: Any) -> list[str]:
    """The claims in the newest message that waits for the owner."""
    with h.op.db.read() as conn:
        waiting = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        item = repo.get_outbox(conn, waiting[-1].subject_id)
    return [p["ref"] for p in json.loads(item.request_json)["parts"] if p["type"] == "claim"]


def _deny(h: Any, *avoid: str) -> None:
    with h.op.db.read() as conn:
        waiting = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
    h.op.decide(waiting[-1].approval_id, grant=False, by=OWNER, avoid=avoid, note="too strong")
    h.op.work()


def test_a_correction_changes_this_message_and_every_later_one(careful) -> None:
    h = careful
    h.write("evt-1", NEED)
    first = _claims(h)
    assert len(first) > 1
    _deny(h, first[0])
    assert _claims(h) == first[1:]  # written again, and it still waits for the owner
    assert h.mail.sent() == []
    h.restart()
    h.write("evt-2", NEED, address="bo@bolt.sim.test")
    assert _claims(h) == first[1:]


def test_a_correction_can_be_taken_back(careful) -> None:
    h = careful
    h.write("evt-1", NEED)
    first = _claims(h)
    _deny(h, first[0])
    with h.op.db.read() as conn:
        entry = h.op.memory.current(conn, Scope.BUSINESS, "owner-corrections")[0]
    assert (entry.source_kind, entry.trusted) == ("owner", 1)
    with pytest.raises(ApprovalError):
        h.op.take_back_correction(entry.entry_id, by="agent")
    assert h.op.take_back_correction(entry.entry_id, by=OWNER)
    h.write("evt-2", NEED, address="bo@bolt.sim.test")
    assert _claims(h) == first


def test_a_correction_must_name_a_real_claim_and_come_with_a_denial(careful) -> None:
    h = careful
    h.write("evt-1", NEED)
    with h.op.db.read() as conn:
        approval = next(a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox")
    with pytest.raises(ApprovalError, match="no such claim"):
        h.op.decide(approval.approval_id, grant=False, by=OWNER, avoid=("nope",))
    with pytest.raises(ApprovalError, match="comes with a denial"):
        h.op.decide(approval.approval_id, grant=True, by=OWNER, avoid=("dh-c1",))
    with h.op.db.read() as conn:
        assert repo.get_approval(conn, approval.approval_id).state == "pending"


def test_only_the_owner_and_the_system_write_shared_memory(h) -> None:
    for scope in (Scope.BUSINESS, Scope.WORK):
        for source in (Source.PROSPECT, Source.MODEL):
            with pytest.raises(MemoryScopeError), h.op.db.transaction() as conn:
                h.op.memory.write(
                    conn, scope=scope, subject_id="x", source=source, source_ref="r", content="c"
                )


def test_work_memory_holds_the_latest_start_only(h) -> None:
    h.restart()
    with h.op.db.read() as conn:
        rows = h.op.memory.current(conn, Scope.WORK, "last-start")
    assert len(rows) == 1


def test_a_forecast_is_made_before_and_scored_after(sales) -> None:
    def forecasts() -> list[tuple[float, int | None, float | None]]:
        with sales.op.db.read() as conn:
            return [(f.probability, f.won, f.score) for f in operations.list_forecasts(conn)]

    sales.write("evt-1", NEED)
    assert forecasts() == [(0.5, None, None)]
    sales.write("evt-2", "Thank you, but we have decided against it.")
    assert forecasts() == [(0.5, 0, 0.25)]
    sales.write("evt-3", NEED, address="bo@bolt.sim.test")
    assert forecasts()[1][0] == pytest.approx(1 / 3)  # the loss made the next one more careful


def test_progress_never_calls_an_unset_goal_reached(sales) -> None:
    progress = sales.op.progress()
    assert progress["goal"] == {
        "measure": "pilots_ordered", "target": None, "period_days": None, "deadline": None,
        "status": "unconfirmed",
    }  # fmt: skip
    assert (progress["reached"], progress["mean_brier_score"]) == (0, None)


def test_a_confirmed_goal_counts_only_its_own_period(make_harness, sales_settings) -> None:
    path = sales_settings.registry_dir / "owners" / "entries.yaml"
    (owner,) = yaml.safe_load(path.read_text())
    owner["goal"] = {
        "measure": "pilots_ordered", "target": 1, "period_days": 7, "deadline": "2027-01-31",
        "status": "confirmed",
    }  # fmt: skip
    path.write_text(yaml.safe_dump([owner]))
    h = make_harness(
        using=sales_settings, orders=SandboxOrders(sales_settings.home / "orders.jsonl")
    )
    assert h.op.progress()["target_met"] is False
    h.write("evt-1", NEED)
    h.write("evt-2", "Please describe the pilot.")
    h.approve_all()
    h.write("evt-3", "We accept the pilot on these terms.")
    h.approve_all()
    progress = h.op.progress()
    assert (progress["reached"], progress["target_met"]) == (1, True)
    assert "pilot" in progress["evidence"]
    h.clock.advance(days=8)
    assert h.op.progress()["target_met"] is False
