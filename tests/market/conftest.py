"""An operator that works in the mock market, driven the way Sim Hours drives it."""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from conftest import FakeClock
from fieldline_operator.config import Settings
from fieldline_operator.executor.runs import RunOrder
from fieldline_operator.market.book import Book
from fieldline_operator.runtime import Operator
from market_world import MarketWorld, practice, six_companies

RUN = "run-market"


class Market:
    def __init__(self, settings: Settings, clock: FakeClock, world: MarketWorld) -> None:
        self.settings = settings
        self.clock = clock
        self.world = world
        self.start = world.origin
        clock.time = world.origin
        self.op = self._open()
        self._count = 0

    def _open(self) -> Operator:
        op = Operator(self.settings, mail=None, clock=self.clock, market=self.world)  # type: ignore[arg-type]
        op.start()
        assert op.desk is not None
        op.desk._ledger._pause_s = 0.0  # the pauses between attempts are for a real network
        return op

    def restart(self) -> None:
        self.op.close()
        self.op = self._open()

    def begin(self) -> dict[str, Any]:
        order = RunOrder(
            run_id=RUN, client_name="Verified Delivery", brief="Sell.",
            goal={"text": "Book calls and pilots.", "measure": "Allowed end states."},
            virtual_now=self.start, world_expires_at=self.start + timedelta(days=60),
        )  # fmt: skip
        return self.op.open_run(order, "start")

    def event(self, kind: str, event_id: str, at_day: float, /, **payload: Any) -> dict[str, Any]:
        self._count += 1
        moment = self.start + timedelta(days=at_day)
        self.clock.time = max(self.clock.time, moment)
        return self.op.run_event(event_id, kind, moment, payload, f"{event_id}:{self._count}")

    def mail(
        self, event_id: str, day: float, lead: str, person: str, body: str, subject: str = "Hello"
    ) -> dict[str, Any]:
        return self.event(
            "mail.received", event_id, day,
            lead_id=lead, from_person=person, subject=subject, body=body,
        )  # fmt: skip

    def stop(self, day: float) -> dict[str, Any]:
        return self.op.stop_run("stop-1", "over", self.start + timedelta(days=day), "stop-1")

    def book(self) -> Book:
        assert self.op.desk is not None
        return self.op.desk._ledger.book(RUN)

    def stage(self, lead: str) -> str:
        return str(self.world.leads[lead]["stage"])

    def rules(self, tool: str, result: str = "denied") -> list[str | None]:
        from fieldline_operator.persistence import repositories as repo

        with self.op.db.read() as conn:
            return [
                t.rule_id for t in repo.list_traces(conn)
                if (t.component, t.action, t.result) == ("market", tool, result)
            ]  # fmt: skip


MakeMarket = Callable[..., Market]


@pytest.fixture
def make_market(settings: Settings, clock: FakeClock) -> Any:
    opened: list[Market] = []

    def make(world: Callable[[Any], MarketWorld], *, posts: bool = False) -> Market:
        opened.append(Market(replace(settings, public_posts=posts), clock, world(clock)))
        return opened[-1]

    yield make
    for one in opened:
        one.op.close()


@pytest.fixture
def rehearsal(make_market: MakeMarket) -> Market:
    """The recorded practice world, opened."""
    market = make_market(practice)
    assert market.begin() == {"accepted": True}
    return market


@pytest.fixture
def week(make_market: MakeMarket) -> Market:
    """Six invented companies, opened."""
    market = make_market(six_companies)
    assert market.begin() == {"accepted": True}
    return market
