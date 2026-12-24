"""What one heartbeat finds, repairs, and tells the owner."""

import json

import pytest

from fieldline_operator.persistence import operations, workflow

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)


def test_a_quiet_pipeline_is_ok_and_leaves_no_trace(sales) -> None:
    before = len(sales.traces())
    beats = [sales.op.beat() for _ in range(3)]
    assert {b.state for b in beats} == {"ok"}
    assert len(sales.traces()) == before
    assert sales.notes() == []


def test_an_abandoned_task_runs_again(sales) -> None:
    sales.deliver("evt-1", text=NEED)
    with sales.op.db.transaction() as conn:
        task = workflow.next_task(conn)
        assert workflow.claim_task(conn, task.task_id, "2027-01-04T08:00:00.000000Z")
    assert sales.op.heartbeat.look().state == "unhealthy"
    assert sales.op.beat().repaired == {"tasks": 1}
    sales.op.work()
    assert sales.prospect().state == "SOLUTION_PROPOSED"


def test_a_stopped_operator_only_records(sales) -> None:
    sales.deliver("evt-1", text=NEED)
    with sales.op.db.transaction() as conn:
        task = workflow.next_task(conn)
        workflow.claim_task(conn, task.task_id, "2027-01-04T08:00:00.000000Z")
    sales.op.stop(by="owner-dev", reason="test")
    beat = sales.op.beat()
    assert (beat.state, beat.repaired) == ("stopped", {})
    sales.deliver("evt-2", text="Hello again, we still want to talk about it.")
    assert sales.op.status()["tasks"]["pending"] == 1
    assert not sales.op.has_work()


def test_a_prospect_nobody_can_move_is_reported_once(sales) -> None:
    """An event was read, the only task failed for good, and nothing is scheduled."""
    sales.deliver("evt-1", text=NEED)
    with sales.op.db.transaction() as conn:
        task = workflow.next_task(conn)
        workflow.set_task_state(conn, task.task_id, "failed", "2027-01-04T08:00:00.000000Z")
    for _ in range(3):
        beat = sales.op.beat()
    assert beat.found["blocked_prospects"] == [sales.prospect().prospect_id]
    assert beat.state == "needs_owner"
    assert sales.notes().count("nothing can move this prospect without you") == 1


def test_the_stored_heartbeat_says_when_and_what_without_naming_anyone(sales) -> None:
    sales.write("evt-1", NEED)
    sales.op.beat()
    with sales.op.db.read() as conn:
        at, state, report = operations.last_heartbeat(conn)
    assert (at[:10], state) == ("2027-01-04", "ok")
    assert set(json.loads(report)) == {"found", "repaired"}
    assert "ana" not in report.lower()


@pytest.mark.parametrize("days", [1, 40])
def test_a_long_pause_does_not_flood_anyone(sales, days: int) -> None:
    sales.write("evt-1", NEED)
    sent = len(sales.mail.sent())
    sales.clock.advance(days=days)
    sales.op.beat()
    sales.op.work()
    assert len(sales.mail.sent()) == sent  # not due yet, or far too late to be polite
