"""Runs one whole sale and ends its own process at a chosen point, like a kill -9.

Usage: sales_child.py HOME REGISTRY STAGE. Not a test module; see test_p2_failure_injection.py.
Every step may be repeated: after a crash the caller simply runs the same sale again.
"""

import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.agents.model import Answer, Job, TaskKind
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.config import Settings
from fieldline_operator.executor.orchestrator import Orchestrator
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.messaging.outbox import Outbox
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.runtime import Operator

EXIT_CODE = 9
MESSAGES = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice.",
    "Please describe the pilot.",
    "We accept the pilot on these terms.",
)


def die(*args: Any, **kwargs: Any) -> Any:
    os._exit(EXIT_CODE)


class FixedClock:
    def now(self) -> datetime:
        return datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


class Mail(SandboxMail):
    stage = ""

    def send(self, message: Any) -> str:
        if self.stage == "after_claim":
            die()
        reference = super().send(message)
        if self.stage == "during_delivery":
            die()
        return reference


class Brain(RuleBrain):
    stage = ""

    def run(self, job: Job) -> Answer:
        if self.stage == "during_qualification" and job.kind == TaskKind.QUALIFY:
            die()
        return super().run(job)


def patch(stage: str) -> None:
    if stage == "after_event":
        Orchestrator.work = die  # type: ignore[method-assign]
    elif stage == "after_task":
        real_prepare = Orchestrator._prepare

        def prepare(self: Any, task: Any) -> Any:
            return die() if task.kind == TaskKind.QUALIFY else real_prepare(self, task)

        Orchestrator._prepare = prepare  # type: ignore[method-assign]
    elif stage == "after_proposal":
        real_apply = Orchestrator._apply

        def apply(self: Any, task: Any) -> None:
            real_apply(self, task)
            if task.kind == TaskKind.COMPOSE:
                die()

        Orchestrator._apply = apply  # type: ignore[method-assign]
    elif stage == "approval_pending":
        real_approval = Outbox.on_approval

        def on_approval(self: Any, *args: Any, **kwargs: Any) -> None:
            real_approval(self, *args, **kwargs)
            die()  # the decision is written, but not committed

        Outbox.on_approval = on_approval  # type: ignore[method-assign]


def sell(op: Operator) -> None:
    op.start_session("run-1", {})
    for number, text in enumerate(MESSAGES):
        payload = {"from_address": "ana@acme.sim.test", "from_name": "Ana", "text": text}
        op.deliver(IncomingEvent("run-1", f"evt-{number}", "message.received", payload))
        op.work()
        with op.db.read() as conn:
            waiting = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        for approval in waiting:
            op.decide(approval.approval_id, grant=True, by="owner-dev")
        op.work()


def main() -> None:
    home, registry, stage = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    mail, brain = Mail(home / "sandbox-mail.jsonl"), Brain()
    patch(stage)
    op = Operator(
        Settings(home=home, registry_dir=registry, reply_review="unclear_only"),
        mail,
        None,
        FixedClock(),
        orders=SandboxOrders(home / "orders.jsonl"),
        brain=brain,
    )
    op.start()
    mail.stage = brain.stage = stage
    sell(op)
    op.close()


if __name__ == "__main__":
    main()
