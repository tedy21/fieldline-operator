"""The restriction log: who may not be written to, in a file that no backup replaces.

`operator.db` can be restored from an older copy, and would then forget an opt-out. So every
opt-out, hold, release, pause and incoming message is also written here: address hashes and event
ids, never words.
Entries are only added, and each one contains the hash of the one before.

The rules:
- Whoever writes holds the write lock of `operator.db`, so the two files cannot be seen half done.
- The log is written first. After a crash it can know more than the database, never less, and what
  it knows is added to the database: the stricter of the two counts.
- If it is missing, damaged, older than the database or not the same as its second copy, the reason
  is stored in the database, and the database lets nothing leave until the owner rebuilds the log.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from fieldline_operator.common import Clock, iso, new_id, sha256_json, sha256_text
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import ContactHold

FILE = "restrictions.db"
OPT_OUT, HOLD, RELEASE, MESSAGE = "opt_out", "hold", "release", "message"
PAUSE, RESUME, CONTACT = "pause", "resume", "contact"
NOT_OPENED = "the restriction log was not opened yet"
_BEFORE = "owner, before this database was restored"
_LOST_LOG = "the restriction log was lost: an opt-out may be missing"
_SCHEMA = """
CREATE TABLE log (id INTEGER PRIMARY KEY CHECK (id = 1), log_id TEXT NOT NULL) STRICT;
CREATE TABLE entries (
    seq          INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL CHECK (kind IN
        ('opt_out', 'hold', 'release', 'message', 'pause', 'resume', 'contact')),
    address_hash TEXT NOT NULL,
    ref          TEXT NOT NULL,
    at           TEXT NOT NULL,
    sha256       TEXT NOT NULL
) STRICT;
CREATE TRIGGER entries_no_update BEFORE UPDATE ON entries
BEGIN SELECT RAISE(ABORT, 'the restriction log is append-only'); END;
CREATE TRIGGER entries_no_delete BEFORE DELETE ON entries
BEGIN SELECT RAISE(ABORT, 'the restriction log is append-only'); END;
CREATE TRIGGER log_no_update BEFORE UPDATE ON log
BEGIN SELECT RAISE(ABORT, 'the restriction log is append-only'); END;
"""


class LogProblem(RuntimeError):
    """The log cannot be relied on. The text is ours and safe to show."""


@dataclass(frozen=True)
class Entry:
    seq: int
    kind: str
    address_hash: str
    ref: str
    at: str
    sha256: str


@dataclass(frozen=True)
class Log:
    log_id: str
    entries: tuple[Entry, ...]

    def head(self) -> tuple[int, str]:
        return (self.entries[-1].seq, self.entries[-1].sha256) if self.entries else (0, "")

    def starts_with(self, seq: int, sha256: str) -> bool:
        if seq == 0:
            return True
        return len(self.entries) >= seq and self.entries[seq - 1].sha256 == sha256


@dataclass(frozen=True)
class _State:
    log_id: str | None
    seq: int
    sha256: str
    has_copy: bool
    problem: str | None


def _contact_entry(address_hash: str, contact_id: str) -> tuple[str, str]:
    return address_hash, sha256_text(contact_id)


def _hold_ref(hold: ContactHold) -> str:
    return f"{hold.session_id}/{hold.source_event_id or ''}"


def _chain(log_id: str, seq: int, kind: str, address: str, ref: str, at: str, before: str) -> str:
    return sha256_json([log_id, seq, kind, address, ref, at, before])


@contextmanager
def _opened(path: Path, *, create: bool = False) -> Iterator[sqlite3.Connection]:
    mode = "rwc" if create else "rw"
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode={mode}", uri=True, isolation_level=None, timeout=10
    )
    try:
        conn.execute("PRAGMA synchronous = FULL")
        yield conn
    finally:
        conn.close()


def read(path: Path) -> Log:
    """The whole log, with every link of its chain checked."""
    if not path.exists():
        raise LogProblem("the restriction log is missing")
    try:
        with _opened(path) as conn:
            (log_id,) = conn.execute("SELECT log_id FROM log").fetchone()
            rows = conn.execute(
                "SELECT seq, kind, address_hash, ref, at, sha256 FROM entries ORDER BY seq"
            ).fetchall()
    except (sqlite3.Error, TypeError, OSError) as exc:
        raise LogProblem("the restriction log cannot be read") from exc
    entries, before = [], ""
    for number, row in enumerate(rows, start=1):
        entry = Entry(*row)
        body = (entry.kind, entry.address_hash, entry.ref, entry.at)
        if entry.seq != number or entry.sha256 != _chain(log_id, number, *body, before):
            raise LogProblem("the restriction log was changed or damaged")
        entries.append(entry)
        before = entry.sha256
    return Log(log_id, tuple(entries))


def _write(path: Path, entries: tuple[Entry, ...]) -> None:
    with _opened(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?)",
            [(e.seq, e.kind, e.address_hash, e.ref, e.at, e.sha256) for e in entries],
        )
        conn.execute("COMMIT")


def _create(path: Path, log_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise LogProblem("another restriction log is in the way")
    with _opened(path, create=True) as conn:
        conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
        conn.execute("INSERT INTO log VALUES (1, ?)", (log_id,))
        conn.execute("COMMIT")


class RestrictionLog:
    """Every method needs a write transaction of `operator.db`."""

    def __init__(self, path: Path, copy: Path | None, clock: Clock) -> None:
        self._path = path
        self._copy = copy
        self._clock = clock

    # ------------------------------------------------------------ reading

    @staticmethod
    def _state(conn: sqlite3.Connection) -> _State:
        row = conn.execute("SELECT * FROM restriction_log WHERE id = 1").fetchone()
        return _State(
            row["log_id"], row["seq"], row["sha256"], bool(row["has_copy"]), row["problem"]
        )

    @staticmethod
    def problem(conn: sqlite3.Connection) -> str | None:
        row = conn.execute("SELECT problem FROM restriction_log WHERE id = 1").fetchone()
        return str(row[0]) if row[0] is not None else None

    def open(self, conn: sqlite3.Connection) -> str | None:
        """Take up the log at the start of a process. Returns what is wrong with it, if anything."""
        state = self._state(conn)
        if state.problem not in (None, NOT_OPENED):
            return state.problem
        if state.log_id is None and not self._exists():
            if self._knows_people(conn):
                # An older version, or an old backup without its log: nobody can tell which.
                return self._fail(conn, "this database has no restriction log")
            log_id = new_id("log")
            _create(self._path, log_id)
            conn.execute("UPDATE restriction_log SET log_id = ?, problem = NULL", (log_id,))
        elif state.problem:
            conn.execute("UPDATE restriction_log SET problem = NULL")
        return self.check(conn)

    def _exists(self) -> bool:
        return self._path.exists() or (self._copy is not None and self._copy.exists())

    @staticmethod
    def _knows_people(conn: sqlite3.Connection) -> bool:
        sql = "SELECT EXISTS (SELECT 1 FROM contacts) OR EXISTS (SELECT 1 FROM opt_outs)"
        return bool(conn.execute(sql).fetchone()[0])

    def check(self, conn: sqlite3.Connection) -> str | None:
        """Read the log, add what the database does not know yet, or say why it cannot be used."""
        if problem := self.problem(conn):
            return problem
        try:
            self._follow(conn, self._agreed(conn))
        except LogProblem as exc:
            return self._fail(conn, str(exc))
        except (sqlite3.Error, OSError):
            return self._fail(conn, "the restriction log cannot be written")
        return None

    def _agreed(self, conn: sqlite3.Connection) -> Log:
        """The log, once its two copies say the same. One that is only behind is completed."""
        state, log = self._state(conn), read(self._path)
        if self._copy is None:
            return log
        if not self._copy.exists():
            if state.has_copy:
                raise LogProblem("the second copy of the restriction log is missing")
            _create(self._copy, log.log_id)
        copy = read(self._copy)
        short, long = sorted((log, copy), key=lambda one: len(one.entries))
        if log.log_id != copy.log_id or not long.starts_with(*short.head()):
            raise LogProblem("the two copies of the restriction log do not agree")
        if len(short.entries) < len(long.entries):
            behind = self._path if short is log else self._copy
            _write(behind, long.entries[len(short.entries) :])
        if not state.has_copy:
            conn.execute("UPDATE restriction_log SET has_copy = 1")
        return long

    def _follow(self, conn: sqlite3.Connection, log: Log) -> None:
        state = self._state(conn)
        if state.log_id is None:
            self._require_same_database(conn, log)
        elif state.log_id != log.log_id:
            raise LogProblem("this is the restriction log of another database")
        if not log.starts_with(state.seq, state.sha256):
            raise LogProblem("the restriction log is older than the database")
        for entry in log.entries[state.seq :]:
            self._apply(conn, entry)
        seq, sha = log.head()
        conn.execute(
            "UPDATE restriction_log SET log_id = ?, seq = ?, sha256 = ?", (log.log_id, seq, sha)
        )

    @staticmethod
    def _require_same_database(conn: sqlite3.Connection, log: Log) -> None:
        """A database from before version 11 does not know the id of its log. The random ids of its
        contacts show if the log was made from it, and every restriction it knows must be there."""
        if not log.entries and not RestrictionLog._knows_people(conn):
            return  # made a moment ago, by a start that was cut off
        contacts = {_contact_entry(*one) for one in repo.contact_ids(conn)}
        logged = {(e.address_hash, e.ref) for e in log.entries if e.kind == CONTACT}
        if not contacts or not contacts <= logged:
            raise LogProblem("nothing shows that this restriction log belongs to this database")
        opted_out = {e.address_hash for e in log.entries if e.kind == OPT_OUT}
        held = {(e.address_hash, e.ref) for e in log.entries if e.kind == HOLD}
        holds = {(h.address_hash, _hold_ref(h)) for h in repo.open_holds(conn)}
        if not set(repo.opted_out_addresses(conn)) <= opted_out or not holds <= held:
            raise LogProblem("the restriction log lacks a restriction of this database")

    def _apply(self, conn: sqlite3.Connection, entry: Entry) -> None:
        """One entry that the database has not seen. The result is never less strict."""
        address, now = entry.address_hash, iso(self._clock.now())
        if entry.kind == OPT_OUT:
            source = entry.ref.partition("/")[2] or None
            repo.insert_opt_out(
                conn, address_hash=address, event_id=source, reason="restriction log", at=entry.at
            )
            repo.close_hold(conn, address, state="opted_out", by="system", at=now)
            self._cancel_waiting(conn, address, "opted out", now)
        elif entry.kind == RELEASE:
            # Lifts only what the log itself brought. A hold in the database waits for the owner.
            repo.lift_blocks(conn, address, by=_BEFORE)
        elif entry.kind == PAUSE:
            session_id, _, event_id = entry.ref.partition("/")
            reason = "a message came, and nobody could tell from whom"
            repo.insert_pause(conn, entry.ref, session_id, event_id, reason, entry.at)
        elif entry.kind == RESUME:
            repo.lift_pause(conn, entry.ref, by=_BEFORE, at=now)
        elif entry.kind != CONTACT:
            session_id, _, event_id = entry.ref.partition("/")
            if entry.kind == MESSAGE:
                if repo.get_event(conn, session_id, event_id):
                    return
                reason = "a message arrived that this database does not have: look in your mailbox"
            else:
                if repo.hold_exists(conn, address, session_id, event_id):
                    return
                reason = "was on hold in the restriction log"
            repo.insert_block(conn, address, f"{entry.kind}:{entry.ref}", reason, entry.at)
            self._cancel_waiting(conn, address, "contact on hold", now)

    @staticmethod
    def _cancel_waiting(conn: sqlite3.Connection, address: str, reason: str, at: str) -> None:
        for item in repo.open_outbox_for(conn, address):
            repo.set_outbox_state(conn, item.outbox_id, "cancelled", at=at, reason=reason)
            approval = repo.approval_for(conn, "outbox", item.outbox_id)
            if approval and approval.state == "pending":
                repo.decide_approval(
                    conn, approval.approval_id, state="cancelled", by="system", at=at
                )

    # ------------------------------------------------------------ writing

    def record(self, conn: sqlite3.Connection, kind: str, address_hash: str, ref: str) -> None:
        self._record_all(conn, [(kind, address_hash, ref)])

    def _record_all(self, conn: sqlite3.Connection, new: list[tuple[str, str, str]]) -> None:
        """Add entries, before the transaction of the caller commits.

        A log that cannot be written never loses the restriction itself: that is in the database,
        and the problem that is stored with it stops every send."""
        if self.check(conn):
            return
        state = self._state(conn)
        log_id, seq, sha, at = state.log_id or "", state.seq, state.sha256, iso(self._clock.now())
        entries = []
        for body in new:
            seq += 1
            sha = _chain(log_id, seq, *body, at, sha)
            entries.append(Entry(seq, *body, at, sha))
        try:
            _write(self._path, tuple(entries))
            if self._copy is not None:
                _write(self._copy, tuple(entries))
        except (sqlite3.Error, OSError):
            self._fail(conn, "the restriction log cannot be written")
            return
        conn.execute("UPDATE restriction_log SET seq = ?, sha256 = ?", (seq, sha))

    @staticmethod
    def _known(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
        """Everything a new log has to know about this database."""
        contacts = [(CONTACT, *_contact_entry(*one)) for one in repo.contact_ids(conn)]
        opted_out = [(OPT_OUT, address, "database") for address in repo.opted_out_addresses(conn)]
        holds = [(HOLD, h.address_hash, _hold_ref(h)) for h in repo.open_holds(conn)]
        blocks = [(HOLD, b.address_hash, f"block/{b.ref}") for b in repo.open_blocks(conn)]
        pauses = [(PAUSE, "", p.ref) for p in repo.open_pauses(conn)]
        return contacts + opted_out + holds + blocks + pauses

    def _fail(self, conn: sqlite3.Connection, problem: str) -> str:
        conn.execute("UPDATE restriction_log SET problem = ?", (problem,))
        repo.insert_notification(
            conn,
            kind="restrictions.problem",
            subject_id="restriction-log",
            message=f"{problem}: nothing is sent until you run `fieldline rebuild-restrictions`",
            at=iso(self._clock.now()),
        )
        return problem

    # ------------------------------------------------------------ after a loss

    def rebuild(self, conn: sqlite3.Connection) -> bool:
        """Start a new log from everything that can still be read. Only the owner may ask for it.

        Returns True if nothing was lost. Otherwise everybody who has not opted out is blocked
        until the owner has answered for each of them. The old files are kept under another name.
        """
        state = self._state(conn)
        found = []
        for file in self._all_files():
            try:
                found.append(read(file))
            except LogProblem:
                continue
        complete = [
            log for log in found
            if state.log_id == log.log_id and log.starts_with(state.seq, state.sha256)
        ]  # fmt: skip
        # Two complete copies that went different ways each know something the other does not.
        agree = all(
            a.starts_with(*b.head()) or b.starts_with(*a.head()) for a in complete for b in complete
        )
        whole = bool(complete) and agree
        for log in complete if whole else found:
            new = log.entries[state.seq :] if log in complete else log.entries
            for entry in new:
                # What ends a restriction counts only in a complete log of this database.
                if whole or entry.kind not in (RELEASE, RESUME):
                    self._apply(conn, entry)
        now = iso(self._clock.now())
        if not whole:
            for address in repo.contact_addresses(conn):
                if not repo.is_opted_out(conn, address):
                    repo.insert_block(conn, address, f"rebuild:{now}", _LOST_LOG, now)
                    self._cancel_waiting(conn, address, "contact on hold", now)
        stamp = new_id("old")
        for path in (self._path, self._copy):
            if path is not None and path.exists():
                path.rename(path.with_name(f"{path.name}.{stamp}"))
        log_id = new_id("log")
        _create(self._path, log_id)
        conn.execute(
            "UPDATE restriction_log SET log_id = ?, seq = 0, sha256 = '', has_copy = 0, "
            "problem = NULL",
            (log_id,),
        )
        self._record_all(conn, self._known(conn))
        return whole

    def _all_files(self) -> list[Path]:
        """Also those that an earlier rebuild put aside: it may have been cut off."""
        paths = [p for p in (self._path, self._copy) if p is not None]
        return paths + [old for p in paths for old in sorted(p.parent.glob(f"{p.name}.old_*"))]
