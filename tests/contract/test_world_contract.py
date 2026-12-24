"""Do a world's contract and our map of it fit together, and does a message get through?

By default this reads the invented contract in `tests/fixtures`. Point FIELDLINE_WORLD_CONTRACT at
a file with the real names and it checks those, against a local server that follows that file. It
never reaches a network, so passing says nothing about how the real world behaves.
"""

import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

from fieldline_operator.adapters.simhours.mapping import SimHoursMap, WorldMail, load_map
from fieldline_operator.adapters.simhours.world import WorldAccess, WorldClient
from fieldline_operator.messaging.fields import DEFAULT_FIELDS, read_fields
from fieldline_operator.ports.mail import OutgoingMessage
from simhours import CONTRACT, CONTRACT_FILE, INVENTED, START, TOKEN, MockWorld, mock_world

MESSAGE = OutgoingMessage("key-1", "ana@acme.sim.test", "Hello")


@pytest.fixture
def ours(tmp_path: Path) -> SimHoursMap:
    path = tmp_path / "map.yaml"
    path.write_text(yaml.safe_dump(CONTRACT["map"]))
    return load_map(path)


@pytest.fixture
def world() -> Iterator[MockWorld]:
    with mock_world() as running:
        yield running


def _schema(schema: Any, path: str) -> Any:
    """The part of a schema that describes `a.b.c`."""
    for name in path.split("."):
        assert name in schema.get("properties", {}), f"{path} is not in the answer"
        assert name in schema.get("required", []), f"{path} may be missing from the answer"
        schema = schema["properties"][name]
    return schema


def test_the_file_says_whether_it_is_invented() -> None:
    assert CONTRACT["status"] in ("invented", "documented")
    if CONTRACT["status"] == "documented":
        assert CONTRACT["source"], "say where the names were read"
        assert "mock_" not in CONTRACT_FILE.read_text(encoding="utf-8").split("status:", 1)[1]


def test_the_map_names_only_what_the_world_has(ours) -> None:
    tools = {t["name"]: t for t in CONTRACT["tools"]}
    bindings = [b for b in (ours.send_message, ours.find_message) if b]
    assert ours.send_message
    for binding in bindings:
        assert binding.tool in tools, f"the world has no tool {binding.tool}"
        given = tools[binding.tool]["inputSchema"]
        assert set(given.get("required", [])) <= set(binding.arguments), "an argument is missing"
        assert set(binding.arguments) <= set(given["properties"]), "an argument is unknown"
        _schema(tools[binding.tool]["outputSchema"], binding.result)


def test_a_lookup_can_say_that_there_is_nothing(ours) -> None:
    """Without this an uncertain message waits for the owner. Better than a guess, but slower."""
    if ours.find_message is None:
        pytest.skip("this world has no lookup")
    (tool,) = [t for t in CONTRACT["tools"] if t["name"] == ours.find_message.tool]
    reference = _schema(tool["outputSchema"], ours.find_message.result)
    assert Draft202012Validator(reference).is_valid(None), "null must mean: no such message"


@pytest.mark.parametrize("kind", DEFAULT_FIELDS)
def test_the_example_events_can_be_read(ours, kind: str) -> None:
    example = CONTRACT["events"][kind]
    paths = {**DEFAULT_FIELDS, **ours.events}[kind]
    assert read_fields(example["example"], paths) == example["expect"]


def test_a_message_goes_out_and_is_found_again(ours, world) -> None:
    access = WorldAccess(world.url, TOKEN, START + timedelta(days=30))
    client = WorldClient(lambda: access, lambda: False, lambda: START, timeout_s=5.0)
    assert ours.send_message
    mail = WorldMail(client, ours.send_message, ours.find_message)
    if ours.find_message:
        assert mail.find_sent(MESSAGE.idempotency_key) is None
    reference = mail.send(MESSAGE)
    if ours.find_message:
        assert mail.find_sent(MESSAGE.idempotency_key) == reference
    assert len(world.sent) == 1


def test_only_the_file_has_to_change(repo_root: Path) -> None:
    """The same checks in a new process, over a contract with other names and no lookup."""
    if CONTRACT_FILE != INVENTED:
        pytest.skip("already checking another file")
    other = INVENTED.with_name("world-contract-other-shape.yaml")
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", __file__],
        cwd=repo_root, env={**os.environ, "FIELDLINE_WORLD_CONTRACT": str(other)},
        check=False, timeout=60, capture_output=True, text=True,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout
    assert "5 passed, 2 skipped" in done.stdout
