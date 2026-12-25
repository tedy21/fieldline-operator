"""Opt-outs, messages, approvals, retries and two senders at the same moment, 1,000 times.

Who came first is not taken from the code under test: triggers that exist only here write a journal
in the same database, in the order in which the transactions committed.
"""

import random
import threading
import time
from collections import Counter
from dataclasses import replace
from typing import Any

import pytest
from tests.conftest import OWNER

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part
from fieldline_operator.ports.mail import NotSentError

pytestmark = pytest.mark.recovery
SEEDS, ROUNDS = 10, 100
JOURNAL = """
CREATE TABLE journal (n INTEGER PRIMARY KEY AUTOINCREMENT, what TEXT, who TEXT);
CREATE TRIGGER j_out AFTER UPDATE OF handover_at ON outbox WHEN NEW.handover_at IS NOT NULL
BEGIN INSERT INTO journal (what, who) VALUES ('leaves', NEW.recipient_hash); END;
CREATE TRIGGER j_message AFTER INSERT ON contact_messages
BEGIN INSERT INTO journal (what, who) VALUES ('message', NEW.address_hash); END;
CREATE TRIGGER j_opt AFTER INSERT ON opt_outs
BEGIN INSERT INTO journal (what, who) VALUES ('opt_out', NEW.address_hash); END;
CREATE TRIGGER j_hold AFTER INSERT ON contact_holds
BEGIN INSERT INTO journal (what, who) VALUES ('hold', NEW.address_hash); END;
"""


class Unsteady(SandboxMail):
    """Some requests do not get through, so they are tried again."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.dice = random.Random(1)  # noqa: S311 - only timing
        self.calls = 0

    def send(self, message: Any) -> str:
        self.calls += 1
        if self.dice.random() < 0.3:
            raise NotSentError
        return super().send(message)


@pytest.mark.parametrize("seed", range(SEEDS))
def test_nothing_leaves_after_a_restriction_was_stored(make_harness, settings, seed: int) -> None:
    dice = random.Random(seed)  # noqa: S311 - only timing
    strict = replace(settings, reply_review="every_reply")
    h = make_harness(using=strict, mail=Unsteady(settings.home / "sandbox-mail.jsonl"))
    with h.op.db.transaction() as conn:
        for statement in JOURNAL.split("\nCREATE ")[1:]:
            conn.execute("CREATE " + statement)
    errors: list[BaseException] = []
    before: dict[str, int] = {}

    def run(delay: float, action: Any) -> threading.Thread:
        def body() -> None:
            time.sleep(delay)
            try:
                action()
            except ApprovalError:
                pass  # the owner was too late, which is the point
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=body)
        thread.start()
        return thread

    for number in range(ROUNDS):
        address = f"p{number}@acme.sim.test"
        h.deliver(f"q{number}", from_address=address, text="Tell me more")
        contact = h.contact(address, None)
        request = OutboundRequest(
            ActionKind.SEND_MESSAGE, contact.contact_id, "x", (Part.claim("dh-c1"),)
        )
        item = h.op.submit("run-1", request)
        assert item.state == "pending"

        def grant(item: Any = item) -> None:
            h.op.decide(item.approval_id, grant=True, by=OWNER)

        late = dice.random() < 0.4
        if not late:
            grant()
        with h.op.db.read() as conn:
            before[contact.address_hash] = conn.execute("SELECT MAX(n) FROM journal").fetchone()[0]

        def send(item: Any = item) -> None:
            for _ in range(3):
                h.op.outbox.dispatch(item.outbox_id)

        text = dice.choice(["Please opt me out", "Halt", "Thanks, all good.", "unsubscribe"])

        def write(address: str = address, text: str = text, number: int = number) -> None:
            h.deliver(f"r{number}", from_address=address, text=text)

        actions = [send, send, write, write] + ([grant] if late else [])
        threads = [run(dice.random() * 0.03, action) for action in actions]
        for thread in threads:
            thread.join()
        h.op.outbox.dispatch(item.outbox_id)

    assert errors == []
    with h.op.db.read() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT n, what, who FROM journal ORDER BY n")]
    restricted: set[str] = set()
    seen: Counter[str] = Counter()
    for n, what, who in rows:
        if n <= before[who]:
            continue
        if what == "leaves":
            assert who not in restricted, "something left after they had written"
            seen["left first"] += 1
        elif who not in restricted:
            restricted.add(who)
            seen["restricted"] += 1
    assert seen["restricted"] == ROUNDS
    assert h.mail.calls == sum(1 for _, what, _ in rows if what == "leaves")
    keys = [m["key"] for m in h.mail.sent()]
    assert len(keys) == len(set(keys))
    # Both orders happened, so it was a race.
    assert 0 < len(keys) < ROUNDS
