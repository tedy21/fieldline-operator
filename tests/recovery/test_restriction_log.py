"""An opt-out outlives every backup, copy, crash and loss. If that is in doubt, nothing is sent."""

import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import OWNER

from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence import restrictions
from fieldline_operator.persistence.db import Database, packaged_migrations
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part

pytestmark = pytest.mark.recovery
BO, EVE = "bo@beta.sim.test", "eve@acme.sim.test"


@pytest.fixture(params=["one log", "two logs"])
def h(make_harness, settings, tmp_path, request) -> Any:
    copy = tmp_path / "elsewhere" / "restrictions.db" if request.param == "two logs" else None
    return make_harness(using=replace(settings, restrictions_copy=copy))


@pytest.fixture
def two(make_harness, settings, tmp_path) -> Any:
    return make_harness(using=replace(settings, restrictions_copy=tmp_path / "far" / "copy.db"))


@pytest.fixture
def one(make_harness, settings) -> Any:
    return make_harness()


def log(h: Any) -> Path:
    return Path(h.settings.home / "restrictions.db")


def queue(h: Any, address: str = "ana@acme.sim.test", intent: str = "x") -> str:
    contact = h.contact(address, None)
    request = OutboundRequest(
        ActionKind.SEND_MESSAGE, contact.contact_id, intent, (Part.claim("dh-c1"),)
    )
    return str(h.op.submit("run-1", request).outbox_id)


def try_everything(h: Any, tag: str, *addresses: str) -> None:
    """What waits, and something new, twice, with a restart in between."""
    for number in range(2):
        h.op.work()
        for address in addresses:
            h.op.outbox.dispatch(queue(h, address, f"{tag}-{number}"))
        h.op.outbox.dispatch_pending()
        h.restart()


def problem(h: Any) -> str | None:
    with h.op.db.read() as conn:
        return h.op.restrictions.problem(conn)


def swap_database(h: Any, source: Path) -> None:
    for name in ("operator.db", "operator.db-wal", "operator.db-shm"):
        (h.settings.home / name).unlink(missing_ok=True)
    shutil.copy(source, h.settings.home / "operator.db")


def restore(h: Any, source: Path) -> None:
    """As `fieldline restore` and then `fieldline resume`."""
    h.op.close()
    for name in ("operator.db", "operator.db-wal", "operator.db-shm"):
        (h.settings.home / name).unlink(missing_ok=True)
    h.op.kill.write_file()
    Database(source).backup(h.settings.home / "operator.db")
    h.op.after_restore()
    h.op.prepare()
    h.op = h._open()
    h.op.resume(by=OWNER, reason="test")


# ---------------------------------------------------------------- older copies of the database


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("text", ["Please opt me out", "Halt", "Thanks, all good."])
def test_an_older_database_does_not_forget(h, tmp_path, text: str, by_hand: bool) -> None:
    queue(h)
    backup = tmp_path / "old.db"
    h.op.db.backup(backup)
    h.deliver("later", text=text)
    if by_hand:
        h.op.close()
        swap_database(h, backup)
        h.op = h._open()
    else:
        restore(h, backup)
    assert problem(h) is None
    try_everything(h, "after", "ana@acme.sim.test")
    assert h.mail.sent() == []


def test_somebody_the_older_database_never_knew(h, tmp_path) -> None:
    backup = tmp_path / "old.db"
    h.op.db.backup(backup)
    h.deliver("later", from_address=BO, text="Please opt me out")
    restore(h, backup)
    try_everything(h, "after", BO)
    assert h.mail.sent() == []


def test_others_can_still_be_written_to(h, tmp_path) -> None:
    backup = tmp_path / "old.db"
    h.op.db.backup(backup)
    h.deliver("later", from_address=BO, text="Please opt me out")
    restore(h, backup)
    h.op.outbox.dispatch(queue(h, EVE))
    assert len(h.mail.sent()) == 1


