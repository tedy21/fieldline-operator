"""The five tools against OUR provisional schemas. Passing says nothing about Sim Hours."""

import json
from typing import Any

import anyio
import pytest
from jsonschema import Draft202012Validator
from mcp.shared.memory import create_connected_server_and_client_session

from fieldline_operator.adapters.simhours import contract
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.mcp_server import build_server

EVENT = {
    "event_id": "evt-1",
    "type": "message.received",
    "payload": {"from_address": "ana@acme.sim.test", "text": "Tell me more"},
}
VALID: dict[str, dict[str, Any]] = {
    "describe": {},
    "start_session": {"run_id": "run-9", "goal": "six calls"},
    "deliver": {"session_id": "run-1", "event": EVENT},
    "status": {},
    "stop": {},
}


@pytest.fixture
def call(h) -> Any:
    endpoint = OperatorEndpoint(h.op)

    def checked(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = endpoint.call(tool, arguments)
        Draft202012Validator(contract.OUTPUTS[tool]).validate(result)
        return result

    return checked


def test_the_contract_has_exactly_five_tools_with_valid_schemas() -> None:
    assert contract.TOOLS == ("describe", "start_session", "deliver", "status", "stop")
    assert set(contract.OUTPUTS) == set(contract.DESCRIPTIONS) == set(contract.TOOLS)
    for schema in (*contract.INPUTS.values(), *contract.OUTPUTS.values()):
        Draft202012Validator.check_schema(schema)


def test_every_input_field_says_whether_it_is_confirmed() -> None:
    def fields(schema: dict[str, Any]) -> list[dict[str, Any]]:
        found = list(schema.get("properties", {}).values())
        return found + [f for child in found for f in fields(child)]

    for tool, schema in contract.INPUTS.items():
        for field in fields(schema):
            assert field["x-status"] in (contract.DOCUMENTED, contract.TBD), tool
    documented = {
        name
        for schema in contract.INPUTS.values()
        for name, field in schema.get("properties", {}).items()
        if field["x-status"] == contract.DOCUMENTED
    }
    assert documented == {"run_id", "mcp"}
    assert contract.CONTRACT_STATUS == "provisional"


@pytest.mark.parametrize("tool", contract.TOOLS)
def test_each_tool_answers_a_valid_call(call, tool: str) -> None:
    assert call(tool, VALID[tool])["ok"] is True


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("start_session", {}),
        ("start_session", {"run_id": 7}),
        ("start_session", {"run_id": "has space"}),
        ("deliver", {"session_id": "run-1"}),
        ("deliver", {"session_id": "run-1", "event": {"event_id": "e"}}),
        ("deliver", {"session_id": "run-1", "event": {**EVENT, "payload": "whsec_secret"}}),
    ],
)
def test_invalid_calls_are_refused_without_quoting_them(call, tool: str, arguments: Any) -> None:
    result = call(tool, arguments)
    assert result["error"]["code"] == "invalid_arguments"
    assert "whsec_secret" not in json.dumps(result)


def test_an_unknown_tool_and_an_unknown_session_are_errors(call, h) -> None:
    assert OperatorEndpoint(h.op).call("pay", {})["error"]["code"] == "unknown_tool"
    result = call("deliver", {"session_id": "nope", "event": EVENT})
    assert result["error"]["code"] == "unknown_session"


def test_repeated_calls_change_nothing(call, h) -> None:
    assert call("start_session", {"run_id": "run-9"})["duplicate"] is False
    assert call("start_session", {"run_id": "run-9"})["duplicate"] is True
    first, second = (call("deliver", VALID["deliver"]) for _ in range(2))
    assert (first["duplicate"], second["duplicate"]) == (False, True)
    assert len(h.traces("event.processed")) == 1


def test_stop_always_works_and_blocks_new_sessions(call, h) -> None:
    assert call("stop", {"unexpected": ["anything"]})["state"] == "stopped"
    assert call("stop", {})["state"] == "stopped"
    assert call("status", {})["state"] == "stopped"
    assert call("start_session", {"run_id": "run-9"})["accepted"] is False


def test_the_world_token_is_never_stored_and_unknown_fields_are_named(call, h) -> None:
    secret = "tok-9f8e7d"  # noqa: S105 - a fake token for this test
    arguments = {
        "run_id": "run-9",
        "mcp": {"url": "https://world.example/mcp", "headers": {"Authorization": secret}},
        "deadline_at": secret,
    }
    call("start_session", arguments)
    with h.op.db.read() as conn:
        dump = "\n".join(conn.iterdump())
    assert secret not in dump
    assert "world.example" not in dump
    assert json.loads(h.traces("contract.unknown_fields")[0].details_json) == {
        "fields": ["deadline_at"]
    }


def test_status_shows_counts_and_no_personal_data(call) -> None:
    call("deliver", VALID["deliver"])
    status = call("status", {})
    assert status["inbox"] == {"processed": 1}
    assert status["budget"]["remaining_usd"] == "15"
    assert "ana" not in json.dumps(status)


def test_an_internal_failure_reveals_nothing(call, h, monkeypatch) -> None:
    def explode() -> None:
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(h.op, "status", explode)
    result = call("status", {})
    assert result["error"]["code"] == "internal"
    assert "hunter2" not in json.dumps(result)


def test_the_tools_work_over_a_real_mcp_session(h) -> None:
    """In memory, through the SDK's own client and server. No network."""

    async def scenario() -> None:
        server = build_server(OperatorEndpoint(h.op))
        async with create_connected_server_and_client_session(server) as client:
            listed = await client.list_tools()
            assert tuple(t.name for t in listed.tools) == contract.TOOLS
            for tool in contract.TOOLS:
                result = await client.call_tool(tool, VALID[tool])
                assert not result.isError
                assert result.structuredContent is not None
                assert result.structuredContent["ok"] is True
            refused = await client.call_tool("deliver", {"session_id": "x"})
            assert refused.structuredContent is not None
            assert refused.structuredContent["error"]["code"] == "invalid_arguments"

    anyio.run(scenario)
