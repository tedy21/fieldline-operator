"""A stop or a resume whose process dies half way. Real processes, ended with SIGKILL.

The run has one approved message that did not leave yet, and a graph thread that waits for it.
Whatever happens to the stop, that message must stay where it is.
"""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from fieldline_evals.market import simulated_registry
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.world import WorldAccess, WorldTokens
from fieldline_operator.config import Settings
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.runtime import Operator
from simhours import event_args, start_args, stop_args

pytestmark = pytest.mark.recovery

CHILD = Path(__file__).with_name("stop_child.py")
ANA, OWNER = "ana@acme.sim.test", "owner-dev"
NOW = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)
MESSAGES = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice.",
    "Please describe the pilot.",
)


class FixedClock:
    def now(self) -> datetime:
        return NOW


class Home:
    def __init__(self, folder: Path, registry: Path) -> None:
        self.path = folder / "home"
        self.settings = Settings(home=self.path, registry_dir=registry, reply_review="unclear_only")
        self.clock = folder / "clock"
        self.clock.write_text(NOW.isoformat())
        self.env = {
            "PATH": os.environ["PATH"],
            "FIELDLINE_HOME": str(self.path),
            "FIELDLINE_REGISTRY": str(registry),
            "FIELDLINE_CLOCK_FILE": str(self.clock),
            "FIELDLINE_REPLY_REVIEW": "unclear_only",
        }
        op = self.open()
        call = OperatorEndpoint(op).call
        call("start_session", start_args("run-1"))
        for number, text in enumerate(MESSAGES):
            call("deliver", event_args(f"e{number}", from_address=ANA, text=text))
            op.work()
        with op.db.read() as conn:
            (one,) = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        self.approval = one.approval_id
        op.decide(self.approval, grant=True, by=OWNER)
        op.close()

    def open(self) -> Operator:
        op = Operator(
            self.settings, SandboxMail(self.path / "sandbox-mail.jsonl"), None, FixedClock(),
            orders=SandboxOrders(self.path / "orders.jsonl"),
        )  # fmt: skip
        op.start()
        return op

    def owner(self, stage: str, *command: str) -> tuple[int, str]:
        done = subprocess.run(  # noqa: S603
            [sys.executable, str(CHILD), stage, *command],
            env=self.env, check=False, timeout=60, capture_output=True, text=True,
        )  # fmt: skip
        assert done.returncode in (0, 1, -signal.SIGKILL), done.stderr
        return done.returncode, done.stdout

    def mail(self) -> int:
        return len(SandboxMail(self.path / "sandbox-mail.jsonl").sent())

    def one(self, sql: str) -> Any:
        op = Operator(self.settings, SandboxMail(self.path / "unused"))
        with op.db.read() as conn:
            return conn.execute(sql).fetchone()[0]

    def last_action(self) -> str:
        return str(self.one("SELECT state FROM outbox ORDER BY seq DESC LIMIT 1"))

    def assert_the_run_is_over(self) -> None:
        """Restart, try everything old, resume, and try it again."""
        op = self.open()
        assert op.is_stopped()
        call = OperatorEndpoint(op).call
        for turn in ("stopped", "resumed"):
            op.work()
            op.beat()
            late = {"approval_id": self.approval, "granted": True}
            call("deliver", event_args(f"late-{turn}", "approval.decided", **late))
            text = "We accept the pilot on these terms."
            answer = call("deliver", event_args(f"m-{turn}", from_address=ANA, text=text))
            assert answer["status"] == "ignored"
            call("start_session", start_args("run-1"))
            op.work()
            op.beat()
            if turn == "stopped":
                op.resume(by=OWNER, reason="checked")
        assert call("status", {})["state"] == "stopped"  # no new run was opened
        op.close()
        assert self.mail() == 1
        assert self.one("SELECT state FROM runs") == "stopped"
        assert not (self.path / "orders.jsonl").exists()


