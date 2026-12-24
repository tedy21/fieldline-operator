"""`graph.db` against `operator.db`: whatever happens to the first, the second says what is true."""

import json
import shutil
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters import cli
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.runtime import AlreadyRunningError
from simhours import event_args, start_args, stop_args

pytestmark = pytest.mark.recovery

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
OWNER, BO = "owner-dev", "bo@beta.sim.test"
FACTS = ("outbox", "approvals", "tasks", "prospects", "inbox", "schedule", "traces", "pilots")


def facts(h: Any) -> dict[str, list[Any]]:
    with h.op.db.read() as conn:
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in FACTS}  # noqa: S608


def files(h: Any) -> list[Path]:
    return sorted(h.settings.home.glob("graph.db*"))


def with_graph_closed(h: Any, act: Any) -> None:
    """Change the file while the operator is off, as a crash or a person would."""
    h.op.close()
    act()
    h.op = h._open()


def on_graph(h: Any, *sql: str) -> None:
    def act() -> None:
        with sqlite3.connect(h.settings.home / "graph.db") as conn:
            for statement in sql:
                conn.execute(statement)
        conn.close()

    with_graph_closed(h, act)


@pytest.fixture
def offer(sales) -> Any:
    sales.write("e1", NEED)
    sales.write("e2", "Please describe the pilot.")
    assert sales.prospect().state == "AWAITING_APPROVAL"
    return sales


def finish(h: Any) -> None:
    """The sale has to end as if nothing had happened to the graph."""
    assert h.approve_all() == 1
    h.write("e3", "We accept the pilot on these terms.")
    assert h.approve_all() == 1
    assert h.prospect().state == "WON"
    assert len(h.orders.placed()) == 1
    bodies = [m["body"] for m in h.mail.sent()]
    assert len(bodies) == len(set(bodies)) == 2


# ---------------------------------------------------------------- damaged


def _garbage(h: Any) -> None:
    for file in files(h):
        file.unlink()
    (h.settings.home / "graph.db").write_bytes(b"this is not a database " * 500)


def _overwritten_pages(h: Any) -> None:
    """The header is fine, so it opens, but its content is gone."""
    path = h.settings.home / "graph.db"
    data = bytearray(path.read_bytes())
    data[4096:] = b"\xa5" * (len(data) - 4096)
    path.write_bytes(data)


def _cut_short(h: Any) -> None:
    path = h.settings.home / "graph.db"
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])


@pytest.mark.parametrize("damage", [_garbage, _overwritten_pages, _cut_short])
def test_a_damaged_file_is_put_aside_and_the_sale_goes_on(offer, damage: Any) -> None:
    before = facts(offer)
    with_graph_closed(offer, lambda: damage(offer))
    broken = (offer.settings.home / "graph.db").read_bytes()
    assert facts(offer)["outbox"] == before["outbox"]
    finish(offer)
    assert (offer.settings.home / "graph.db.damaged").read_bytes() == broken
    assert sum("lost its place" in note for note in offer.notes()) == 1


def test_an_empty_file_is_a_new_one(offer) -> None:
    def empty() -> None:
        for file in files(offer):
            file.unlink()
        (offer.settings.home / "graph.db").touch()

    with_graph_closed(offer, empty)
    finish(offer)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE checkpoints SET checkpoint = x'c1c1c1'",
        "UPDATE checkpoints SET type = 'pickle'",
        "UPDATE writes SET value = x'c1'",
        "DELETE FROM writes",
    ],
)
def test_unreadable_values_cost_the_place_and_not_the_sale(offer, sql: str) -> None:
    on_graph(offer, sql)
    finish(offer)


def test_one_unreadable_thread_does_not_stop_the_others(offer) -> None:
    on_graph(offer, "UPDATE checkpoints SET checkpoint = x'c1c1c1'")
    offer.deliver("b1", from_address=BO, text=NEED)
    offer.op.work()
    assert offer.prospect(BO).state == "SOLUTION_PROPOSED"
    finish_ana = offer.approve_all()
    assert finish_ana == 1
    assert offer.prospect().state == "PILOT_PROPOSED"


