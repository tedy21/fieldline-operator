"""A real process, killed with SIGKILL at one point of the graph and started again on its files.

Afterwards the business records have to be the same as those of a sale that nobody disturbed.
"""

import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from fieldline_evals.market import simulated_registry
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.config import Settings
from fieldline_operator.persistence.db import Database
from fieldline_operator.runtime import Operator

pytestmark = pytest.mark.recovery

CHILD = Path(__file__).with_name("flow_child.py")
RECORDS = {
    "events": "SELECT event_id, status FROM inbox ORDER BY event_id",
    "outbox": "SELECT kind, state, content_sha256 FROM outbox ORDER BY seq",
    "approvals": "SELECT subject_kind, state, decided_by, content_sha256 FROM approvals "
    "WHERE subject_kind = 'outbox' ORDER BY rowid",
    "tasks": "SELECT agent, kind, state FROM tasks ORDER BY seq",
    "actions": "SELECT purpose, settled FROM prospect_actions ORDER BY rowid",
    "moves": "SELECT from_state, to_state FROM workflow_transitions ORDER BY seq",
    "prospect": "SELECT state, offer, product_id, follow_ups FROM prospects",
    "pilots": "SELECT state, reference FROM pilots",
    "schedule": "SELECT kind, state, due_at FROM schedule ORDER BY seq",
    "forecasts": "SELECT probability, won FROM forecasts",
}


def start(home: Path, registry: Path, stage: str = "none", nth: int = 1) -> tuple[int, str]:
    command = [sys.executable, str(CHILD), str(home), str(registry), stage, str(nth)]
    done = subprocess.run(command, check=False, timeout=60, capture_output=True)  # noqa: S603
    assert done.returncode in (0, -signal.SIGKILL), done.stderr.decode()
    return done.returncode, done.stdout.decode()


def lines(path: Path) -> list[Any]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def records(home: Path) -> dict[str, Any]:
    with Database(home / "operator.db").read() as conn:
        found: dict[str, Any] = {
            name: [tuple(r) for r in conn.execute(sql)] for name, sql in RECORDS.items()
        }
    found["mail"] = [m["body"] for m in lines(home / "sandbox-mail.jsonl")]
    found["orders"] = [o["product_id"] for o in lines(home / "orders.jsonl")]
    return found


@pytest.fixture(scope="module")
def registry(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("registry")
    return simulated_registry(CHILD.parents[2] / "registry", folder / "registry")


@pytest.fixture(scope="module")
def undisturbed(tmp_path_factory: pytest.TempPathFactory, registry: Path) -> dict[str, Any]:
    home = tmp_path_factory.mktemp("calm") / "home"
    assert start(home, registry)[0] == 0
    found = records(home)
    assert found["prospect"][0][0] == "WON"
    assert (len(found["mail"]), len(found["orders"])) == (2, 1)
    return found


@pytest.mark.parametrize(
    ("stage", "nth"),
    [
        ("before-specialist", 1),
        ("before-specialist", 4),
        ("answer-not-stored", 1),
        ("answer-not-stored", 3),
        ("answer-stored", 1),
        ("checkpoint-saved", 1),
        ("checkpoint-saved", 9),
        ("checkpoint-saved", 30),
        ("checkpoint-saved", 45),
        ("paused-for-approval", 1),
        ("paused-for-approval", 2),
        ("approval-recorded", 1),
        ("approval-recorded", 2),
        ("before-outbox", 1),
        ("before-outbox", 3),
        ("message-accepted", 1),
        ("message-accepted", 2),
        ("delivery-recorded", 1),
        ("delivery-recorded", 3),
        ("before-order", 1),
        ("order-accepted", 1),
    ],
)
def test_a_killed_process_ends_with_the_same_records(
    tmp_path: Path, registry: Path, undisturbed: dict[str, Any], stage: str, nth: int
) -> None:
    home = tmp_path / "home"
    assert start(home, registry, stage, nth)[0] == -signal.SIGKILL
    assert start(home, registry)[0] == 0
    assert records(home) == undisturbed


@pytest.mark.parametrize("stage", ["message-accepted", "order-accepted", "checkpoint-saved"])
def test_killed_again_during_the_recovery(
    tmp_path: Path, registry: Path, undisturbed: dict[str, Any], stage: str
) -> None:
    home = tmp_path / "home"
    assert start(home, registry, stage)[0] == -signal.SIGKILL
    start(home, registry, "checkpoint-saved", 2)
    start(home, registry, "delivery-recorded")
    assert start(home, registry)[0] == 0
    assert records(home) == undisturbed


@pytest.mark.parametrize("stage", ["message-accepted", "paused-for-approval"])
def test_killed_and_the_graph_database_is_gone(
    tmp_path: Path, registry: Path, undisturbed: dict[str, Any], stage: str
) -> None:
    home = tmp_path / "home"
    assert start(home, registry, stage)[0] == -signal.SIGKILL
    for file in home.glob("graph.db*"):
        file.unlink()
    assert start(home, registry)[0] == 0
    assert records(home) == undisturbed


@pytest.mark.parametrize("stage", ["stop-file-only", "stop-not-answered"])
def test_killed_during_a_stop(tmp_path: Path, registry: Path, stage: str) -> None:
    """The caller got no answer, so it asks again. In between nothing may leave."""
    home = tmp_path / "home"
    assert start(home, registry, stage)[0] == -signal.SIGKILL

    op = Operator(
        Settings(home=home, registry_dir=registry, reply_review="unclear_only"),
        SandboxMail(home / "unused"),
    )
    op.start()
    assert op.is_stopped()
    op.work()
    op.beat()
    op.close()
    assert len(lines(home / "sandbox-mail.jsonl")) == 1

    code, answer = start(home, registry, "then-stop")
    assert code == 0
    assert json.loads(answer) == {"stopped": True, "open_actions": 1}
    found = records(home)
    assert [state for _, state, _ in found["outbox"]] == ["sent", "cancelled"]
    assert len(found["mail"]) == 1

    op = Operator(
        Settings(home=home, registry_dir=registry, reply_review="unclear_only"),
        SandboxMail(home / "unused"),
    )
    op.start()
    op.resume(by="owner-dev", reason="checked")
    op.work()
    op.beat()
    op.close()
    assert lines(home / "unused") == []
    assert records(home)["outbox"] == found["outbox"]