@pytest.fixture(scope="module")
def registry(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("registry")
    return simulated_registry(CHILD.parents[2] / "registry", folder / "registry")


@pytest.fixture
def home(tmp_path: Path, registry: Path) -> Home:
    return Home(tmp_path, registry)


@pytest.mark.parametrize(
    "stage", ["file-written", "recorded-not-committed", "committed-not-waited", "not-reported"]
)
def test_the_owners_stop_is_killed_and_nobody_repeats_it(home: Home, stage: str) -> None:
    assert home.owner(stage, "stop")[0] == -signal.SIGKILL
    home.assert_the_run_is_over()
    assert home.last_action() == "cancelled"


@pytest.mark.parametrize("stage", ["file-written", "committed-not-waited"])
def test_the_next_command_after_the_kill_is_a_resume(home: Home, stage: str) -> None:
    """No restart in between that could have tidied up."""
    assert home.owner(stage, "stop")[0] == -signal.SIGKILL
    assert home.owner("none", "resume") == (0, "running\n")
    op = home.open()
    op.work()
    op.beat()
    op.close()
    assert home.mail() == 1
    assert home.one("SELECT state FROM runs") == "stopped"


CONTRACT_KILL = """
import os, signal, sys
sys.path[:0] = [{tests!r}]
from pathlib import Path
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.config import Settings
from fieldline_operator.runtime import Operator
from simhours import stop_args
import stop_child
stage = {stage!r}
stop_child.die_after(*stop_child.STAGES[stage])
settings = Settings(home=Path({home!r}), registry_dir=Path({registry!r}),
                    reply_review="unclear_only")
op = Operator(settings, SandboxMail(Path("x")))
OperatorEndpoint(op).call("stop", stop_args())
"""


@pytest.mark.parametrize(
    "stage", ["file-written", "recorded-not-committed", "committed-not-waited"]
)
def test_the_contracts_stop_is_killed_and_nobody_repeats_it(home: Home, stage: str) -> None:
    """The weakness this file began with: the run went on after the owner's resume."""
    code = CONTRACT_KILL.format(
        tests=str(CHILD.parents[1]), stage=stage, home=str(home.path),
        registry=str(home.settings.registry_dir),
    )  # fmt: skip
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], check=False, timeout=60, capture_output=True, text=True,
        env={**home.env, "PYTHONPATH": str(CHILD.parent)},
    )  # fmt: skip
    assert done.returncode == -signal.SIGKILL, done.stderr
    home.assert_the_run_is_over()
    # A late repeat of the call is answered, and changes nothing.
    op = home.open()
    assert OperatorEndpoint(op).call("stop", stop_args())["stopped"] is True
    op.close()
    assert home.mail() == 1


def test_the_owners_stop_takes_the_worlds_token_away(home: Home) -> None:
    access = WorldAccess("https://world.simulated.invalid/mcp", "fake", NOW)
    WorldTokens(home.path / "world").save("run-1", access)
    code, said = home.owner("none", "stop")
    assert code == 0
    assert "run run-1 is closed for good, with 1 actions open" in said
    assert list((home.path / "world").iterdir()) == []


def test_a_resume_that_is_killed_before_it_counts(home: Home) -> None:
    """The KILL file is gone already, and the database still says "stopped"."""
    home.owner("file-written", "stop")
    assert home.owner("resume-not-committed", "resume")[0] == -signal.SIGKILL
    assert not (home.path / "KILL").exists()
    home.assert_the_run_is_over()


def test_a_resume_that_is_killed_after_it_counted(home: Home) -> None:
    home.owner("none", "stop")
    assert home.owner("resumed", "resume")[0] == -signal.SIGKILL
    op = home.open()
    assert not op.is_stopped()
    op.work()
    op.beat()
    op.close()
    assert home.mail() == 1
    assert home.one("SELECT state FROM runs") == "stopped"


def test_a_restore_that_is_killed_starts_stopped(home: Home, tmp_path: Path) -> None:
    copy = tmp_path / "copy.db"
    home.owner("none", "backup", str(copy))
    for file in home.path.glob("operator.db*"):
        file.unlink()
    assert home.owner("copied-not-stopped", "restore", str(copy))[0] == -signal.SIGKILL
    home.assert_the_run_is_over()


def _until(found: Callable[[], bool]) -> None:
    end = time.monotonic() + 30
    while not found():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_the_stop_reports_a_request_of_a_process_that_then_dies(home: Home) -> None:
    """While it is out the stop waits. When its process dies, the system opens the gate, and
    the action has no known outcome. A restart asks the service, and never sends it again."""
    sender = subprocess.Popen(  # noqa: S603
        [sys.executable, str(CHILD), "sending"], env=home.env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    stopper = None
    try:
        _until((home.path / "sending").exists)
        stopper = subprocess.Popen(  # noqa: S603
            [sys.executable, str(CHILD), "none", "stop"], env=home.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        _until((home.path / "KILL").exists)
        time.sleep(1.0)
        assert stopper.poll() is None  # it waits
        sender.send_signal(signal.SIGKILL)
        out, err = stopper.communicate(timeout=30)
    finally:
        sender.kill()
        sender.wait()
        if stopper is not None and stopper.poll() is None:
            stopper.kill()
            stopper.wait()
    assert stopper.returncode == 0, err
    assert "run run-1 is closed for good" in out
    assert "1 actions have no known outcome" in out
    assert home.last_action() == "executing"
    home.assert_the_run_is_over()
    assert home.last_action() == "cancelled"  # the service says that it never got it
