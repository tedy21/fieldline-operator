"""`fieldline preflight`: it has to name every blocker, and must leave no trace."""

from pathlib import Path

import pytest
import yaml

from conftest import undecided
from fieldline_evals.market import simulated_registry
from fieldline_operator.adapters.cli import main
from fieldline_operator.adapters.preflight import Level, inspect
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.config import Settings
from fieldline_operator.registry.catalog import KINDS
from fieldline_operator.runtime import Operator
from simhours import MAP, SECRET

OWNER = "owner-dev"


@pytest.fixture
def env(tmp_path: Path, repo_root: Path) -> dict[str, str]:
    """Everything decided and connected, with fictional values."""
    (tmp_path / "map.yaml").write_text(MAP.replace("mock_", "real_"))
    return {
        "FIELDLINE_HOME": str(tmp_path / "home"),
        "FIELDLINE_REGISTRY": str(
            simulated_registry(repo_root / "registry", tmp_path / "registry")
        ),
        "FIELDLINE_MODE": "simhours",
        "FIELDLINE_SIMHOURS_MAP": str(tmp_path / "map.yaml"),
        "SIMHOURS_OPERATOR_SECRET": SECRET,
    }


def blockers(env: dict[str, str]) -> str:
    return "\n".join(text for level, text in inspect(env) if level is Level.BLOCKS)


def limits(env: dict[str, str]) -> str:
    return "\n".join(text for level, text in inspect(env) if level is Level.LIMITS)


def used(env: dict[str, str], tmp_path: Path) -> Operator:
    operator = Operator(Settings.from_env(env), SandboxMail(tmp_path / "unused"))
    operator.prepare()
    return operator


def test_a_look_creates_nothing_and_shows_no_secret(env, monkeypatch, capsys) -> None:
    """A database would freeze the registry before the owner has decided."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert main(["preflight"]) == 0
    assert not Path(env["FIELDLINE_HOME"]).exists()
    shown = capsys.readouterr().out
    assert "Sim Hours was not asked" in shown
    assert SECRET not in shown
    assert SECRET.removeprefix("whsec_") not in shown


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"FIELDLINE_MODE": "sim"}, "FIELDLINE_MODE is sim"),
        ({"FIELDLINE_SIMHOURS_MAP": ""}, "needs FIELDLINE_SIMHOURS_MAP"),
        ({"FIELDLINE_SIMHOURS_MAP": "/nowhere.yaml"}, "cannot be read"),
        ({"SIMHOURS_OPERATOR_SECRET": ""}, "SIMHOURS_OPERATOR_SECRET"),
        ({"SIMHOURS_OPERATOR_SECRET": "sk_other"}, "must start with whsec_"),
        ({"FIELDLINE_CLOCK_FILE": "clock"}, "FIELDLINE_CLOCK_FILE"),
        ({"FIELDLINE_REGISTRY": "/nowhere"}, "registry cannot be used"),
    ],
)
def test_each_missing_part_blocks(env, monkeypatch, change, expected) -> None:
    assert blockers(env) == ""
    changed = {**env, **change}
    assert expected in blockers(changed)
    for name, value in changed.items():
        monkeypatch.setenv(name, value)
    assert main(["preflight"]) == 1


def test_a_relay_key_replaces_the_endpoint_secret(env) -> None:
    key = "swrelay.synthetic-test-key"
    relay = {**env, "SIMHOURS_OPERATOR_SECRET": "", "SIMHOURS_RELAY_KEY": key}
    assert blockers(relay) == ""
    assert key not in "\n".join(text for _, text in inspect(relay))
    assert "SIMHOURS_RELAY_KEY" in blockers({**relay, "SIMHOURS_RELAY_KEY": "whsec_other"})
    # A secret that is there but wrong still counts: `serve-http` would refuse it.
    assert "whsec_" in blockers({**relay, "SIMHOURS_OPERATOR_SECRET": "sk_other"})


def test_a_factory_is_named_and_checked(env, tmp_path) -> None:
    assert "no factory is connected" in limits(env)
    world = tmp_path / "client-world.yaml"
    env |= {
        "FIELDLINE_FACTORY": "vdh",
        "VDH_FRONTDOOR_URL": "https://factory.invalid/mcp",
        "VDH_WEBHOOK_SECRET": SECRET,
        "VDH_WORLD_FILE": str(world),
    }
    assert "cannot be read" in blockers(env)
    world.touch(mode=0o600)
    world.write_text(yaml.safe_dump({"mcp_url": "u", "factory_token": "tok-f", "app_token": "a"}))
    assert blockers(env) == ""
    found = "\n".join(text for _, text in inspect(env))
    assert "really ordered at https://factory.invalid/mcp" in found
    assert "tok-f" not in found


def test_the_invented_tool_names_of_our_tests_block(env) -> None:
    Path(env["FIELDLINE_SIMHOURS_MAP"]).write_text(MAP)
    assert "invented tool names" in blockers(env)


def test_undecided_things_are_named(env) -> None:
    assert "price" not in limits(env)
    for kind, entries in undecided().items():
        path = Path(env["FIELDLINE_REGISTRY"]) / KINDS[kind] / "entries.yaml"
        path.write_text(yaml.safe_dump(list(entries.values())))
    assert blockers(env) == ""
    found = limits(env)
    assert "no approved pilot price" in found
    for waiting in ("ask-budget", "delivery-harness", "dh-c2"):
        assert waiting in found


def test_a_used_home_shows_what_is_in_force_and_not_what_the_files_say(env, tmp_path) -> None:
    used(env, tmp_path)
    prices = Path(env["FIELDLINE_REGISTRY"]) / "pricing" / "entries.yaml"
    prices.write_text(prices.read_text().replace("100.00", "250.00"))
    before = sorted(p.name for p in Path(env["FIELDLINE_HOME"]).iterdir())
    found = [text for _, text in inspect(env)]
    assert any("not in force here: " in t and "dh-pilot" in t for t in found)
    assert any("dh-pilot: 100.00 EUR" in t for t in found)
    assert not any("250.00" in t for t in found)
    after = {p.name for p in Path(env["FIELDLINE_HOME"]).iterdir()}
    assert after - set(before) <= {"operator.db-wal", "operator.db-shm"}


def test_a_stop_blocks(env, tmp_path) -> None:
    operator = used(env, tmp_path)
    operator.stop(by=OWNER, reason="test")
    assert "stopped" in blockers(env)
    operator.resume(by=OWNER, reason="test")
    assert blockers(env) == ""


def test_an_unreadable_database_blocks(env) -> None:
    home = Path(env["FIELDLINE_HOME"])
    home.mkdir()
    (home / "operator.db").write_text("not a database, and long enough to be read as a header")
    assert "cannot be read" in blockers(env)
