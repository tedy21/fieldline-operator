"""LangGraph runs an interrupted node again from its start. These tests end the operator before and
after the effect of every node, and compare the outcome with a sale that nobody disturbed."""

import functools
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.executor.flow import SPECIALISTS, WORK_NODES, SalesFlow

pytestmark = pytest.mark.recovery

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
METHODS = {
    "lead": "_lead",
    "handoff": "_handoff",
    "policy": "_policy",
    "approval": "_approval",
    "outbox": "_send",
    "record": "_record",
    "follow_up": "_follow_up",
}


class Died(BaseException):
    """Like SIGKILL: no handler of ours may catch it."""


class Fault:
    """Ends the operator at the first call, and then again at every `every`-th one."""

    def __init__(self, every: int = 2) -> None:
        self.calls, self.every, self.deaths = 0, every, 0

    def hit(self) -> None:
        self.calls += 1
        if (self.calls - 1) % self.every == 0:
            self.deaths += 1
            raise Died


def _dying(real: Callable[..., Any], fault: Fault, when: str) -> Callable[..., Any]:
    @functools.wraps(real)
    def node(*args: Any, **kwargs: Any) -> Any:
        if when == "before":
            fault.hit()
        result = real(*args, **kwargs)
        if when == "after":  # the effect is stored, but the checkpoint is not
            fault.hit()
        return result

    return node


def sell(h: Any, between: Callable[[], None] = lambda: None) -> int:
    """One sale with a follow-up and two approvals. Returns how often the operator died."""
    deaths = 0

    def go() -> None:
        nonlocal deaths
        while True:
            try:
                h.op.work()
                between()
                return
            except Died:
                deaths += 1
                h.restart()

    h.deliver("evt-1", text=NEED)
    go()
    h.clock.advance(days=3, hours=1)
    go()
    for event_id, text in (
        ("evt-2", "Please describe the pilot."),
        ("evt-3", "We accept the pilot on these terms."),
    ):
        h.deliver(event_id, text=text)
        go()
        with h.op.db.read() as conn:
            waiting = conn.execute(
                "SELECT approval_id FROM approvals "
                "WHERE state = 'pending' AND subject_kind = 'outbox'"
            ).fetchall()
        assert len(waiting) == 1
        h.op.decide(waiting[0]["approval_id"], grant=True, by="owner-dev")
        go()
    return deaths


def outcome(h: Any) -> dict[str, Any]:
    with h.op.db.read() as conn:
        counts = {
            name: conn.execute(sql).fetchall()
            for name, sql in {
                "outbox": "SELECT kind, state, COUNT(*) FROM outbox GROUP BY 1, 2 ORDER BY 1, 2",
                "approvals": "SELECT state, COUNT(*) FROM approvals GROUP BY 1 ORDER BY 1",
                "tasks": "SELECT kind, state, COUNT(*) FROM tasks GROUP BY 1, 2 ORDER BY 1, 2",
                "moves": "SELECT from_state, to_state FROM workflow_transitions ORDER BY seq",
                "schedule": "SELECT kind, state, COUNT(*) FROM schedule GROUP BY 1, 2",
            }.items()
        }
    found = {name: [tuple(r) for r in rows] for name, rows in counts.items()}
    return found | {
        "mail": [m["body"] for m in h.mail.sent()],
        "orders": len(h.orders.placed()),
        "state": h.prospect().state,
    }


@pytest.fixture
def fresh(make_harness, sales_settings) -> Callable[[], Any]:
    orders = SandboxOrders(sales_settings.home / "orders.jsonl")
    return lambda: make_harness(using=sales_settings, orders=orders)


@pytest.fixture(scope="module")
def calm() -> dict[str, Any]:
    """Filled by the first undisturbed sale: its outcome, and how often each node ran."""
    return {}


@pytest.fixture
def undisturbed(tmp_path_factory, calm, clock, make_harness, sales_settings) -> dict[str, Any]:
    if not calm:
        began = clock.time
        home = tmp_path_factory.mktemp("calm")
        h = make_harness(
            using=replace(sales_settings, home=home),
            orders=SandboxOrders(home / "orders.jsonl"),
        )
        assert sell(h) == 0
        calm.update(outcome(h))
        assert calm["state"] == "WON"
        assert calm["orders"] == 1
        assert len(calm["mail"]) == 3  # proposal, follow-up, pilot offer
        h.op.close()
        clock.time = began
    return calm


def _inject(monkeypatch: pytest.MonkeyPatch, node: str, fault: Fault, when: str) -> None:
    if node in METHODS:
        real = getattr(SalesFlow, METHODS[node])
        monkeypatch.setattr(SalesFlow, METHODS[node], _dying(real, fault, when))
        return
    build = SalesFlow._specialist

    def specialist(self: SalesFlow, agent: Any) -> Any:
        made = build(self, agent)
        return _dying(made, fault, when) if agent.value == node else made

    monkeypatch.setattr(SalesFlow, "_specialist", specialist)


def test_every_node_is_covered() -> None:
    assert {*METHODS, *SPECIALISTS} == {"lead", *WORK_NODES}


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("node", sorted({*METHODS, *(a.value for a in SPECIALISTS)}))
def test_dying_again_and_again_at_a_node_changes_nothing_about_the_sale(
    fresh, monkeypatch, undisturbed, node: str, when: str
) -> None:
    fault = Fault()
    _inject(monkeypatch, node, fault, when)
    h = fresh()
    assert sell(h) == fault.deaths >= 1
    assert outcome(h) == undisturbed


@pytest.mark.parametrize(("when", "every", "deaths"), [("before", 2, 3), ("after", 1, 3)])
def test_dying_around_each_message_sends_it_once(
    fresh, monkeypatch, undisturbed, when: str, every: int, deaths: int
) -> None:
    """The narrowest gap: the world has the message, and neither database knows it."""
    h = fresh()
    monkeypatch.setattr(h.mail, "send", _dying(h.mail.send, Fault(every), when))
    assert sell(h) == deaths
    assert outcome(h) == undisturbed


@pytest.mark.parametrize("when", ["before", "after"])
def test_dying_around_the_order_places_it_once(fresh, monkeypatch, undisturbed, when: str) -> None:
    h = fresh()
    monkeypatch.setattr(h.orders, "place", _dying(h.orders.place, Fault(), when))
    assert sell(h) == 1
    assert outcome(h) == undisturbed


def _graph_files(home: Path) -> list[Path]:
    return sorted(home.glob("graph.db*"))


def test_losing_every_checkpoint_loses_nothing(fresh, undisturbed) -> None:
    """graph.db is a bookmark. The operator database alone is enough to finish the sale."""
    h = fresh()

    def lose() -> None:
        h.op.close()
        for file in _graph_files(h.settings.home):
            file.unlink()
        h.op = h._open()

    sell(h, between=lose)
    assert outcome(h) == undisturbed


def test_an_old_checkpoint_repeats_nothing(fresh, undisturbed, tmp_path) -> None:
    """The checkpoint says "waiting for the owner", but the offer was sent long ago."""
    h = fresh()
    old = tmp_path / "old"
    old.mkdir()
    seen = 0

    def swap() -> None:
        nonlocal seen
        seen += 1
        h.op.close()
        if seen == 3:  # the pilot offer waits for the owner
            for file in _graph_files(h.settings.home):
                shutil.copy(file, old)
        elif seen > 3:
            for file in _graph_files(h.settings.home):
                file.unlink()
            for file in old.iterdir():
                shutil.copy(file, h.settings.home)
        h.op = h._open()

    sell(h, between=swap)
    assert seen == 6
    assert outcome(h) == undisturbed
