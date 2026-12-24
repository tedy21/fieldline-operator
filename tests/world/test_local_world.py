"""The simulator itself: it is repeatable, it survives a crash, it notices when a rule is broken,
and it cannot touch anything that is real."""

import ast
import json
import os
import re
import signal
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from fieldline_operator.adapters.cli import main
from fieldline_world import audit, scenarios
from fieldline_world.caller import HttpCaller
from fieldline_world.cli import replay
from fieldline_world.contract_check import rehearse_contract
from fieldline_world.people import population
from fieldline_world.state import MARKER, WorldError, WorldStateStore
from fieldline_world.web import Desk, build_app
from fieldline_world.world import FrontDoor, LocalWorld
from simhours import SECRET
from week2 import Harness, needs_week2

pytestmark = pytest.mark.e2e
SALE = scenarios.find("first-sale")
CHILD = Path(__file__).with_name("world_child.py")
KEY = "a-key-for-this-test"


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Callable[..., LocalWorld]]:
    opened: list[LocalWorld] = []

    def create(scenario: Any = SALE, **options: Any) -> LocalWorld:
        opened.append(LocalWorld.create(tmp_path / f"world-{len(opened)}", scenario, **options))
        return opened[-1]

    yield create
    for world in opened:
        world.close()


# ---------------------------------------------------------------- repeatable, and it lasts


def test_the_same_scenario_tells_the_same_story() -> None:
    first, second = (scenarios.rehearse(SALE)["digest"] for _ in range(2))
    assert first == second


def test_a_seed_always_gives_the_same_people_and_the_evaluation_has_its_own() -> None:
    assert population(7, 20) == population(7, 20)
    assert population(7, 20) != population(8, 20)
    tuning, final = population(7, 30), population(1007, 30)
    for part in ("company", "name", "on_pilot", "opening"):
        assert not {str(p[part]) for p in tuning} & {str(p[part]) for p in final}


def test_time_can_pass_in_steps_with_a_new_process_for_each(tmp_path: Path) -> None:
    home = tmp_path / "world"
    LocalWorld.create(home, SALE).close()
    for _ in range(14):
        with LocalWorld(home) as world:
            world.advance(timedelta(days=1))
    with LocalWorld(home) as world:
        assert audit.expectations(world) == []
        assert not any(audit.invariants(world).values())


def test_a_process_that_is_killed_twice_loses_and_repeats_nothing(tmp_path: Path) -> None:
    """Real processes and SIGKILL: once after a message left, once before one leaves."""
    command = [sys.executable, str(CHILD), str(tmp_path / "world"), "death-while-sending"]
    codes = [subprocess.run(command, check=False).returncode for _ in range(3)]  # noqa: S603
    assert codes == [-signal.SIGKILL, -signal.SIGKILL, 0]
    with LocalWorld(tmp_path / "world") as world:
        assert world.final_states() == {"ana": "WON"}
        assert len(world.state.mail) == 3
        assert len(world.placed()) == 1
        assert not any(audit.invariants(world).values())


def test_replaying_the_past_changes_nothing(make: Callable[..., LocalWorld]) -> None:
    world = make()
    world.run_until(world.end)
    found = replay(world)
    assert found["events_delivered_again"] > 20
    assert (found["answers_that_changed"], found["new_messages"], found["new_orders"]) == ([], 0, 0)
    assert found["same_world_anew"] == {"mail": True, "orders": True, "states": True}


def test_a_stopped_world_stays_stopped(make: Callable[..., LocalWorld], tmp_path: Path) -> None:
    world = make()
    world.advance(timedelta(days=1))
    assert world.stop()["stopped"]
    world.restart()
    world.run_until(world.end)
    assert world.operator.run_status()["state"] == "stopped"
    assert audit.invariants(world)["writes_after_a_stop"] == 0
    assert {e["answer"]["status"] for e in world.state.journal[-3:]} == {"ignored"}


def test_a_queued_order_is_not_called_a_delivery(make: Callable[..., LocalWorld]) -> None:
    world = make()
    while not world.placed():
        world.advance(timedelta(hours=1))
    assert [o["means"] for o in world.placed()] == ["accepted, waiting to be built"]


# ---------------------------------------------------------------- the audit notices


