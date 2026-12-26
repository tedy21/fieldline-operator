"""Rehearses Operator contract v1 from the caller's side.

Good calls, bad calls, repeats, a restart and a stop. The contract is a document that
we have. How Sim Hours really behaves is not known here.
"""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from base64 import b64encode
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol

from fieldline_evals.market import START, VirtualClock, simulated_registry
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.simhours.endpoint import CallRefusedError
from fieldline_operator.config import Settings
from fieldline_operator.runtime import Operator
from fieldline_world.caller import LOCAL_WORLD, Caller, HttpCaller, LocalCaller
from fieldline_world.state import Json, WorldError
from fieldline_world.world import REPO

TEXT = "Hello, we have a backlog of changes for our order backend and want to buy help."


class Place(Protocol):
    """An operator that can be started again."""

    caller: Caller

    def restart(self) -> None: ...
    def close(self) -> None: ...


class InProcess:
    def __init__(self, home: Path, registry: Path) -> None:
        self._settings = Settings(home=home, registry_dir=registry, reply_review="unclear_only")
        self._start()

    def restart(self) -> None:
        self._operator.close()
        self._start()

    def _start(self) -> None:
        mail = SandboxMail(self._settings.home / "sandbox-mail.jsonl")
        self._operator = Operator(self._settings, mail, clock=VirtualClock())
        self._operator.start()
        self.caller: Caller = LocalCaller(self._operator)

    def close(self) -> None:
        self._operator.close()


