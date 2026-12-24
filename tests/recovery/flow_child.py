"""One whole sale over the graph, in a process that kills itself with SIGKILL at a chosen point.

Usage: flow_child.py HOME REGISTRY STAGE [NTH]. Not a test module; see test_flow_kill.py. Running it
again on the same files continues the same sale: every event is delivered again, too.
"""

import functools
import json
import os
import signal
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.config import Settings
from fieldline_operator.executor.flow import SalesFlow
from fieldline_operator.executor.orchestrator import Orchestrator
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.runtime import Operator

NOW = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)
ANA = "ana@acme.sim.test"
MESSAGES = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice.",
    "Please describe the pilot.",
    "We accept the pilot on these terms.",
)
# stage -> the method, and whether to die before it runs or after it returned
STAGES: dict[str, tuple[Any, str, str]] = {
    "before-specialist": (Orchestrator, "run_task", "before"),
    "answer-not-stored": (Orchestrator, "_accept", "before"),
    "answer-stored": (Orchestrator, "_accept", "after"),
    "checkpoint-saved": (SqliteSaver, "put", "after"),
    "paused-for-approval": (SalesFlow, "_paused", "after"),
    "approval-recorded": (Operator, "decide", "after"),
    "before-outbox": (SalesFlow, "_send", "before"),
    "message-accepted": (SandboxMail, "send", "after"),
    "delivery-recorded": (SalesFlow, "_send", "after"),
    "before-order": (SandboxOrders, "place", "before"),
    "order-accepted": (SandboxOrders, "place", "after"),
    "stop-file-only": (KillSwitch, "write_file", "after"),
    "stop-not-answered": (Operator, "stop_run", "after"),
}


class FixedClock:
    def now(self) -> datetime:
        return NOW


def arm(stage: str, nth: int) -> None:
    owner, name, when = STAGES[stage]
    real, calls = getattr(owner, name), 0

    @functools.wraps(real)
    def dying(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == nth and when == "before":
            os.kill(os.getpid(), signal.SIGKILL)
        result = real(*args, **kwargs)
        if calls == nth:
            os.kill(os.getpid(), signal.SIGKILL)
        return result

    setattr(owner, name, dying)


def watch_for_pauses() -> None:
    """`_paused` runs after each graph run that ended in an interrupt."""
    real: Callable[..., None] = SalesFlow.run

    def run(self: Any, case: Any, turn: Any) -> None:
        real(self, case, turn)
        if self.place(case.thread_id)[0] == ("approval",):
            self._paused()

    SalesFlow._paused = lambda self: None  # type: ignore[attr-defined]
    SalesFlow.run = run  # type: ignore[method-assign]


def event(event_id: str, text: str) -> dict[str, Any]:
    payload = {"from_address": ANA, "from_name": "Ana", "text": text}
    return {
        "event_id": event_id,
        "kind": "mail.received",
        "virtual_now": NOW.isoformat(),
        "payload": payload,
    }


def main() -> None:
    home, registry, stage = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    watch_for_pauses()
    if stage in STAGES:
        arm(stage, int(sys.argv[4]) if len(sys.argv) > 4 else 1)
    op = Operator(
        Settings(home=home, registry_dir=registry),
        SandboxMail(home / "sandbox-mail.jsonl"),
        None,
        FixedClock(),
        orders=SandboxOrders(home / "orders.jsonl"),
    )
    op.start()
    call = OperatorEndpoint(op).call
    world = {
        "mcp_url": "https://world.simulated.invalid/mcp",
        "operator_token": "fake",
        "expires_at": "2027-06-01T00:00:00Z",
    }
    call(
        "start_session",
        {
            "run_id": "run-1",
            "client_name": "Simulated client",
            "brief": "Find teams that need help with a backlog.",
            "goal": {"text": "Win pilots", "measure": "pilots"},
            "world": world,
            "virtual_now": NOW.isoformat(),
        },
    )
    for number, text in enumerate(MESSAGES):
        call("deliver", event(f"evt-{number}", text))
        op.work()
        with op.db.read() as conn:
            waiting = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        for approval in waiting:
            op.decide(approval.approval_id, grant=True, by="owner-dev")
        if stage.startswith(("stop", "then-stop")) and number == 1:
            # The pilot offer is approved and has not left.
            stop = {"stop_id": "stop-1", "reason": "test", "virtual_now": NOW.isoformat()}
            print(json.dumps(call("stop", stop)))
            break
        op.work()
    op.close()


if __name__ == "__main__":
    main()
