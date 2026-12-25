"""Drives a real `fieldline serve` process over MCP stdio, the way a caller would."""

import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from fieldline_evals.market import simulated_registry
from fieldline_operator.adapters.sandbox.clock import FileClock
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.config import Settings
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.runtime import Operator
from simhours import START, start_args

CHILD = Path(__file__).with_name("serve_child.py")
SESSION = "run-1"
OWNER = "owner-dev"
ANA = "ana@acme.sim.test"
NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
Json = dict[str, Any]


class Served:
    """One home folder, the process serving it, and the owner's terminal next to it."""

    def __init__(self, tmp_path: Path, repo_root: Path) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        self._time = START
        self._clock_file = tmp_path / "now"
        self._told = self._time  # the last time that the run has heard of
        self._ticks = 0
        self._process: subprocess.Popen[str] | None = None
        self.pass_time()
        registry = simulated_registry(repo_root / "registry", tmp_path / "registry")
        self.env = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(repo_root / "src"),  # this checkout, whatever is installed
            "FIELDLINE_HOME": str(self.home),
            "FIELDLINE_REGISTRY": str(registry),
            "FIELDLINE_CLOCK_FILE": str(self._clock_file),
            "FIELDLINE_TICK_S": "0.05",
            "FIELDLINE_HEARTBEAT_S": "0.2",
            "FIELDLINE_LOG_LEVEL": "ERROR",
            "FIELDLINE_REPLY_REVIEW": "unclear_only",
        }
        self._calls = 0
        # Like every owner command: another process's view of the same database. Never started,
        # so it can approve, stop and review, but it never runs an agent or sends anything.
        self.owner = Operator(
            Settings.from_env(self.env),
            SandboxMail(self.home / "sandbox-mail.jsonl"),
            clock=FileClock(self._clock_file),
        )

    # ------------------------------------------------------------ the process

    def start(self, fault: str | None = None) -> None:
        command = [sys.executable, str(CHILD), fault] if fault else [
            sys.executable, "-m", "fieldline_operator.adapters.cli", "serve",
        ]  # fmt: skip
        self._process = subprocess.Popen(  # noqa: S603 - our own command
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=self.env,
        )
        hello = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "acceptance-test", "version": "1"},
        }
        self._request("initialize", hello)
        self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.call("start_session", **start_args(SESSION))
        self.tick()

    def kill(self) -> None:
        assert self._process is not None
        self._process.kill()
        self._reap()

    def died(self) -> int:
        """Wait until the planned fault has ended the process."""
        assert self._process is not None
        code = self._process.wait(timeout=20)
        self._reap()
        return code

    def close(self) -> int:
        """End it the normal way: the caller closes the connection."""
        assert self._process is not None
        assert self._process.stdin is not None
        self._process.stdin.close()
        code = self._process.wait(timeout=20)
        self._reap()
        return code

    def _reap(self) -> None:
        assert self._process is not None
        self._process.wait(timeout=20)
        for pipe in (self._process.stdin, self._process.stdout):
            if pipe is not None:
                with contextlib.suppress(BrokenPipeError):
                    pipe.close()
        self._process = None

    def end(self) -> None:
        if self._process is not None:
            self.kill()

    # ------------------------------------------------------------ the five tools

    def call(self, tool: str, **arguments: Any) -> Json:
        answer = self._request("tools/call", {"name": tool, "arguments": arguments})
        result: Json = answer["structuredContent"]
        return result

    def _request(self, method: str, params: Json) -> Json:
        self._calls += 1
        self._write({"jsonrpc": "2.0", "id": self._calls, "method": method, "params": params})
        assert self._process is not None
        assert self._process.stdout is not None
        while line := self._process.stdout.readline():
            message = json.loads(line)
            if message.get("id") == self._calls:
                result: Json = message["result"]
                return result
        raise ConnectionError("the operator is gone")

    def _write(self, message: Json) -> None:
        assert self._process is not None
        assert self._process.stdin is not None
        self._process.stdin.write(json.dumps(message) + "\n")
        self._process.stdin.flush()

    def deliver(self, event_id: str, kind: str = "mail.received", **payload: Any) -> Json:
        if kind == "mail.received":
            payload.setdefault("from_address", ANA)
            payload.setdefault("from_name", "Ana")
        now = self._time.isoformat()
        return self.call("deliver", event_id=event_id, kind=kind, virtual_now=now, payload=payload)

    def tick(self) -> None:
        """Only events move a run's time, so say it if the time has moved."""
        if self._process is not None and self._told != self._time:
            self._told = self._time
            self._ticks += 1
            self.deliver(f"tick-{self._ticks}", "tick")
        if self._told > START:
            self.owner.sync_clock()

    # ------------------------------------------------------------ looking and waiting

    def rows(self, sql: str, *values: Any) -> list[Any]:
        with self.owner.db.read() as conn:
            return [tuple(r) for r in conn.execute(sql, values)]

    def count(self, table: str) -> int:
        return int(self.rows(f"SELECT COUNT(*) FROM {table}")[0][0])  # noqa: S608 - our own name

    def until(self, condition: Callable[[], Any], what: str, seconds: float = 20) -> Any:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if value := condition():
                return value
            time.sleep(0.02)
        raise AssertionError(f"never happened: {what}. Now: {self.owner.status()}")

    def idle(self) -> None:
        """Nothing left to do now, twice in a row with a heartbeat in between."""

        def quiet() -> bool:
            return not self.owner.has_work() and not self.rows(
                "SELECT 1 FROM tasks WHERE state IN ('running', 'waiting') "
                "UNION ALL SELECT 1 FROM outbox WHERE state = 'executing' "
                "UNION ALL SELECT 1 FROM inbox WHERE status = 'received'"
            )

        self.until(quiet, "idle")
        self.beats()
        self.until(quiet, "idle after a heartbeat")

    def beats(self, count: int = 2) -> None:
        """Wait for whole heartbeats. They come in real time, not in simulated time."""

        def total() -> int:
            return int((self.rows("SELECT beats FROM heartbeat") or [(0,)])[0][0])

        goal = total() + count
        self.until(lambda: total() >= goal, f"{count} heartbeats")

    def mail(self) -> list[Json]:
        return SandboxMail(self.home / "sandbox-mail.jsonl").sent()

    def lines(self, name: str) -> list[Json]:
        path = self.home / name
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def state(self, address: str = ANA) -> str:
        found = self.rows(
            "SELECT p.state FROM prospects p JOIN contacts c USING (contact_id) "
            "WHERE c.address = ?", address,
        )  # fmt: skip
        return str(found[0][0]) if found else "none"

    def notes(self) -> list[tuple[str, str, str]]:
        with self.owner.db.read() as conn:
            return repo.list_notifications(conn)

    def tasks(self, address: str = ANA) -> list[workflow.Task]:
        with self.owner.db.read() as conn:
            for prospect in workflow.list_prospects(conn):
                contact = repo.get_contact(conn, prospect.contact_id)
                if contact and contact.address == address:
                    return workflow.list_tasks(conn, prospect.prospect_id)
        return []

    # ------------------------------------------------------------ the owner and the world

    def pass_time(self, **delta: float) -> None:
        self._time += timedelta(**delta)
        fresh = self._clock_file.with_suffix(".new")
        fresh.write_text(self._time.isoformat())
        fresh.replace(self._clock_file)  # never half written
        self.tick()

    def waiting(self) -> list[Any]:
        with self.owner.db.read() as conn:
            return [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]

    def approve(self, *, grant: bool = True, avoid: tuple[str, ...] = ()) -> None:
        """Decide the one action that waits, as soon as it does."""
        approval = self.until(self.waiting, "an approval request")[0]
        self.owner.decide(approval.approval_id, grant=grant, by=OWNER, avoid=avoid)

    def sell(self, *, order: bool = True) -> None:
        """A whole sale up to the pilot order, which then waits for the owner or is approved."""
        self.deliver("evt-1", text=NEED)
        self.until(lambda: self.state() == "SOLUTION_PROPOSED", "a proposal")
        self.deliver("evt-2", text="Please describe the pilot.")
        self.approve()
        self.until(lambda: self.state() == "PILOT_PROPOSED", "a delivered pilot offer")
        self.deliver("evt-3", text="We accept the pilot on these terms.")
        self.until(self.waiting, "an order that waits for the owner")
        if order:
            self.approve()
