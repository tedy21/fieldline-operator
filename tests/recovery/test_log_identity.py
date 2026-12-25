"""A log counts only for the database that it was made from, and a pause outlives every restore."""

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import OWNER, Harness
from tests.recovery.test_restriction_log import (
    BO,
    EVE,
    Power,
    problem,
    queue,
    restore,
    swap_database,
    try_everything,
)
from tests.recovery.test_restriction_log import Crash as PowerCut

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.messaging.contacts import address_hash
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import restrictions
from fieldline_operator.persistence.db import Database, packaged_migrations

pytestmark = pytest.mark.recovery
UNSHOWN = "nothing shows that this restriction log belongs to this database"


def old_database(path: Path, name: str, *addresses: str, version: int = 10) -> Database:
    """As an older version left it: without a word about any log."""
    db = Database(path)
    db.migrate([m for m in packaged_migrations() if m.version <= version])
    with db.transaction() as conn:
        for address in addresses:
            row = (f"{name}-{address}", address, address_hash(address))
            conn.execute(
                "INSERT INTO contacts (contact_id, address, address_hash, name, created_at) "
                "VALUES (?, ?, ?, NULL, 'then')", row,
            )  # fmt: skip
    return db


@pytest.fixture
def start(settings, clock) -> Any:
    opened = []

    def make() -> Harness:
        opened.append(Harness(settings, clock, SandboxMail(settings.home / "mail.jsonl"), None))
        return opened[-1]

    yield make
    for one in opened:
        one.op.close()


def clear(h: Any, address: str) -> None:
    who = h.contact(address, None).contact_id
    assert h.op.review_hold(who, opt_out=False, by=OWNER, seen=h.op.hold_code(who))


@pytest.mark.parametrize("version", [7, 9, 10])
def test_an_old_backup_and_the_log_made_from_it(settings, start, tmp_path, version: int) -> None:
    """The one pair that belongs together: the log knows all that this database knows, and more."""
    old_database(settings.home / "operator.db", "a", BO, EVE, version=version).backup(
        tmp_path / "old.db"
    )
    h = start()
    assert h.op.rebuild_restrictions(by=OWNER) is False
    clear(h, EVE)
    h.deliver("x", from_address=BO, text="Please opt me out")
    restore(h, tmp_path / "old.db")
    h.op.start_session("run-1", {})
    assert problem(h) is None
    h.op.outbox.dispatch(queue(h, EVE))
    h.op.outbox.dispatch(queue(h, BO))
    assert [m["recipient"] for m in h.mail.sent()] == [EVE]


def _log_of(home: Path, clock: Any, settings: Any, name: str, *addresses: str) -> Path:
    from dataclasses import replace

    old_database(home / "operator.db", name, *addresses)
    other = Harness(replace(settings, home=home), clock, SandboxMail(home / "mail.jsonl"), None)
    other.op.rebuild_restrictions(by=OWNER)
    for address in addresses:
        clear(other, address)
    other.op.close()
    return home / "restrictions.db"


@pytest.mark.parametrize("people", [(BO, EVE), (EVE,), (BO, EVE, "more@acme.sim.test"), ()])
def test_the_log_of_another_database(settings, clock, start, tmp_path, people: Any) -> None:
    """Also if it names the very same people, all of them cleared."""
    log = _log_of(tmp_path / "other", clock, settings, "b", *people)
    old_database(settings.home / "operator.db", "a", BO, EVE)
    shutil.copy(log, settings.home / "restrictions.db")
    h = start()
    assert problem(h) == UNSHOWN
    try_everything(h, "x", BO, EVE)
    assert h.mail.sent() == []
    assert h.op.rebuild_restrictions(by=OWNER) is False
    try_everything(h, "y", BO, EVE)
    assert h.mail.sent() == []


def test_an_empty_log_beside_an_old_database(settings, start) -> None:
    old_database(settings.home / "operator.db", "a", BO)
    restrictions._create(settings.home / "restrictions.db", "log_new")
    h = start()
    assert problem(h) == UNSHOWN
    try_everything(h, "x", BO)
    assert h.mail.sent() == []