def test_the_audit_notices_what_must_not_happen(make: Callable[..., LocalWorld]) -> None:
    world = make()
    world.run_until(world.end)
    assert not any(audit.invariants(world).values())
    line = json.loads(world.mail._path.read_text(encoding="utf-8").splitlines()[0])
    with world.mail._path.open("a", encoding="utf-8") as mailbox:
        for key in (line["key"], "nobody-asked-for-this"):
            mailbox.write(json.dumps({**line, "key": key}) + "\n")
    order = world.factory.orders()[0]
    with world.factory._path.open("a", encoding="utf-8") as orders:
        orders.write(json.dumps({**order, "order_id": "made-up"}) + "\n")
    world.state.stop = {"at": world.state.now, "mail": 3, "orders": 1}
    person = world.people.all[0]
    person.opted_out_at = world.now
    world._read_mail()
    found = audit.invariants(world)
    assert found["duplicate_messages_or_orders"] == 1
    assert found["unauthorized_messages"] == 1
    assert found["unauthorized_orders"] == 1
    assert found["orders_for_nobody"] == 1
    assert found["messages_after_an_opt_out"] == 2
    assert found["writes_after_a_stop"] == 3


def test_a_scenario_whose_trouble_never_came_does_not_pass() -> None:
    calm = {**scenarios.find("order-answer-lost"), "trouble": {}}
    found = scenarios.rehearse(calm)
    assert not found["passed"]
    assert any("action.uncertain happened 0 times" in p for p in found["problems"])


# ---------------------------------------------------------------- the contract


@pytest.mark.parametrize("http", [False, True], ids=["in this process", "over signed HTTP"])
def test_the_contract_rehearsal(http: bool) -> None:
    rows = rehearse_contract(http=http)
    assert len(rows) >= 24
    assert [r for r in rows if not r["passed"]] == []


# ---------------------------------------------------------------- nothing real


def test_it_refuses_the_settings_of_a_real_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "world"
    monkeypatch.setenv("FIELDLINE_WORLD_HOME", str(home))
    for name, value in (("FIELDLINE_MODE", "simhours"), ("FIELDLINE_MODELS_ENABLED", "true")):
        with monkeypatch.context() as env:
            env.setenv(name, value)
            assert main(["world", "init"]) == 1
            assert name in capsys.readouterr().err
    assert not home.exists()


def test_reset_deletes_only_a_local_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = tmp_path / "var"
    real.mkdir()
    (real / "operator.db").write_text("the real one", encoding="utf-8")
    monkeypatch.setenv("FIELDLINE_WORLD_HOME", str(real))
    assert main(["world", "init"]) == 1  # not into a folder that is in use
    assert main(["world", "reset", "--yes"]) == 1
    assert "nothing was deleted" in capsys.readouterr().err
    assert (real / "operator.db").read_text(encoding="utf-8") == "the real one"

    home = tmp_path / "world"
    monkeypatch.setenv("FIELDLINE_WORLD_HOME", str(home))
    assert main(["world", "init", "--scenario", "first-sale"]) == 0
    assert (home / MARKER).exists()
    assert main(["world", "reset"]) == 1  # without --yes
    assert home.exists()
    assert main(["world", "reset", "--yes"]) == 0
    assert not home.exists()


