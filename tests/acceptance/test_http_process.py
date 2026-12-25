"""The whole path as separate processes: a signing MCP client, `fieldline serve-http` in `simhours`
mode, and a mock world. All three are on this machine; the real Sim Hours was never called."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from acceptance.driver import ANA, NEED, OWNER
from fieldline_evals.market import simulated_registry
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.simhours import contract
from fieldline_operator.config import Settings
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.runtime import Operator
from simhours import (
    MAP,
    SECRET,
    START,
    TOKEN,
    MockWorld,
    SigningAuth,
    event_args,
    free_port,
    mock_world,
    signed,
    start_args,
    stop_args,
    tool_call,
)

pytestmark = pytest.mark.e2e


class Process:
    def __init__(
        self, tmp_path: Path, repo_root: Path, world: MockWorld, more: dict[str, str] | None = None
    ) -> None:
        self.world = world
        self.home = tmp_path / "home"
        self.log = tmp_path / "log"
        (tmp_path / "map.yaml").write_text(MAP)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self.env = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(repo_root / "src"),
            "FIELDLINE_HOME": str(self.home),
            "FIELDLINE_REGISTRY": str(
                simulated_registry(repo_root / "registry", tmp_path / "registry")
            ),
            "FIELDLINE_MODE": "simhours",
            "FIELDLINE_REPLY_REVIEW": "unclear_only",
            "FIELDLINE_SIMHOURS_MAP": str(tmp_path / "map.yaml"),
            "SIMHOURS_OPERATOR_SECRET": SECRET,
            "FIELDLINE_TICK_S": "0.05",
            "FIELDLINE_HEARTBEAT_S": "0.2",
            **(more or {}),
        }
        self.process: subprocess.Popen[bytes] | None = None
        self.start()
        # The owner's terminal: another process's view of the same database.
        self.owner = Operator(Settings.from_env(self.env), SandboxMail(tmp_path / "unused"))

    def start(self) -> None:
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(  # noqa: S603 - our own command
                [
                    sys.executable, "-m", "fieldline_operator.adapters.cli", "serve-http",
                    "--port", str(self.port),
                ],
                env=self.env, stdout=log, stderr=log,
            )  # fmt: skip

        def answers() -> bool:
            try:
                return bool(self.call("describe"))
            except httpx.TransportError:
                assert self.process is not None
                assert self.process.poll() is None, self.log.read_text()
                return False

        until(answers, "the server answers")

    def kill(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait(10)

    def call(self, tool: str, arguments: Any = None) -> Any:
        body = tool_call(tool, arguments or {})
        response = httpx.post(self.url, content=body, headers=signed(body), timeout=20)
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        assert not result["isError"], result
        return result["structuredContent"]

    def deliver(self, event_id: str, text: str, at: datetime = START) -> Any:
        event = event_args(event_id, at=at, from_address=ANA, from_name="Ana", text=text)
        return self.call("deliver", event)

    def approve(self) -> None:
        def waiting() -> list[str]:
            with self.owner.db.read() as conn:
                return [a.approval_id for a in repo.pending_approvals(conn)]

        self.owner.decide(until(waiting, "an approval request")[0], grant=True, by=OWNER)

    def sell(self) -> None:
        """A sale with an owner who says yes to the offer and to the order."""
        self.deliver("evt-1", NEED)
        until(lambda: len(self.world.sent) == 1, "a proposal")
        self.deliver("evt-2", "Please describe the pilot.")
        self.approve()
        until(lambda: len(self.world.sent) == 2, "a pilot offer")
        self.deliver("evt-3", "We accept the pilot on these terms.")
        self.approve()

    def outbox(self) -> list[str]:
        with self.owner.db.read() as conn:
            return [r[0] for r in conn.execute("SELECT state FROM outbox ORDER BY rowid")]


def until(condition: Callable[[], Any], what: str, seconds: float = 20) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := condition():
            return value
        time.sleep(0.03)
    raise AssertionError(f"never happened: {what}")


@pytest.fixture
def world() -> Iterator[MockWorld]:
    with mock_world() as running:
        yield running


@pytest.fixture
def served(tmp_path, repo_root, world) -> Iterator[Process]:
    running = Process(tmp_path, repo_root, world)
    yield running
    running.kill()


def test_a_run_over_signed_http_into_a_world(served, world) -> None:
    """With the MCP SDK's own client, which opens a session the usual way."""

    async def scenario() -> None:
        async with (
            httpx.AsyncClient(auth=SigningAuth(), timeout=20) as http,
            streamable_http_client(served.url, http_client=http) as (read, write, _),
            ClientSession(read, write) as client,
        ):
            await client.initialize()
            assert tuple(t.name for t in (await client.list_tools()).tools) == contract.TOOLS
            event = event_args("evt-1", from_address=ANA, from_name="Ana", text=NEED)
            for tool, arguments in (
                ("describe", {}),
                ("start_session", start_args("run-1", world=world.access())),
                ("deliver", event),
                ("status", {}),
            ):
                result = await client.call_tool(tool, arguments)
                Draft202012Validator(contract.OUTPUTS[tool]).validate(result.structuredContent)

    anyio.run(scenario)
    until(lambda: world.sent, "a message in the world")
    until(lambda: served.call("status")["state"] == "idle", "idle")
    assert [m["to"] for m in world.sent] == [ANA]

    # A follow-up that is due on day three, although the process died in between.
    served.kill()
    served.start()
    tick = event_args("t-1", "tick", at=START + timedelta(days=3, hours=1))
    assert served.call("deliver", tick)["event_id"] == "t-1"
    until(lambda: len(world.sent) == 2, "the follow-up")

    assert served.call("stop", stop_args())["stopped"] is True
    served.kill()
    served.start()
    assert served.call("status")["state"] == "stopped"
    served.deliver("evt-2", NEED, at=START + timedelta(days=4))
    time.sleep(0.6)  # three heartbeats
    assert len(world.sent) == 2
    assert TOKEN not in served.log.read_text()
    assert SECRET not in served.log.read_text()


