"""The served process against the guide's own list of fields: `fixtures/operator-contract-v1.yaml`.

The caller and the world are ours. That the guide is met here does not show that Sim Hours agrees.
"""

import time
from pathlib import Path
from typing import Any

import httpx
import yaml

from acceptance.test_http_process import Process
from acceptance.test_http_process import served as served
from acceptance.test_http_process import world as world
from fieldline_operator.adapters.simhours import contract
from simhours import SECRET, START, MockWorld, signed, tool_call

GUIDE = yaml.safe_load(
    (Path(__file__).parents[1] / "fixtures" / "operator-contract-v1.yaml").read_text()
)
TOOLS: dict[str, dict[str, Any]] = GUIDE["tools"]


def names(fields: list[str]) -> tuple[set[str], set[str]]:
    """(required, all)"""
    return {f for f in fields if not f.endswith("?")}, {f.rstrip("?") for f in fields}


def call(served: Process, tool: str, **arguments: Any) -> dict[str, Any]:
    """One call, held to everything that the guide says about the answer."""
    spec = TOOLS[tool]
    required, known = names(spec["input"])
    assert required <= set(arguments) <= known, "the test itself must follow the guide"
    began = time.monotonic()
    answer: dict[str, Any] = served.call(tool, arguments)
    assert time.monotonic() - began < spec["limit_s"]
    must, may = names(spec["returns"])
    assert must <= set(answer) <= may, tool
    for field, value in spec.get("exactly", {}).items():
        assert answer[field] == value
    for field, values in spec.get("one_of", {}).items():
        assert answer[field] in values
    for field, longest in spec.get("longest", {}).items():
        assert len(answer.get(field, "")) <= longest
    return answer


def test_our_schemas_have_the_fields_of_the_guide() -> None:
    assert list(TOOLS) == list(contract.TOOLS)
    for tool, spec in TOOLS.items():
        for schema, fields in (
            (contract.INPUTS[tool], spec["input"]),
            (contract.OUTPUTS[tool], spec["returns"]),
        ):
            assert (set(schema["required"]), set(schema["properties"])) == names(fields), tool
        for field, inner in spec.get("nested", {}).items():
            assert contract.INPUTS[tool]["properties"][field]["required"] == inner
        assert contract.LIMITS[tool] == spec["limit_s"]
    assert list(contract.KINDS) == TOOLS["deliver"]["kinds"]


def test_a_run_with_only_what_the_guide_requires(served: Process, world: MockWorld) -> None:
    now = START.isoformat()
    call(served, "describe")
    session = {
        "run_id": "run-1", "client_name": "A client", "brief": "Find teams.",
        "goal": {"text": "Win", "measure": "pilots"}, "world": world.access(), "virtual_now": now,
    }  # fmt: skip
    first = call(served, "start_session", **session)
    assert first["accepted"] is True
    assert call(served, "start_session", **session) == first
    for number, kind in enumerate(TOOLS["deliver"]["kinds"]):
        # An empty payload: the guide gives no layout, so this may not break anything either.
        event = {"event_id": f"evt-{number}", "kind": kind, "virtual_now": now, "payload": {}}
        answer = call(served, "deliver", **event)
        assert answer["event_id"] == event["event_id"]
        assert call(served, "deliver", **event) == answer
    call(served, "status")
    end = {"stop_id": "stop-1", "reason": "enough", "virtual_now": now}
    stopped = call(served, "stop", **end)
    assert stopped["stopped"] is True
    assert call(served, "stop", **end) == stopped
    assert call(served, "status")["state"] == "stopped"
    assert world.sent == []


def test_a_run_with_every_optional_field(served: Process, world: MockWorld) -> None:
    session = {
        "run_id": "run-1", "client_name": "A client", "brief": "Find teams.",
        "goal": {"text": "Win", "measure": "pilots"}, "world": world.access(),
        "virtual_now": START.isoformat(), "owner_brief_id": "brief-1",
        "products": ["delivery-harness"], "deadline_at": "2027-01-11T08:00:00Z",
    }  # fmt: skip
    assert call(served, "start_session", **session)["accepted"] is True


def test_each_signature_header_is_needed(served: Process) -> None:
    body = tool_call("status", {})
    headers = signed(body)
    assert httpx.post(served.url, content=body, headers=headers).status_code == 200
    for name in GUIDE["signature_headers"]:
        rest = {k: v for k, v in signed(body).items() if k != name}
        assert httpx.post(served.url, content=body, headers=rest).status_code == 401, name
    assert SECRET not in served.log.read_text()