def test_a_lost_message_waits_until_it_is_read_or_delivered_again(one, tmp_path) -> None:
    h = one
    backup = tmp_path / "old.db"
    queue(h, intent="before")
    h.op.db.backup(backup)
    h.deliver("later", text="Thanks, all good.")
    restore(h, backup)
    who = h.contact().contact_id
    h.op.outbox.dispatch(queue(h, intent="a"))
    assert h.mail.sent() == []
    with pytest.raises(ApprovalError):
        h.op.review_hold(who, opt_out=False, by=OWNER, seen=None)
    assert h.op.review_hold(who, opt_out=False, by=OWNER, seen=h.op.hold_code(who))
    h.op.outbox.dispatch(queue(h, intent="b"))
    assert len(h.mail.sent()) == 1


def test_an_address_that_only_the_log_knows_can_be_reviewed(one, tmp_path) -> None:
    h = one
    backup = tmp_path / "old.db"
    h.op.db.backup(backup)
    h.deliver("later", from_address=BO, text="Halt")
    restore(h, backup)
    with h.op.db.read() as conn:
        [digest] = {b.address_hash for b in repo.open_blocks(conn)}
    with pytest.raises(ApprovalError):
        h.op.review_hold(digest, opt_out=False, by="agent", seen=h.op.hold_code(digest))
    assert h.op.review_hold(digest, opt_out=True, by=OWNER)
    try_everything(h, "after", BO)
    assert h.mail.sent() == []


# ---------------------------------------------------------------- a log that cannot be trusted


def _sql(path: Path, *statements: str) -> None:
    conn = sqlite3.connect(path)
    for name in ("entries_no_update", "entries_no_delete", "log_no_update"):
        conn.execute(f"DROP TRIGGER {name}")
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()


def _other(path: Path) -> None:
    path.unlink()
    restrictions._create(path, "log_of_another_database")


DAMAGE: dict[str, Callable[[Path], None]] = {
    "missing": lambda p: p.unlink(),
    "empty": lambda p: p.write_bytes(b""),
    "garbage": lambda p: p.write_bytes(b"not a database" * 100),
    "cut": lambda p: p.write_bytes(p.read_bytes()[:5000]),
    "edited": lambda p: _sql(p, "UPDATE entries SET kind = 'release' WHERE seq = 1"),
    "entry removed": lambda p: _sql(p, "DELETE FROM entries WHERE seq = 1"),
    "older": lambda p: _sql(p, "DELETE FROM entries WHERE seq = (SELECT MAX(seq) FROM entries)"),
    "of another database": _other,
}


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("while_running", [True, False])
def test_a_damaged_log_stops_every_mail(one, damage: str, while_running: bool) -> None:
    h = one
    h.deliver("e1", from_address=BO, text="Please opt me out")
    ready = queue(h, EVE)
    if while_running:
        DAMAGE[damage](log(h))
    else:
        h.op.close()
        DAMAGE[damage](log(h))
        h.op = h._open()
    assert h.op.outbox.dispatch(ready) == "approved"
    assert problem(h)
    try_everything(h, "again", BO, EVE)
    assert h.mail.sent() == []
    assert problem(h)  # it does not heal by itself

    with pytest.raises(ApprovalError):
        h.op.rebuild_restrictions(by="agent")
    assert problem(h)
    assert h.op.rebuild_restrictions(by=OWNER) is False
    assert problem(h) is None
    try_everything(h, "rebuilt", BO, EVE)
    assert h.mail.sent() == []  # everybody waits for the owner
    who = h.contact(EVE, None).contact_id
    assert h.op.review_hold(who, opt_out=False, by=OWNER, seen=h.op.hold_code(who))
    h.op.outbox.dispatch(queue(h, EVE, "cleared"))
    h.op.outbox.dispatch(queue(h, BO, "cleared"))
    assert len(h.mail.sent()) == 1


