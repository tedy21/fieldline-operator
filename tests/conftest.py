"""Shared pytest fixtures. Nothing here opens a network connection."""

import copy
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from fieldline_evals.market import simulated_registry
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.config import Settings
from fieldline_operator.messaging.inbox import IncomingEvent, Receipt
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import workflow
from fieldline_operator.persistence.records import Contact, TraceRow
from fieldline_operator.persistence.workflow import Prospect, Scheduled, Task
from fieldline_operator.registry.catalog import KINDS, load_entries
from fieldline_operator.runtime import Operator

REPO_ROOT = Path(__file__).resolve().parent.parent
SESSION = "run-1"
OWNER = "owner-dev"
APPROVED = {"approval_status": "approved", "approved_by": OWNER, "approved_on": "2026-12-01"}


def undecided() -> dict[str, dict[str, Any]]:
    """The committed registry as if the owner had decided nothing, so that a real approval or price
    does not change what the tests mean. test_committed_registry_... looks at the real one."""
    entries = copy.deepcopy(load_entries(REPO_ROOT / "registry"))
    nobody = {"approved_by": None, "approved_on": None}
    for kind in ("claim", "product", "template"):
        for entry in entries[kind].values():
            entry.update(nobody, approval_status="pending")
    for price in entries["price"].values():
        price.update(
            nobody, approval_status="unknown", amount=None, currency=None, effective_date=None
        )
    entries["rule"]["R01"]["params"]["allowed_recipient_suffixes"] = [".sim.test"]
    return entries


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


class FakeClock:
    def __init__(self) -> None:
        self.time = datetime(2026, 12, 25, 6, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.time

    def advance(self, **kwargs: float) -> None:
        self.time += timedelta(**kwargs)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def registry_dir(tmp_path: Path) -> Path:
    """The registry with test-only approvals and a test-only price. The committed files are the
    owner's: nothing here changes them."""
    entries = undecided()
    for claim_id in ("dh-c1", "dh-c4"):
        entries["claim"][claim_id].update(APPROVED)
    entries["template"]["reply-acknowledgement"].update(APPROVED)
    entries["price"]["dh-pilot"].update(
        APPROVED, amount="100.00", currency="EUR", effective_date="2026-12-01"
    )
    target = tmp_path / "registry"
    for kind, folder in KINDS.items():
        (target / folder).mkdir(parents=True)
        (target / folder / "all.yaml").write_text(yaml.safe_dump(list(entries[kind].values())))
    (target / "schemas").symlink_to(REPO_ROOT / "registry" / "schemas")
    return target


@pytest.fixture
def settings(tmp_path: Path, registry_dir: Path) -> Settings:
    return Settings(home=tmp_path / "home", registry_dir=registry_dir, reply_review="unclear_only")


class Harness:
    """A running operator plus the few shortcuts the tests share."""

    def __init__(
        self,
        settings: Settings,
        clock: FakeClock,
        mail: Any,
        provider: Any,
        brain: Any = None,
        orders: Any = None,
    ) -> None:
        self.brain = brain
        self.settings = settings
        self.clock = clock
        self.mail = mail
        self.provider = provider
        self.orders = orders
        self.op = self._open()
        self.op.start_session(SESSION, {})

    def _open(self) -> Operator:
        op = Operator(
            self.settings,
            self.mail,
            self.provider,
            self.clock,
            orders=self.orders,
            brain=self.brain,
        )
        self.recovered = op.start()
        return op

    def restart(self) -> None:
        self.op.close()
        self.op = self._open()

    def contact(self, address: str = "ana@acme.sim.test", name: str | None = "Ana") -> Contact:
        with self.op.db.transaction() as conn:
            return self.op.contacts.ensure(conn, address, name)

    def deliver(self, event_id: str, type_: str = "message.received", **payload: Any) -> Receipt:
        payload.setdefault("from_address", "ana@acme.sim.test")
        return self.op.deliver(IncomingEvent(SESSION, event_id, type_, payload))

    def traces(self, action: str | None = None) -> list[TraceRow]:
        with self.op.db.read() as conn:
            return [t for t in repo.list_traces(conn) if action in (None, t.action)]

    def outbox_state(self, outbox_id: str) -> str:
        with self.op.db.read() as conn:
            item = repo.get_outbox(conn, outbox_id)
        assert item is not None
        return item.state

    def write(self, event_id: str, text: str, address: str = "ana@acme.sim.test") -> None:
        """The prospect writes, and the operator does what it can."""
        self.deliver(event_id, from_address=address, text=text)
        self.op.work()

    def approve_all(self, *, grant: bool = True) -> int:
        """The owner decides everything that waits, and the operator carries on."""
        with self.op.db.read() as conn:
            waiting = [a for a in repo.pending_approvals(conn) if a.subject_kind == "outbox"]
        for approval in waiting:
            self.op.decide(approval.approval_id, grant=grant, by=OWNER)
        self.op.work()
        return len(waiting)

    def prospect(self, address: str = "ana@acme.sim.test") -> Prospect:
        contact = self.contact(address, None)
        with self.op.db.read() as conn:
            found = workflow.find_prospect(conn, SESSION, contact.contact_id)
        assert found is not None
        return found

    def tasks(self, address: str = "ana@acme.sim.test") -> list[Task]:
        prospect = self.prospect(address)
        with self.op.db.read() as conn:
            return workflow.list_tasks(conn, prospect.prospect_id)

    def schedule(self, address: str = "ana@acme.sim.test") -> list[Scheduled]:
        prospect = self.prospect(address)
        with self.op.db.read() as conn:
            return workflow.list_schedule(conn, prospect.prospect_id)

    def notes(self) -> list[str]:
        with self.op.db.read() as conn:
            return [message for _, _, message in repo.list_notifications(conn)]


MakeHarness = Callable[..., Harness]


@pytest.fixture
def sales_settings(tmp_path: Path, clock: FakeClock) -> Settings:
    """Every template and product is approved here, with fictional prices, as in the market.
    Those prices start in January 2027, so the clock does too."""
    clock.time = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)
    registry = simulated_registry(REPO_ROOT / "registry", tmp_path / "sales-registry")
    return Settings(home=tmp_path / "home", registry_dir=registry, reply_review="unclear_only")


@pytest.fixture
def sales(make_harness: MakeHarness, sales_settings: Settings) -> Harness:
    """An operator with the real rules and a simulated order desk. No model: the gateway is off,
    as it is by default."""
    orders = SandboxOrders(sales_settings.home / "orders.jsonl")
    return make_harness(using=sales_settings, orders=orders)


@pytest.fixture
def make_harness(settings: Settings, clock: FakeClock) -> Iterator[MakeHarness]:
    opened: list[Harness] = []

    def make(
        mail: Any = None,
        provider: Any = None,
        using: Settings | None = None,
        brain: Any = None,
        orders: Any = None,
    ) -> Harness:
        chosen = using or settings
        transport = mail or SandboxMail(chosen.home / "sandbox-mail.jsonl")
        opened.append(Harness(chosen, clock, transport, provider, brain, orders))
        return opened[-1]

    yield make
    for harness in opened:
        harness.op.close()


@pytest.fixture
def h(make_harness: MakeHarness) -> Harness:
    return make_harness()
