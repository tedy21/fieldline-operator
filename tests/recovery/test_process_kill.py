"""Real processes, really ended, then started again on the same files."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database

pytestmark = pytest.mark.recovery

CHILD = Path(__file__).with_name("crash_child.py")


@pytest.fixture
def run_child(settings, registry_dir: Path) -> Any:
    def run(stage: str) -> int:
        command = [sys.executable, str(CHILD), str(settings.home), str(registry_dir), stage]
        result = subprocess.run(command, check=False, timeout=60, capture_output=True)  # noqa: S603
        assert result.returncode in (0, 9), result.stderr.decode()
        return result.returncode

    return run


@pytest.mark.parametrize(
    ("stage", "left_behind"),
    [
        ("before_storing", {"inbox": {}, "outbox": {}}),
        ("after_storing", {"inbox": {"received": 1}, "outbox": {}}),
        ("during_processing", {"inbox": {"received": 1}, "outbox": {}}),
        ("after_action", {"inbox": {"processed": 2}, "outbox": {"approved": 1}}),
        ("during_execution", {"inbox": {"processed": 2}, "outbox": {"executing": 1}}),
        ("after_acceptance", {"inbox": {"processed": 2}, "outbox": {"executing": 1}}),
    ],
)
def test_a_kill_at_any_stage_loses_and_repeats_nothing(
    run_child, make_harness, settings, stage: str, left_behind: dict[str, dict[str, int]]
) -> None:
    assert run_child(stage) == 9
    with Database(settings.home / "operator.db").read() as conn:
        counts = repo.count_by_state(conn)
    assert {k: counts[k] for k in left_behind} == left_behind

    assert run_child("none") == 0  # the caller delivers everything again
    assert run_child("none") == 0

    h = make_harness()
    assert [m["recipient"] for m in h.mail.sent()] == ["ana@acme.sim.test"]
    status = h.op.status()
    assert status["inbox"] == {"processed": 2}
    assert status["outbox"] == {"sent": 1}
    assert [t.result for t in h.traces("opt_out.recorded")] == ["recorded"]


def test_all_state_survives_a_killed_process(run_child, make_harness) -> None:
    assert run_child("everything") == 9
    h = make_harness()
    status = h.op.status()
    assert status["state"] == "stopped"
    assert status["inbox"] == {"processed": 3}
    assert status["outbox"] == {"approved": 1, "pending": 1, "sent": 1}
    assert status["approvals"] == {"granted": 1, "pending": 1}
    assert status["holds"] == {"open": 1}
    assert status["budget"]["committed_usd"] == "0.00001"
    h.op.outbox.dispatch_pending()
    assert len(h.mail.sent()) == 1
    ana, bo = h.contact("ana@acme.sim.test"), h.contact("bo@beta.sim.test")
    with h.op.db.read() as conn:
        assert repo.is_opted_out(conn, bo.address_hash)
        bundle = h.op.context.retrieve(
            conn, session_id="run-1", contact_id=ana.contact_id, product_id="delivery-harness"
        )
        assert h.op.registry.catalog(conn).get("price", "dh-pilot")["amount"] == "100.00"
    assert [i.content for i in bundle.contact] == ["Tell me more"]
    assert [i.content for i in bundle.session] == ["six calls"]
    assert len(bundle.history) == 1