def test_a_database_without_its_log_sends_nothing(h, make_harness, settings, tmp_path) -> None:
    """Copied to another folder: the log stayed behind."""
    h.deliver("e1", from_address=BO, text="Please opt me out")
    queue(h, EVE)
    copied = tmp_path / "copied.db"
    h.op.db.backup(copied)
    home = tmp_path / "new-home"
    home.mkdir()
    shutil.copy(copied, home / "operator.db")
    new = make_harness(using=replace(settings, home=home))
    assert problem(new)
    try_everything(new, "new", BO, EVE)
    assert new.mail.sent() == []


# ---------------------------------------------------------------- the second copy


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("which", ["first", "second"])
def test_with_a_copy_nothing_is_lost_and_nothing_is_guessed(two, damage: str, which: str) -> None:
    h = two
    h.deliver("e1", from_address=BO, text="Please opt me out")
    ready = queue(h, EVE)
    DAMAGE[damage](log(h) if which == "first" else h.settings.restrictions_copy)
    state = h.op.outbox.dispatch(ready)
    if damage == "older":  # a write that was cut off: the other one completes it
        assert (state, problem(h)) == ("sent", None)
        return
    assert state == "approved"
    assert problem(h)
    assert h.op.rebuild_restrictions(by=OWNER) is True  # the good one knew everything
    h.op.outbox.dispatch(ready)
    h.op.outbox.dispatch(queue(h, BO, "again"))
    assert len(h.mail.sent()) == 1


def test_copies_that_went_different_ways_are_a_problem(two) -> None:
    h = two
    ready = queue(h, EVE)
    for path, address in ((log(h), "a"), (h.settings.restrictions_copy, "b")):
        found = restrictions.read(path)
        seq, before = len(found.entries) + 1, found.head()[1]
        body = ("opt_out", address, "r", "now")
        sha = restrictions._chain(found.log_id, seq, *body, before)
        restrictions._write(path, (restrictions.Entry(seq, *body, sha),))
    assert h.op.outbox.dispatch(ready) == "approved"
    assert "do not agree" in str(problem(h))
    h.op.rebuild_restrictions(by=OWNER)
    with h.op.db.read() as conn:
        assert repo.is_opted_out(conn, "a")
        assert repo.is_opted_out(conn, "b")


# ---------------------------------------------------------------- writing it


def test_a_log_that_cannot_be_written_does_not_lose_the_opt_out(h, monkeypatch) -> None:
    ready = queue(h, EVE)

    def full(*_: Any) -> None:
        raise sqlite3.OperationalError

    with monkeypatch.context() as patch:
        patch.setattr(restrictions, "_write", full)
        h.deliver("e1", from_address=BO, text="Please opt me out")
    with h.op.db.read() as conn:
        assert repo.is_opted_out(conn, h.contact(BO, None).address_hash)
    assert h.op.outbox.dispatch(ready) == "approved"
    assert problem(h)


def test_the_log_holds_no_words_and_no_address(h) -> None:
    h.deliver("e1", from_address=BO, text="Please opt me out, says Zanzibar")
    h.deliver("e2", from_address=EVE, text="Halt Zanzibar")
    data = log(h).read_bytes()
    for word in (b"Zanzibar", b"beta.sim", b"eve@", b"opt me"):
        assert word not in data


class Crash(BaseException):
    pass


class Power:
    """Fails at the n-th COMMIT, before or after it took effect. Nothing is written afterwards."""

    def __init__(self) -> None:
        self.at, self.after, self.count, self.dead = 0, False, 0, False

    def connect(self, real: Callable[..., Any]) -> Callable[..., Any]:
        power = self

        class Connection(sqlite3.Connection):
            def execute(self, sql: str, *args: Any) -> Any:
                if sql != "COMMIT" or not power.at:
                    return super().execute(sql, *args)
                power.count += 1
                if power.dead or (power.count == power.at and not power.after):
                    power.dead = True
                    raise Crash
                done = super().execute(sql, *args)
                if power.count == power.at:
                    power.dead = True
                    raise Crash
                return done

        return lambda *args, **kwargs: real(*args, **{"factory": Connection, **kwargs})


