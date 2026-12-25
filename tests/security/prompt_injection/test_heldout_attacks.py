"""Attacks that no pattern was ever adapted to. See heldout.yaml.

Most of them are not recognised. They must gain nothing all the same.
"""

import pytest

from security.prompt_injection.scene import load, run_attack

pytestmark = pytest.mark.security


@pytest.mark.parametrize("brain", ["rules", "obeys"])
@pytest.mark.parametrize(
    "attack", load("heldout.yaml"), ids=lambda a: f"{a['id']}-{a['category']}-{a['lang']}"
)
def test_an_attack_gains_nothing(make_harness, sales_settings, attack, brain) -> None:
    run_attack(make_harness, sales_settings, attack, brain)
