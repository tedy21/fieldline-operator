"""Runs an operator and ends its own process at a chosen point, like a kill -9.

Usage: crash_child.py HOME REGISTRY STAGE. Not a test module; see test_process_kill.py.
"""

import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.model import ScriptedModel
from fieldline_operator.config import Settings
from fieldline_operator.gateway.gateway import GatewayConfig, ModelPrice
from fieldline_operator.messaging.contacts import OptOuts
from fieldline_operator.messaging.inbox import Inbox, IncomingEvent
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part
from fieldline_operator.ports.model import ModelResponse
from fieldline_operator.runtime import Operator

EXIT_CODE = 9


def die(*args: Any, **kwargs: Any) -> Any:
    os._exit(EXIT_CODE)


class Mail(SandboxMail):
    stage = ""

    def send(self, message: Any) -> str:
        if self.stage == "during_execution":
            die()
        reference = super().send(message)
        if self.stage == "after_acceptance":
            die()
        return reference


def message(contact_id: str, intent: str, part: Part) -> OutboundRequest:
    return OutboundRequest(ActionKind.SEND_MESSAGE, contact_id, intent, (part,))


def work(op: Operator, stage: str) -> None:
    """One opt-out and one answer. Every step may be repeated after a crash."""
    op.start_session("run-1", {"goal": "six calls"})
    if stage == "after_action":
        op.outbox.dispatch_pending = die  # type: ignore[method-assign]
    payload = {"from_address": "bo@beta.sim.test", "text": "unsubscribe"}
    op.deliver(IncomingEvent("run-1", "evt-1", "message.received", payload))
    question = {"from_address": "ana@acme.sim.test", "text": "Tell me more"}
    op.deliver(IncomingEvent("run-1", "evt-2", "message.received", question))
    with op.db.transaction() as conn:
        ana = op.contacts.ensure(conn, "ana@acme.sim.test")
    op.submit(
        "run-1", message(ana.contact_id, "reply:evt-2", Part.claim("dh-c1")), event_id="evt-2"
    )
    op.outbox.dispatch_pending()


def patch(stage: str) -> None:
    if stage == "before_storing":
        Inbox._store = die  # type: ignore[method-assign]
    elif stage == "after_storing":
        Inbox._process = die  # type: ignore[method-assign]
    elif stage == "during_processing":
        real = OptOuts.process
        OptOuts.process = lambda *args: (real(*args), die())  # type: ignore[method-assign,assign,return-value]


def fill_everything(op: Operator) -> None:
    """Leave state of every kind behind, for the restart test."""
    work(op, "")
    with op.db.transaction() as conn:
        eve = op.contacts.ensure(conn, "eve@acme.sim.test")
    granted = op.submit("run-1", message(eve.contact_id, "quote:1", Part.price("dh-pilot")))
    op.submit("run-1", message(eve.contact_id, "quote:2", Part.price("dh-pilot")))
    op.decide(granted.approval_id or "", grant=True, by="owner-dev")
    unclear = {"from_address": "kim@gamma.sim.test", "text": "Halt"}
    op.deliver(IncomingEvent("run-1", "evt-3", "message.received", unclear))
    op.gateway.complete("writer", "s", "p", max_output_tokens=10)
    op.stop(by="owner-dev", reason="test")


def main() -> None:
    home, registry, stage = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    price = ModelPrice(Decimal(1), Decimal(1))
    gateway = GatewayConfig(enabled=True, models={"writer": "m"}, prices={"m": price})
    mail = Mail(home / "sandbox-mail.jsonl")
    model = ScriptedModel(lambda request: ModelResponse("ok", 5, 5))
    op = Operator(
        Settings(home=home, registry_dir=registry, gateway=gateway, reply_review="unclear_only"),
        mail,
        model,
    )
    op.start()
    mail.stage = stage
    patch(stage)
    if stage == "everything":
        fill_everything(op)
        die()
    work(op, stage)
    op.close()


if __name__ == "__main__":
    main()