@pytest.mark.parametrize("what", ["contact", "opt-out", "hold"])
def test_the_log_lacks_what_the_old_database_knows(
    settings, clock, start, tmp_path, what: str
) -> None:
    """The old database went on with the old program after its log was made."""
    source = tmp_path / "first"
    _log_of(source, clock, settings, "a", BO, EVE)
    old = old_database(settings.home / "operator.db", "a", BO, EVE)
    with old.transaction() as conn:
        digest = address_hash(BO)
        if what == "contact":
            conn.execute(
                "INSERT INTO contacts (contact_id, address, address_hash, name, created_at) "
                "VALUES ('a-new', 'new@acme.sim.test', 'h', NULL, 'then')"
            )
        elif what == "opt-out":
            conn.execute("INSERT INTO opt_outs VALUES (?, NULL, 'r', 'then')", (digest,))
        else:
            conn.execute("INSERT INTO sessions (session_id, started_at) VALUES ('run-0', 'then')")
            conn.execute(
                "INSERT INTO contact_holds (address_hash, contact_id, session_id, source_event_id, "
                "reason, created_at) VALUES (?, ?, 'run-0', 'e', 'r', 'then')", (digest, f"a-{BO}"),
            )  # fmt: skip
    shutil.copy(source / "restrictions.db", settings.home / "restrictions.db")
    h = start()
    assert problem(h) in (UNSHOWN, "the restriction log lacks a restriction of this database")
    try_everything(h, "x", BO, EVE)
    assert h.mail.sent() == []


def test_a_new_database_beside_a_log_that_knows_somebody(settings, start) -> None:
    """`operator.db` was lost. Starting again as if nobody had ever refused would be wrong."""
    h = start()
    h.deliver("x", from_address=BO, text="Please opt me out")
    h.op.close()
    for name in ("operator.db", "operator.db-wal", "operator.db-shm"):
        (settings.home / name).unlink(missing_ok=True)
    h.op = h._open()
    h.op.start_session("run-1", {})
    assert problem(h) == UNSHOWN
    try_everything(h, "x", BO, EVE)
    assert h.mail.sent() == []
    h.op.rebuild_restrictions(by=OWNER)
    with h.op.db.read() as conn:
        assert repo.is_opted_out(conn, address_hash(BO))


def test_databases_and_logs_of_two_homes_swapped(settings, clock, start, tmp_path) -> None:
    from dataclasses import replace

    h = start()
    h.deliver("x", from_address=BO, text="Please opt me out")
    other = Harness(
        replace(settings, home=tmp_path / "two"), clock, SandboxMail(tmp_path / "m"), None
    )
    other.deliver("y", from_address=EVE, text="Tell me more")
    other.op.close()
    h.op.close()
    swap_database(h, tmp_path / "two" / "operator.db")
    h.op = h._open()
    assert problem(h) == "this is the restriction log of another database"
    try_everything(h, "x", BO, EVE)
    assert h.mail.sent() == []


@pytest.mark.parametrize("after", [False, True])
def test_a_rebuild_that_was_cut_off_loses_nothing(
    settings, clock, monkeypatch, tmp_path, after: bool
) -> None:
    """The log knows an opt-out that the database forgot. The power goes at every write of the
    rebuild, also right after the old log was put aside."""
    from dataclasses import replace

    power = Power()
    monkeypatch.setattr(sqlite3, "connect", power.connect(sqlite3.connect))
    put_aside = 0
    for step in range(1, 60):
        home = tmp_path / str(step)
        h = Harness(replace(settings, home=home), clock, SandboxMail(home / "mail"), None)
        h.op.db.backup(tmp_path / f"{step}.db")
        h.deliver("x", from_address=BO, text="Please opt me out")
        h.op.close()
        with sqlite3.connect(tmp_path / f"{step}.db") as conn:
            conn.execute("UPDATE restriction_log SET problem = 'x'")
        conn.close()
        swap_database(h, tmp_path / f"{step}.db")
        h.op = h._open()
        assert problem(h) == "x"
        power.at, power.after, power.count, power.dead = step, after, 0, False
        try:
            h.op.rebuild_restrictions(by=OWNER)
            crashed = False
        except PowerCut:
            crashed = True
        power.at, power.dead = 0, False
        h.restart()
        put_aside += crashed and problem(h) == "x" and bool(list(home.glob("*.old_*")))
        h.op.rebuild_restrictions(by=OWNER)
        assert problem(h) is None
        with h.op.db.read() as conn:
            assert repo.is_opted_out(conn, address_hash(BO)), f"step {step}"
        h.op.close()
        if not crashed:
            assert put_aside > 0  # the moment this test is about did come
            return
    pytest.fail("it never finished")


