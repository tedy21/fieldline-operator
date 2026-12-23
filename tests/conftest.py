"""Shared pytest fixtures. Nothing here opens a network connection."""

import copy
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.config import Settings
from fieldline_operator.messaging.inbox import IncomingEvent, Receipt
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Contact, TraceRow
from fieldline_operator.registry.catalog import KINDS, load_entries
from fieldline_operator.runtime import Operator

REPO_ROOT = Path(__file__).resolve().parent.parent
SESSION = "run-1"
OWNER = "owner-dev"
APPROVED = {"approval_status": "approved", "approved_by": OWNER, "approved_on": "2026-12-01"}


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
    """The real registry with test-only approvals and a test-only price. The committed files
    stay unapproved: only the owner may change that."""
    entries = copy.deepcopy(load_entries(REPO_ROOT / "registry"))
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
    return Settings(home=tmp_path / "home", registry_dir=registry_dir)


class Harness:
    """A running operator plus the few shortcuts the tests share."""

    def __init__(self, settings: Settings, clock: FakeClock, mail: Any, provider: Any) -> None:
        self.settings = settings
        self.clock = clock
        self.mail = mail
        self.provider = provider
        self.op = self._open()
        self.op.start_session(SESSION, {})

    def _open(self) -> Operator:
        op = Operator(self.settings, self.mail, self.provider, self.clock)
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


MakeHarness = Callable[..., Harness]


@pytest.fixture
def make_harness(settings: Settings, clock: FakeClock) -> Iterator[MakeHarness]:
    opened: list[Harness] = []

    def make(mail: Any = None, provider: Any = None, using: Settings | None = None) -> Harness:
        chosen = using or settings
        transport = mail or SandboxMail(chosen.home / "sandbox-mail.jsonl")
        opened.append(Harness(chosen, clock, transport, provider))
        return opened[-1]

    yield make
    for harness in opened:
        harness.op.close()


@pytest.fixture
def h(make_harness: MakeHarness) -> Harness:
    return make_harness()
