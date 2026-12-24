"""Every scenario of the local world, from its first event to its last day. The scenario file says
what has to come out, and which trouble must really have happened."""

import json

import pytest

from fieldline_world import scenarios
from fieldline_world.people import DATA
from fieldline_world.report import RELIABILITY

pytestmark = pytest.mark.e2e
KNOWN = scenarios.load()


@pytest.mark.parametrize("name", KNOWN)
def test_a_scenario_goes_as_specified(name: str) -> None:
    found = scenarios.rehearse(KNOWN[name])
    assert (found["problems"], found["broken_rules"]) == ([], {})
    assert found["unsettled_actions"] == 0


def test_every_risk_has_a_scenario_that_checks_something() -> None:
    assert {s["risk"] for s in KNOWN.values() if "risk" in s} == set(range(1, 19))
    assert all(s["expect"] for s in KNOWN.values())
    assert sorted(n for names in RELIABILITY.values() for n in names) == sorted(KNOWN)


def test_the_people_are_made_up() -> None:
    text = "".join(f.read_text(encoding="utf-8") for f in DATA.glob("*.yaml"))
    assert "@" not in text.replace("@market.sim.test", "")
    assert "http" not in json.dumps(KNOWN)