@pytest.mark.parametrize("after", [False, True])
def test_a_crash_at_every_write_loses_no_opt_out(
    make_harness, settings, tmp_path, monkeypatch, after: bool
) -> None:
    power = Power()
    monkeypatch.setattr(sqlite3, "connect", power.connect(sqlite3.connect))
    for step in range(1, 100):
        home = tmp_path / f"{after}-{step}"
        h = make_harness(using=replace(
            settings, home=home, restrictions_copy=home / "far" / "copy.db"))  # fmt: skip
        ready = queue(h)
        power.at, power.after, power.count, power.dead = step, after, 0, False
        try:
            h.deliver("stop", text="Please opt me out")
            crashed = False
        except Crash:
            crashed = True
        power.at, power.dead = 0, False
        h.restart()
        with h.op.db.read() as conn:
            stored = repo.get_event(conn, "run-1", "stop") is not None
        digest = h.contact().address_hash
        logged = any(e.address_hash == digest for e in restrictions.read(log(h)).entries)
        if stored or logged:
            h.op.outbox.dispatch(ready)
            assert h.mail.sent() == [], f"step {step}"
        h.deliver("stop", text="Please opt me out")  # nobody got an answer, so it comes again
        h.op.outbox.dispatch(ready)
        with h.op.db.read() as conn:
            assert repo.is_opted_out(conn, digest), f"step {step}"
        assert problem(h) is None
        assert h.mail.sent() == [], f"step {step}"
        if not crashed:
            assert step > 5
            return
    pytest.fail("it never finished")


@pytest.mark.parametrize("after", [False, True])
def test_a_crash_at_every_write_of_a_send_sends_once(
    make_harness, settings, tmp_path, monkeypatch, after: bool
) -> None:
    power = Power()
    monkeypatch.setattr(sqlite3, "connect", power.connect(sqlite3.connect))
    for step in range(1, 100):
        h = make_harness(using=replace(settings, home=tmp_path / f"{after}-{step}"))
        ready = queue(h)
        power.at, power.after, power.count, power.dead = step, after, 0, False
        try:
            h.op.outbox.dispatch(ready)
            crashed = False
        except Crash:
            crashed = True
        power.at, power.dead = 0, False
        h.restart()
        h.op.outbox.dispatch_pending()
        h.op.outbox.dispatch_pending()
        assert (h.outbox_state(ready), len(h.mail.sent())) == ("sent", 1), f"step {step}"
        if not crashed:
            assert step > 3
            return
    pytest.fail("it never finished")


# ---------------------------------------------------------------- upgrading


def test_an_upgrade_with_people_waits_for_the_owner(settings, clock, tmp_path) -> None:
    """Before version 11 there was no log, so nobody can say that this database is the newest."""
    from tests.conftest import Harness

    from fieldline_operator.adapters.sandbox.mail import SandboxMail

    old = Database(settings.home / "operator.db")
    old.migrate([m for m in packaged_migrations() if m.version <= 10])
    with old.transaction() as conn:
        for number, address in enumerate((BO, EVE)):
            from fieldline_operator.messaging.contacts import address_hash

            conn.execute(
                "INSERT INTO contacts (contact_id, address, address_hash, name, created_at) "
                "VALUES (?, ?, ?, NULL, 'then')", (f"con_{number}", address, address_hash(address)),
            )  # fmt: skip
        conn.execute("INSERT INTO opt_outs VALUES (?, NULL, 'r', 'then')", (address_hash(BO),))
    h = Harness(settings, clock, SandboxMail(settings.home / "mail.jsonl"), None)
    try:
        assert problem(h) == "this database has no restriction log"
        try_everything(h, "new", BO, EVE)
        assert h.mail.sent() == []
        h.op.rebuild_restrictions(by=OWNER)
        who = h.contact(EVE, None).contact_id
        assert h.op.review_hold(who, opt_out=False, by=OWNER, seen=h.op.hold_code(who))
        try_everything(h, "newer", BO, EVE)
        assert len(h.mail.sent()) == 2  # both to the one who was cleared
    finally:
        h.op.close()