def test_the_place_of_another_thread_is_not_believed(offer) -> None:
    """Bo's checkpoints under the name of Ana's thread."""
    offer.write("b1", NEED, BO)
    with offer.op.db.read() as conn:
        ana, bo = (repo.get_event(conn, "run-1", e).trace_id for e in ("e2", "b1"))
    names = [f"run-1/{offer.prospect(a).prospect_id}/{t}" for a, t in
             (("ana@acme.sim.test", ana), (BO, bo))]  # fmt: skip
    on_graph(
        offer,
        f"DELETE FROM checkpoints WHERE thread_id = '{names[0]}'",  # noqa: S608
        f"DELETE FROM writes WHERE thread_id = '{names[0]}'",  # noqa: S608
        f"UPDATE checkpoints SET thread_id = '{names[0]}' WHERE thread_id = '{names[1]}'",  # noqa: S608
    )
    sent = len(offer.mail.sent())
    offer.approve_all()
    assert len(offer.mail.sent()) == sent + 1
    assert any("not of this thread" in note for note in offer.notes())


def test_a_busy_file_is_not_a_damaged_one(offer) -> None:
    """Putting a healthy file aside because somebody reads it would be damage of our own."""
    blocker = sqlite3.connect(offer.settings.home / "graph.db", isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    assert offer.op.orchestrator.flow._checkpoints.damaged() is False
    blocker.execute("ROLLBACK")
    blocker.close()


def test_a_damaged_operator_database_stops_the_start_and_is_left_alone(offer) -> None:
    offer.op.close()
    for part in ("-wal", "-shm"):
        (offer.settings.home / f"operator.db{part}").unlink(missing_ok=True)
    path = offer.settings.home / "operator.db"
    path.write_bytes(b"this is not a database " * 500)
    before = path.read_bytes()
    with pytest.raises(sqlite3.DatabaseError):
        offer.restart()
    assert path.read_bytes() == before


# ---------------------------------------------------------------- the two disagree


def test_the_graph_is_ahead_of_the_facts(offer) -> None:
    """operator.db comes from a backup, and graph.db has seen more than it."""
    home = offer.settings.home
    offer.op.db.backup(home / "backup.db")
    finish(offer)
    sent, orders = len(offer.mail.sent()), len(offer.orders.placed())
    offer.op.close()
    for part in ("", "-wal", "-shm"):
        (home / f"operator.db{part}").unlink(missing_ok=True)
    shutil.copy(home / "backup.db", home / "operator.db")
    offer.op = type(offer.op)(
        offer.settings, offer.mail, offer.provider, offer.clock, orders=offer.orders
    )
    offer.op.prepare()
    offer.op.after_restore()  # what `fieldline restore` does
    offer.op.start()
    offer.op.resume(by=OWNER, reason="checked")
    offer.op.work()
    assert (len(offer.mail.sent()), len(offer.orders.placed())) == (sent, orders)
    assert offer.prospect().state != "WON"  # the backup's facts count, not the graph's


@pytest.mark.parametrize("end", ["stop", "owner stop", "kill file", "end_run"])
def test_an_old_checkpoint_of_a_closed_run(make_harness, sales_settings, tmp_path, end) -> None:
    h = make_harness(using=sales_settings)
    call = OperatorEndpoint(h.op).call
    call("start_session", start_args("run-9"))
    for number, text in enumerate((NEED, "Please describe the pilot.")):
        call("deliver", event_args(f"e{number}", from_address="ana@acme.sim.test", text=text))
        h.op.work()
    h.op.close()
    for file in files(h):
        shutil.copy(file, tmp_path / f"old-{file.name}")
    h.op = h._open()
    sent = len(h.mail.sent())
    if end == "stop":
        OperatorEndpoint(h.op).call("stop", stop_args())
    elif end == "owner stop":
        h.op.stop(by=OWNER, reason="enough")
    elif end == "kill file":
        (h.settings.home / "KILL").touch()
    else:
        h.op.end_run(by=OWNER)

    def bring_back() -> None:
        for file in files(h):
            file.unlink()
        for file in tmp_path.glob("old-graph.db*"):
            shutil.copy(file, h.settings.home / file.name.removeprefix("old-"))

    with_graph_closed(h, bring_back)
    if end != "end_run":
        h.op.work()
        assert h.op.is_stopped()
        h.op.resume(by=OWNER, reason="checked")
    h.op.work()
    h.op.beat()
    assert len(h.mail.sent()) == sent
    with h.op.db.read() as conn:
        assert repo.outbox_in_state(conn, "pending") == []
        assert repo.outbox_in_state(conn, "approved") == []


# ---------------------------------------------------------------- one failure, many people


def test_a_failure_for_one_person_does_not_hold_up_the_others(sales, monkeypatch) -> None:
    sales.deliver("a1", text=NEED)
    sales.deliver("b1", from_address=BO, text=NEED)
    broken = True
    settle = sales.op.orchestrator.settle

    def settle_or_fail(outbox_id: str) -> bool:
        with sales.op.db.read() as conn:
            item = repo.get_outbox(conn, outbox_id)
            mine = item.contact_id == sales.prospect().contact_id
        if broken and mine:
            raise RuntimeError("a fault of ours")
        return bool(settle(outbox_id))

    monkeypatch.setattr(sales.op.orchestrator, "settle", settle_or_fail)
    for _ in range(3):
        with pytest.raises(RuntimeError):
            sales.op.work()
    assert sales.prospect(BO).state == "SOLUTION_PROPOSED"
    assert sum("keeps failing" in note for note in sales.notes()) == 1
    broken = False
    sales.op.work()
    assert sales.prospect().state == "SOLUTION_PROPOSED"
    assert len(sales.mail.sent()) == 2


# ---------------------------------------------------------------- pruning


def prune(h: Any, *, days: int = 0, dry_run: bool = False) -> tuple[int, int]:
    h.op.close()
    try:
        return h.op.prune_graph(timedelta(days=days), dry_run=dry_run)  # type: ignore[no-any-return]
    finally:
        h.op._checkpoints.close()
        h.op = h._open()


def test_pruning_keeps_what_is_open_and_never_touches_a_fact(offer) -> None:
    before, size = facts(offer), offer.op.orchestrator.flow._checkpoints.size()
    assert prune(offer, dry_run=True) == (1, 0)
    threads, freed = prune(offer)
    assert threads == 1  # the first message is finished, the offer waits for the owner
    assert 0 < freed < size
    after = facts(offer)
    for table in FACTS:
        assert after[table][: len(before[table])] == before[table], table
    assert len(offer.op.orchestrator.flow._checkpoints.threads()) == 1
    finish(offer)


def test_recent_work_is_not_pruned(offer) -> None:
    assert prune(offer, days=1) == (0, 0)


def test_an_uncertain_action_keeps_its_thread(offer) -> None:
    offer.mail.find_sent = lambda key: (_ for _ in ()).throw(TimeoutError())
    offer.mail.send = lambda message: (_ for _ in ()).throw(TimeoutError())
    offer.approve_all()
    with offer.op.db.read() as conn:
        assert len(repo.outbox_in_state(conn, "uncertain")) == 1
    assert prune(offer)[0] == 1
    assert len(offer.op.orchestrator.flow._checkpoints.threads()) == 1


def test_an_interrupted_or_stopped_thread_is_kept(sales) -> None:
    sales.deliver("e1", text=NEED)
    sales.op.work(max_steps=3)
    sales.op.stop(by="test", reason="test")
    assert prune(sales) == (0, 0)
    sales.op.resume(by=OWNER, reason="checked")
    sales.op.work()
    assert sales.prospect().state == "SOLUTION_PROPOSED"
    assert len(sales.mail.sent()) == 1


def test_pruning_needs_the_operator_to_be_off(offer) -> None:
    with pytest.raises(AlreadyRunningError):
        offer.op.prune_graph(timedelta())


def test_after_pruning_everything_the_facts_are_still_complete(offer) -> None:
    finish(offer)
    told = json.dumps(facts(offer)["traces"])
    assert prune(offer)[0] == 3
    assert json.dumps(facts(offer)["traces"]).startswith(told[:-1])
    assert offer.op.orchestrator.flow._checkpoints.threads() == {}
    offer.write("e9", "One more question.")
    assert len(offer.orders.placed()) == 1


def test_the_owner_prunes_from_the_command_line(offer, monkeypatch, capsys) -> None:
    offer.op.close()
    monkeypatch.setenv("FIELDLINE_HOME", str(offer.settings.home))
    monkeypatch.setenv("FIELDLINE_REGISTRY", str(offer.settings.registry_dir))
    assert cli.main(["prune-graph"]) == 0  # keeps seven days
    assert cli.main(["prune-graph", "--keep-days", "0", "--dry-run"]) == 0
    assert cli.main(["prune-graph", "--keep-days", "0"]) == 0
    first, second, third = capsys.readouterr().out.splitlines()
    assert first.startswith("0 finished threads deleted")
    assert second == "1 finished threads found, 0 bytes"
    assert third.startswith("1 finished threads deleted")
    offer.op = offer._open()
    finish(offer)
