"""Market mode as it runs: the wiring of the command line, the endpoint, and a real MCP server in
between. The server is ours and answers with the recorded world."""

import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent

from fieldline_operator.adapters.cli import World
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.relay import answer
from fieldline_operator.runtime import Operator
from market_world import MarketWorld, practice
from simhours import MockWorld, event_args, start_args, stop_args

ORDER = "Ready to book a call and order Product A pilot for week-2."


class MarketServer(MockWorld):
    def __init__(self, market: MarketWorld) -> None:
        super().__init__()
        self.market = market
        self.codes: dict[str, str] = {}  # tools that report an error of their own

    def _tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append(name)
        self.before(name)
        if code := self.codes.get(name):
            text = f'{{"ok": false, "error": {{"code": "{code}", "message": "a secret detail"}}}}'
            return CallToolResult(isError=True, content=[TextContent(type="text", text=text)])
        return self.market.write(name, arguments)


class Running:
    def __init__(self, settings: Any, clock: Any) -> None:
        clock.time = practice(clock).origin
        self.clock = clock
        self.market = practice(clock)
        self.server = MarketServer(self.market)
        self.server.start()
        wiring = World(settings, clock)
        self.op = Operator(settings, wiring.mail, clock=clock, market=wiring.market)
        wiring.connect(self.op)
        assert wiring.client is not None
        self.op.start()
        self.endpoint = OperatorEndpoint(
            self.op, tokens=wiring.tokens, quiesce=wiring.client.quiesce
        )
        self.call = self.endpoint.call

    def begin(self) -> Any:
        return self.call(
            "start_session",
            start_args("run-1", world=self.server.access(), virtual_now=self.at(0)),
        )

    def at(self, day: float) -> str:
        return (self.market.origin + timedelta(days=day)).isoformat()

    def mail(self, event_id: str, day: float, lead: str, person: str, body: str) -> Any:
        self.clock.time = self.market.origin + timedelta(days=day)
        return self.call(
            "deliver",
            event_args(event_id, at=self.clock.time, lead_id=lead, from_person=person,
                       subject="Hello", body=body),
        )  # fmt: skip


@pytest.fixture
def running(settings, clock) -> Iterator[Running]:
    one = Running(replace(settings, mode="market"), clock)
    yield one
    one.op.close()
    one.server.stop()


def test_a_mail_becomes_a_pilot_over_the_wire(running) -> None:
    assert running.begin() == {"accepted": True}
    answer = running.mail("p1-mail", 1, "p1", "p1_cto", ORDER)
    assert answer["status"] == "handled"
    assert list(running.market.orders) == ["fl-p1-product-a-pilot"]
    assert running.call("status", {})["state"] in ("idle", "working")


def test_the_error_of_a_tool_is_known_by_its_code_only(running) -> None:
    running.begin()
    running.server.codes["calendar_book_call"] = "slot_unavailable"
    answer = running.mail("p1-mail", 1, "p1", "p1_cto", ORDER)
    assert answer["status"] == "handled"
    assert running.market.orders
    with running.op.db.read() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT * FROM traces")]
    assert "slot_unavailable" in str(rows)
    assert "secret detail" not in str(rows)


def test_a_stop_does_not_wait_for_a_long_case(running) -> None:
    """The caller gives a stop 15 seconds, and a case can take longer."""
    running.begin()
    inside, answers = threading.Event(), {}

    def slow(tool: str) -> None:
        inside.set()
        time.sleep(0.4)

    running.server.before = slow
    work = threading.Thread(
        target=lambda: answers.update(mail=running.mail("p1-mail", 1, "p1", "p1_cto", ORDER))
    )
    work.start()
    assert inside.wait(5)
    began = time.monotonic()
    assert running.call("stop", stop_args())["stopped"] is True
    took = time.monotonic() - began
    calls = len(running.server.calls)
    work.join(10)
    assert took < 3
    assert len(running.server.calls) <= calls + 1  # at most a read that was on its way
    assert answers["mail"]["status"] == "deferred"
    assert not running.market.orders


def test_the_time_for_an_event_is_kept(running, monkeypatch) -> None:
    from fieldline_operator.market import desk

    running.begin()
    monkeypatch.setattr(desk, "DELIVER_S", 0.5)
    running.server.before = lambda tool: time.sleep(0.2)
    began = time.monotonic()
    answer = running.mail("p1-mail", 1, "p1", "p1_cto", ORDER)
    assert time.monotonic() - began < 3
    assert answer["status"] == "accepted"
    running.server.before = lambda tool: None
    running.op.beat()  # what was left is done between two events
    assert running.market.orders
    assert len(running.market.texts_to("p1_cto")) == 1


def _hook(number: int, kind: str, **data: Any) -> dict[str, Any]:
    return {
        "message_id": f"m{number}", "run_id": "run-1", "kind": "webhook", "type": kind,
        "webhook_id": f"msg_evt_{number}", "body": {"type": kind, "data": data},
    }  # fmt: skip


def test_the_owners_decision_comes_as_a_webhook_and_the_order_leaves(running) -> None:
    """Sim Hours sends decisions and the state of an order this way, not through `deliver`. The
    answer is due in 10 seconds, so nothing is done before it."""
    market = running.market
    market.verdict = lambda approval: "pending"
    running.begin()
    running.mail("p1-mail", 1, "p1", "p1_cto", ORDER)
    assert not market.orders
    market.verdict = lambda approval: "approved"
    number = next(a for a, x in market.approvals.items() if x["subject"].startswith("fl-p1"))
    asked = len(running.server.calls)
    hook = _hook(1, "approval.decided", approval_id=number, decision="approved", approved=True)
    for _ in range(2):
        assert answer(running.endpoint, hook) == {"output": {}}
    assert len(running.server.calls) == asked
    running.op.beat()
    assert list(market.orders) == ["fl-p1-product-a-pilot"]

    told = len(market.texts_to("p1_cto"))
    for n, stage in enumerate(("accepted", "building", "live"), 2):
        market.orders["fl-p1-product-a-pilot"]["status"] = stage
        update = {"stage": stage, "lead_id": "p1", "order_id": "fl-p1-product-a-pilot"}
        assert answer(running.endpoint, _hook(n, "delivery.updated", **update)) == {"output": {}}
        running.op.beat()
    news = market.texts_to("p1_cto")[told:]
    assert len(news) == 1  # not three mails for one order
    assert "its status is now live" in news[0]


def test_the_refusal_of_an_order_that_we_sent_is_no_surprise(running) -> None:
    """The real engine said no to week 4, and said it once more by webhook."""

    def refused(tool: str) -> None:
        running.server.codes["crm_submit_delivery_order"] = "not_possible"

    running.server.before = refused
    running.begin()
    running.mail("p1-mail", 1, "p1", "p1_cto", ORDER)
    said = len(running.market.sent)
    update = {"stage": "rejected", "lead_id": "p1", "order_id": "fl-p1-product-a-pilot"}
    assert answer(running.endpoint, _hook(1, "delivery.updated", **update)) == {"output": {}}
    running.op.beat()
    assert not [m for m in running.market.sent[said:] if "did not order" in m["text"]]