# ---------------------------------------------------------------- a pause


def pause(h: Any) -> Any:
    h.op.deliver(IncomingEvent("run-1", "odd", "mail.received", {"text": "Please opt me out"}))
    return open_pauses(h)[0]


def open_pauses(h: Any) -> list[Any]:
    with h.op.db.read() as conn:
        return repo.open_pauses(conn)


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_pause_outlives_an_older_database(settings, start, tmp_path, by_hand: bool) -> None:
    h = start()
    queue(h, EVE)
    h.op.db.backup(tmp_path / "old.db")
    before = pause(h)
    if by_hand:
        h.op.close()
        swap_database(h, tmp_path / "old.db")
        h.op = h._open()
    else:
        restore(h, tmp_path / "old.db")
    try_everything(h, "x", EVE)
    assert h.mail.sent() == []
    [after] = open_pauses(h)
    assert after.ref == before.ref
    assert h.op.resume_sending(after.ref, by=OWNER, seen=after.code())
    h.op.outbox.dispatch(queue(h, EVE, "free"))
    assert h.mail.sent()


def test_a_pause_that_the_owner_ended_stays_ended(settings, start, tmp_path) -> None:
    h = start()
    one = pause(h)
    h.op.db.backup(tmp_path / "old.db")
    h.op.resume_sending(one.ref, by=OWNER, seen=one.code())
    restore(h, tmp_path / "old.db")
    assert open_pauses(h) == []


def test_a_pause_outlives_a_new_log(settings, start, tmp_path) -> None:
    h = start()
    pause(h)
    (settings.home / "restrictions.db").unlink()
    h.op.outbox.dispatch(queue(h, EVE))
    h.op.rebuild_restrictions(by=OWNER)
    assert len(open_pauses(h)) == 1
    h.op.db.backup(tmp_path / "old.db")
    restore(h, tmp_path / "old.db")
    assert len(open_pauses(h)) == 1


@pytest.mark.parametrize("after", [False, True])
def test_a_crash_at_every_write_of_a_pause(settings, start, monkeypatch, after: bool) -> None:
    """Once the message is stored anywhere, so is the pause."""
    power = Power()
    monkeypatch.setattr(sqlite3, "connect", power.connect(sqlite3.connect))
    h = start()
    for step in range(1, 100):
        event = IncomingEvent("run-1", f"odd-{step}", "mail.received", {"text": "stop"})
        ready = queue(h, f"p{step}@acme.sim.test")
        power.at, power.after, power.count, power.dead = step, after, 0, False
        try:
            h.op.deliver(event)
            crashed = False
        except PowerCut:
            crashed = True
        power.at, power.dead = 0, False
        h.restart()
        with h.op.db.read() as conn:
            stored = repo.get_event(conn, "run-1", event.event_id) is not None
        if stored:
            assert len(open_pauses(h)) == 1, f"step {step}"
        h.op.deliver(event)
        assert h.op.outbox.dispatch(ready) == "approved", f"step {step}"
        [found] = open_pauses(h)
        assert h.op.resume_sending(found.ref, by=OWNER, seen=found.code())
        assert h.op.outbox.dispatch(ready) == "sent", f"step {step}"
        if not crashed:
            assert step > 3
            return
    pytest.fail("it never finished")


def test_a_log_that_is_not_ours_ends_no_pause(settings, clock, start, tmp_path) -> None:
    """Runs use the same names in every home, so a pause elsewhere can have the same reference."""
    from dataclasses import replace

    other = Harness(
        replace(settings, home=tmp_path / "two"), clock, SandboxMail(tmp_path / "m"), None
    )
    ended = pause(other)
    other.op.resume_sending(ended.ref, by=OWNER, seen=ended.code())
    other.op.close()
    h = start()
    assert pause(h).ref == ended.ref
    h.op.close()
    shutil.copy(tmp_path / "two" / "restrictions.db", settings.home / "restrictions.db")
    h.op = h._open()
    assert problem(h) == "this is the restriction log of another database"
    h.op.rebuild_restrictions(by=OWNER)
    assert [p.ref for p in open_pauses(h)] == [ended.ref]
    try_everything(h, "x", EVE)
    assert h.mail.sent() == []