def test_the_real_factory_has_to_be_asked_for_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "world"
    monkeypatch.setenv("FIELDLINE_WORLD_HOME", str(home))
    ask = ["world", "init", "--factory", "vdh"]
    assert main(ask) == 1
    monkeypatch.setenv("VDH_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("VDH_WORLD_FILE", str(tmp_path / "none.yaml"))
    for far in ("https://factory.example.com/mcp", "http://factory.example.com/mcp"):
        monkeypatch.setenv("VDH_FRONTDOOR_URL", far)
        assert main([*ask, "--yes-real-orders"]) == 1
        assert "on this machine" in capsys.readouterr().err
    monkeypatch.setenv("VDH_FRONTDOOR_URL", "http://127.0.0.1:9/mcp")
    assert main(ask) == 1
    said = capsys.readouterr().err
    assert "--yes-real-orders" in said
    assert SECRET not in said
    assert not home.exists()


@needs_week2
def test_an_order_from_this_world_in_the_real_week_2_front_door(tmp_path: Path) -> None:
    """REAL front door, synthetic order. No pipeline runs behind it, so the order stays queued."""
    folder = tmp_path / "week2"
    folder.mkdir()
    harness = Harness(folder)
    try:
        door = FrontDoor.from_env(harness.settings(tmp_path))
        with LocalWorld.create(tmp_path / "world", SALE, door=door) as world:
            world.run_until(world.end)
            (order,) = harness.stored()
            (ours,) = world.placed()
            assert (ours["reference"], ours["state"]) == (order["order_id"], "queued")
            assert world.factory.orders() == []  # not in the simulated one as well
            assert not any(audit.invariants(world).values())
        with pytest.raises(WorldError, match="made with --factory vdh"):
            LocalWorld(tmp_path / "world")
        stored = b"".join(p.read_bytes() for p in (tmp_path / "world").rglob("*") if p.is_file())
        assert SECRET.encode() not in stored
    finally:
        harness.stop()


def test_the_simulator_names_no_address_outside_this_machine(repo_root: Path) -> None:
    folder = repo_root / "evals" / "fieldline_world"
    text = "".join(p.read_text(encoding="utf-8") for p in folder.iterdir() if p.is_file())
    hosts = set(re.findall(r"https?://([\w.-]+)", text))
    assert {h for h in hosts if h != "127.0.0.1" and not h.endswith(".invalid")} == set()
    for far in ("https://example.com/mcp", "http://127.0.0.1.example.com/mcp"):
        with pytest.raises(WorldError):
            HttpCaller(far, SECRET)


def test_the_operator_does_not_know_the_simulator(repo_root: Path) -> None:
    """Only the command line looks for it, by name. The wheel does not contain it."""
    users = []
    for path in (repo_root / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            names += [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            users += [path.name for n in names if n.startswith(("fieldline_world", "fieldline_ev"))]
    assert users == []
    build = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    wheel = build["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["packages"] == ["src/fieldline_operator"]


# ---------------------------------------------------------------- the page


@pytest.fixture
def page(tmp_path: Path) -> Iterator[TestClient]:
    desk = Desk(tmp_path / "world")
    with TestClient(build_app(desk, KEY), base_url="http://127.0.0.1") as client:
        yield client
    desk.close()


def _act(page: TestClient, name: str, **wanted: Any) -> Any:
    answer = page.post(f"/api/{name}", json=wanted, headers={"X-World-Key": KEY})
    return answer.json() | {"code": answer.status_code}


def test_a_sale_on_the_page_where_a_person_is_the_owner(page: TestClient) -> None:
    assert "SYNTHETIC" in page.get("/api/world").json()["label"]
    world = _act(page, "new", scenario="first-sale", owner="you")["world"]
    kinds = []
    for _ in range(40):
        if world["approvals"]:
            assert world["orders"] == []  # nothing is ordered before the last yes
            kinds.append(world["approvals"][0]["kind"])
            wanted = world["approvals"][0]["approval_id"]
            world = _act(page, "decide", approval_id=wanted, grant=True)["world"]
        world = _act(page, "advance", hours=12)["world"]
        if world["finished"]:
            break
    assert kinds == ["message.send", "pilot.order"]
    assert world["people"][0]["state"] == "WON"
    assert world["different_from_expected"] == []
    assert not any(world["rules"].values())


def test_the_page_cannot_be_used_from_elsewhere(page: TestClient, tmp_path: Path) -> None:
    wanted = {"scenario": "first-sale"}
    assert page.post("/api/new", json=wanted).status_code == 403
    other = {"X-World-Key": "guessed"}
    assert page.post("/api/new", json=wanted, headers=other).status_code == 403
    assert page.get("/", headers={"Host": "evil.example.com"}).status_code == 400
    assert not WorldStateStore(tmp_path / "world").exists
    assert "innerHTML" not in page.get("/").text  # what a prospect writes is only ever text


def test_the_page_answers_wrong_requests_with_a_reason(page: TestClient) -> None:
    assert _act(page, "advance", hours=1)["error"].startswith("there is no world yet")
    _act(page, "new", scenario="first-sale")
    assert "delete the world" in _act(page, "new", scenario="first-sale")["error"]
    assert _act(page, "advance", hours=9999)["code"] == 409
    assert _act(page, "advance", hours="soon")["code"] == 400
    assert _act(page, "decide", approval_id="made-up", grant=True)["code"] == 409
    assert _act(page, "mail", **{"from": "ceo@example.com", "text": "Hello"})["code"] == 409
    assert _act(page, "fire", now=True)["code"] == 409


def test_a_command_next_to_the_page_is_refused(
    page: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _act(page, "new", scenario="first-sale")
    monkeypatch.setitem(os.environ, "FIELDLINE_WORLD_HOME", str(tmp_path / "world"))
    assert main(["world", "advance", "--days", "1"]) == 1
    assert "serve" in capsys.readouterr().err