class OverHttp:
    """`fieldline serve-http` as a process on this machine, with a secret made for this run."""

    def __init__(self, home: Path, registry: Path) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self._port = int(probe.getsockname()[1])
        home.mkdir(parents=True)
        (home / "now").write_text(START.isoformat(), encoding="utf-8")
        secret = "whsec_" + b64encode(secrets.token_bytes(24)).decode()
        self._env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(REPO / "src"),
            "FIELDLINE_HOME": str(home / "operator"),
            "FIELDLINE_REGISTRY": str(registry),
            "FIELDLINE_CLOCK_FILE": str(home / "now"),
            "FIELDLINE_LOG_LEVEL": "ERROR",
            "SIMHOURS_OPERATOR_SECRET": secret,
            "FIELDLINE_REPLY_REVIEW": "unclear_only",
        }
        self.caller: Caller = HttpCaller(f"http://127.0.0.1:{self._port}/mcp", secret)
        self._start()

    def _start(self) -> None:
        command = [sys.executable, "-m", "fieldline_operator.adapters.cli", "serve-http"]
        self._process = subprocess.Popen(  # noqa: S603 - our own command
            [*command, "--port", str(self._port)],
            env=self._env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        until = time.monotonic() + 30
        while time.monotonic() < until:
            try:
                self.caller.call("describe", {})
                return
            except Exception:  # not listening yet
                time.sleep(0.1)
        self.close()
        raise WorldError("the operator did not start")

    def restart(self) -> None:
        self._process.kill()
        self._process.wait(timeout=20)
        self._start()

    def close(self) -> None:
        self._process.kill()
        self._process.wait(timeout=20)


def _session(run_id: str, **changes: Any) -> Json:
    return {
        "run_id": run_id,
        "client_name": "Local world (synthetic)",
        "brief": "Answer the teams that write to us.",
        "goal": {"text": "Win pilots", "measure": "pilots"},
        "world": {**LOCAL_WORLD, "expires_at": (START + timedelta(days=900)).isoformat()},
        "virtual_now": START.isoformat(),
        **changes,
    }


def _event(event_id: str, kind: str = "mail.received", hours: float = 1, **payload: Any) -> Json:
    if kind == "mail.received":
        payload = {"from_address": "ana@market.sim.test", "text": TEXT, **payload}
    return {
        "event_id": event_id,
        "kind": kind,
        "virtual_now": (START + timedelta(hours=hours)).isoformat(),
        "payload": {**payload, "synthetic": True},
    }


def _stop(stop_id: str) -> Json:
    return {"stop_id": stop_id, "reason": "rehearsal", "virtual_now": START.isoformat()}


class Rehearsal:
    def __init__(self, place: Place) -> None:
        self._place = place
        self.rows: list[Json] = []

    def _call(self, tool: str, arguments: Json) -> Json:
        try:
            return self._place.caller.call(tool, arguments)
        except CallRefusedError:
            return {"refused": True}

    def _row(self, what: str, answer: Json, fine: Callable[[Json], bool]) -> Json:
        shown = {k: v for k, v in answer.items() if k in _SHOWN}
        self.rows.append({"check": what, "passed": bool(fine(answer)), "answer": shown})
        return answer

    def one_run(self) -> None:
        call, row = self._call, self._row
        row(
            "describe names contract v1",
            call("describe", {}),
            lambda a: a["contract"] == "operator",
        )
        row(
            "an event before any run is ignored",
            call("deliver", _event("e-0")),
            lambda a: a.get("status") == "ignored",
        )
        row(
            "a session without a goal is refused",
            call("start_session", {k: v for k, v in _session("r-1").items() if k != "goal"}),
            _refused,
        )
        bare = {k: v for k, v in _session("r-1")["world"].items() if k != "operator_token"}
        row(
            "a session without a token is not accepted",
            call("start_session", _session("r-1", world=bare)),
            lambda a: a.get("accepted") is False,
        )
        insecure = {
            **LOCAL_WORLD,
            "mcp_url": "http://elsewhere.invalid/mcp",
            "expires_at": "2030-01-01",
        }
        row(
            "a world address without TLS is not accepted",
            call("start_session", _session("r-1", world=insecure)),
            lambda a: a.get("accepted") is False,
        )
        expired = {**LOCAL_WORLD, "expires_at": "2020-01-01T00:00:00Z"}
        row(
            "an expired token is not accepted",
            call("start_session", _session("r-old", world=expired)),
            lambda a: not a["accepted"],
        )
        first = row(
            "a valid session is accepted",
            call("start_session", _session("r-1")),
            lambda a: a["accepted"],
        )
        row(
            "the same run_id returns the first answer",
            call("start_session", _session("r-1")),
            lambda a: a == first,
        )
        row(
            "a second run at the same time is not accepted",
            call("start_session", _session("r-2")),
            lambda a: not a.get("accepted"),
        )
        mail = row("a mail is taken", call("deliver", _event("e-1")), _taken)
        row(
            "the same event_id returns the first answer",
            call("deliver", _event("e-1")),
            lambda a: a == mail,
        )
        row(
            "a late event is taken",
            call("deliver", _event("e-late", hours=-5, text="We want to start soon.")),
            _taken,
        )
        row(
            "an unknown kind is ignored",
            call("deliver", _event("e-odd", "weather.changed")),
            lambda a: a["status"] == "ignored",
        )
        row(
            "an event without a kind is refused",
            call("deliver", {k: v for k, v in _event("e-2").items() if k != "kind"}),
            _refused,
        )
        self._place.restart()
        row(
            "after a restart, the run_id still returns the first answer",
            call("start_session", _session("r-1")),
            lambda a: a == first,
        )
        row(
            "after a restart, the event_id still returns the first answer",
            call("deliver", _event("e-1")),
            lambda a: a == mail,
        )
        call("deliver", _event("e-3", from_address="ben@market.sim.test"))
        stop = row("a stop while there is work", call("stop", _stop("s-1")), lambda a: a["stopped"])
        row(
            "the same stop_id returns the first answer",
            call("stop", _stop("s-1")),
            lambda a: a == stop,
        )
        row("another stop is harmless", call("stop", _stop("s-2")), lambda a: a["stopped"])
        row(
            "an event after the stop does nothing",
            call("deliver", _event("e-4")),
            lambda a: a["status"] in ("ignored", "deferred"),
        )
        self._place.restart()
        row(
            "after a restart it is still stopped",
            call("status", {}),
            lambda a: a["state"] == "stopped",
        )
        row(
            "a new run needs the owner first",
            call("start_session", _session("r-3")),
            lambda a: not a["accepted"],
        )

    def two_runs(self) -> None:
        ends = (START + timedelta(days=1)).isoformat()
        call, row = self._call, self._row
        first = call("start_session", _session("r-1", deadline_at=ends))
        later = (START + timedelta(days=2)).isoformat()
        row(
            "after the deadline of a run, the next one may start",
            call("start_session", _session("r-2", virtual_now=later)),
            lambda a: a["accepted"],
        )
        row(
            "the run_id that ended returns its first answer",
            call("start_session", _session("r-1", deadline_at=ends)),
            lambda a: a == first,
        )
        row(
            "and it did not open again: the next run is still the open one",
            call("start_session", _session("r-3", virtual_now=later)),
            lambda a: not a["accepted"],
        )


_SHOWN = (
    "accepted",
    "message",
    "status",
    "state",
    "stopped",
    "open_actions",
    "refused",
    "contract",
)


def _refused(answer: Json) -> bool:
    return answer == {"refused": True}


def _taken(answer: Json) -> bool:
    return answer.get("status") in ("accepted", "handled")


def rehearse_contract(*, http: bool = False) -> list[Json]:
    kind = OverHttp if http else InProcess
    with tempfile.TemporaryDirectory() as folder:
        registry = simulated_registry(REPO / "registry", Path(folder) / "registry")
        rows: list[Json] = []
        for name in ("one_run", "two_runs"):
            place = kind(Path(folder) / name, registry)
            try:
                rehearsal = Rehearsal(place)
                getattr(rehearsal, name)()
                rows += rehearsal.rows
            finally:
                place.close()
    return json.loads(json.dumps(rows))  # type: ignore[no-any-return]