def test_a_kill_right_after_the_world_took_a_message(served, world) -> None:
    """SIGKILL while the world is answering: the message is there, but nobody was told."""

    def die(tool: str, found: Any) -> Any:
        world.answer = None
        served.process.send_signal(signal.SIGKILL)
        return {"mail": {"id": found["ref"]}}

    world.answer = die
    served.call("start_session", start_args("run-1", world=world.access()))
    served.deliver("evt-1", NEED)
    served.process.wait(20)
    assert served.outbox() == ["executing"]
    served.start()
    until(lambda: served.outbox() == ["sent"], "the lookup finds it")
    time.sleep(0.6)
    assert world.calls == ["mock_post_mail", "mock_find_mail"]


def test_a_stop_answers_while_the_world_hangs(served, world) -> None:
    world.before = lambda tool: time.sleep(3)
    served.call("start_session", start_args("run-1", world=world.access()))
    served.deliver("evt-1", NEED)
    until(lambda: world.calls, "a write under way")
    began = time.monotonic()
    assert served.call("status")["state"] == "working"
    assert served.call("stop", stop_args()) == {"stopped": True, "open_actions": 1}
    assert time.monotonic() - began < contract.LIMITS["stop"]
    assert len(world.calls) == 1
    served.owner.resume(by=OWNER, reason="checked")
    time.sleep(0.6)
    assert len(world.sent) == 1


def test_nothing_is_served_without_a_secret(tmp_path: Path, repo_root: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "fieldline_operator.adapters.cli", "serve-http"],
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(repo_root / "src"),
            "FIELDLINE_HOME": str(tmp_path / "home"),
            "FIELDLINE_REGISTRY": str(repo_root / "registry"),
        },
        capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert done.returncode != 0
    assert "SIMHOURS_OPERATOR_SECRET" in done.stderr
