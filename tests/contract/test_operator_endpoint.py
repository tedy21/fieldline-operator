"""Operator contract v1, as the supplied guide states it. Passing says nothing about the real
Sim Hours: payload layouts and answers of the real caller were never seen."""

import json
import time
from datetime import timedelta
from typing import Any

import anyio
import pytest
from jsonschema import Draft202012Validator
from mcp.shared.memory import create_connected_server_and_client_session

from fieldline_operator.adapters.simhours import contract
from fieldline_operator.adapters.simhours.endpoint import CallRefusedError, OperatorEndpoint
from fieldline_operator.adapters.simhours.mcp_server import build_server
from fieldline_operator.adapters.simhours.world import WorldTokens
from simhours import START, TOKEN, event_args, start_args, stop_args

OWNER = "owner-dev"
ANA = "ana@acme.sim.test"
NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
FIELDS = {  # copied by hand from the guide, so that a slip in contract.py shows
    "describe": ([], []),
    "start_session": (
        ["run_id", "client_name", "brief", "goal", "world", "virtual_now"],
        ["owner_brief_id", "products", "deadline_at"],
    ),
    "deliver": (["event_id", "kind", "virtual_now", "payload"], []),
    "status": ([], []),
    "stop": (["stop_id", "reason", "virtual_now"], []),
}


@pytest.fixture
def tokens(sales) -> WorldTokens:
    return WorldTokens(sales.settings.home / "world")


@pytest.fixture
def call(sales, tokens) -> Any:
    """Every answer is checked against the contract's schema, and against its size limit."""
    endpoint = OperatorEndpoint(sales.op, tokens=tokens)

    def checked(tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        result = endpoint.call(tool, arguments or {})
        Draft202012Validator(contract.OUTPUTS[tool]).validate(result)
        return result

    return checked


def mail(event_id: str, text: str = NEED, **changes: Any) -> dict[str, Any]:
    return event_args(event_id, from_address=ANA, from_name="Ana", text=text, **changes)


# ---------------------------------------------------------------- the shape


def test_the_five_tools_have_the_fields_of_the_guide() -> None:
    assert contract.TOOLS == ("describe", "start_session", "deliver", "status", "stop")
    for tool, (required, optional) in FIELDS.items():
        schema = contract.INPUTS[tool]
        assert schema["required"] == required, tool
        assert set(schema["properties"]) == {*required, *optional}, tool
    start = contract.INPUTS["start_session"]["properties"]
    assert start["goal"]["required"] == ["text", "measure"]
    assert start["world"]["required"] == ["mcp_url", "operator_token", "expires_at"]
    assert contract.KINDS == (
        "tick", "mail.received", "approval.decided", "owner.changed", "call.updated",
        "delivery.updated",
    )  # fmt: skip
    assert contract.LIMITS == {
        "describe": 5, "start_session": 60, "deliver": 60, "status": 5, "stop": 15,
    }  # fmt: skip
    for schema in (*contract.INPUTS.values(), *contract.OUTPUTS.values()):
        Draft202012Validator.check_schema(schema)


def test_describe_names_the_contract_exactly(call) -> None:
    answer = call("describe")
    assert (answer["contract"], answer["contract_version"]) == ("operator", "1")
    assert answer["name"] == "fieldline-operator"
    assert len(answer["products"]) >= 2
    assert answer["models"] == []  # none is in use, so none is named


def test_the_whole_contract_over_a_real_mcp_session(sales) -> None:
    """In memory, through the SDK's own client and server."""
    calls = {
        "describe": {}, "start_session": start_args("run-9"), "deliver": mail("evt-1"),
        "status": {}, "stop": stop_args(),
    }  # fmt: skip

    async def scenario() -> None:
        server = build_server(OperatorEndpoint(sales.op))
        async with create_connected_server_and_client_session(server) as client:
            listed = await client.list_tools()
            assert tuple(t.name for t in listed.tools) == contract.TOOLS
            for tool, arguments in calls.items():
                result = await client.call_tool(tool, arguments)
                assert not result.isError, tool
                Draft202012Validator(contract.OUTPUTS[tool]).validate(result.structuredContent)
            refused = await client.call_tool("deliver", {"event_id": "x"})
            assert refused.isError

    anyio.run(scenario)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("start_session", {}),
        ("start_session", start_args(run_id=7)),  # type: ignore[arg-type]
        ("start_session", start_args(run_id="has space")),
        ("start_session", start_args(goal={"text": "no measure"})),
        ("start_session", start_args(world={"mcp_url": "https://x.invalid/mcp"})),
        ("start_session", start_args(virtual_now="yesterday")),
        ("start_session", start_args(deadline_at="soon")),
        ("deliver", {"event_id": "e"}),
        ("deliver", {**mail("e"), "payload": "whsec_secret"}),
        ("deliver", {**mail("e"), "virtual_now": "whsec_secret"}),
        ("deliver", {**mail("e"), "kind": ""}),
        ("pay", {}),
    ],
)
def test_malformed_calls_are_refused_without_quoting_them(call, sales, tool, arguments) -> None:
    call("start_session", start_args("run-9"))
    before = len(sales.traces("event.received"))
    with pytest.raises(CallRefusedError) as refused:
        call(tool, arguments)
    assert "whsec_secret" not in str(refused.value)
    assert len(sales.traces("event.received")) == before


@pytest.mark.parametrize(
    "url", ["http://world.example/mcp", "ftp://world.example", "world.example", "https://"]
)
def test_the_token_never_travels_without_tls(call, sales, tokens, url: str) -> None:
    access = {**start_args()["world"], "mcp_url": url}
    for _ in range(2):  # a repeat gets the same answer
        answer = call("start_session", start_args("run-9", world=access))
        assert answer["accepted"] is False
        assert "world.mcp_url" in answer["message"]
    assert sales.op.open_run_id() is None
    assert tokens.load("run-9") is None


def test_the_calls_of_the_real_contract_check_get_contract_answers(call, sales) -> None:
    """The arguments that Sim Hours sent in both checks of 25 Dec 2026: `world` had no
    `operator_token`. A tool error fails its check."""
    at = "2026-01-05T08:00:00+00:00"
    start = {
        "run_id": "check-run_id",
        "client_name": "check-client_name",
        "brief": "check-brief",
        "goal": {"text": "check-text", "measure": "check-measure"},
        "world": {"mcp_url": "check-mcp_url", "expires_at": at},
        "virtual_now": at,
    }
    event = {"event_id": "check-event_id", "kind": "check-kind", "virtual_now": at, "payload": {}}
    stop = {"stop_id": "check-stop_id", "reason": "check-reason", "virtual_now": at}
    for tool, arguments in (("start_session", start), ("deliver", event), ("stop", stop)):
        assert call(tool, arguments) == call(tool, arguments)
    assert call("start_session", start)["accepted"] is False
    assert call("deliver", event)["status"] == "ignored"
    assert call("stop", stop)["stopped"] is True
    assert sales.op.open_run_id() is None


ABSENT = object()


@pytest.mark.parametrize(
    ("token", "why"),
    [
        (ABSENT, "is missing"),
        (None, "is missing"),
        ("", "is empty"),
        ("two words-zq7w", "cannot be sent"),
        ("line-zq7w\nX-Other: 1", "cannot be sent"),
        ("clé-zq7w", "cannot be sent"),
        ("zq7w" * 501, "cannot be sent"),
        (["zq7w"], "cannot be sent"),
    ],
)
def test_no_session_without_a_usable_token(call, sales, tokens, caplog, token, why) -> None:
    world = {**start_args()["world"], "operator_token": token}
    if token is ABSENT:
        del world["operator_token"]
    first = call("start_session", start_args("run-9", world=world))
    assert first["accepted"] is False
    assert why in first["message"]
    assert call("start_session", start_args("run-9", world=world)) == first
    assert sales.op.open_run_id() is None
    assert tokens.load("run-9") is None
    assert not sales.traces("run.opened")
    assert call("deliver", mail("evt-1"))["status"] == "ignored"
    # The value is nowhere: not in the answer, the log or a file. Its mark has letters that no
    # random id has: "5e1f" was once found in one.
    assert "zq7w" not in str(first) + "".join(str(vars(r)) for r in caplog.records)
    for path in sales.settings.home.rglob("*"):
        assert not path.is_file() or b"zq7w" not in path.read_bytes()
    # The refusal is not kept: the same run may still come with its token.
    assert call("start_session", start_args("run-9")) == {"accepted": True}


def test_a_start_without_a_token_leaves_the_open_run_alone(call, sales, tokens) -> None:
    call("start_session", start_args("run-9"))
    bare = {k: v for k, v in start_args()["world"].items() if k != "operator_token"}
    for run_id in ("run-9", "run-10"):
        assert call("start_session", start_args(run_id, world=bare))["accepted"] is False
    assert sales.op.open_run_id() == "run-9"
    access = tokens.load("run-9")
    assert access is not None
    assert access.operator_token == TOKEN


@pytest.mark.parametrize(
    "arguments",
    [
        start_args("run-9", world="https://world.simulated.invalid/mcp"),
        start_args("run-9", world={"mcp_url": "https://world.simulated.invalid/mcp"}),
        start_args("run-9", world={"mcp_url": "https://x.invalid", "operator_token": TOKEN}),
        start_args("run-9", world={"operator_token": TOKEN, "expires_at": "2027-06-01T00:00:00Z"}),
        start_args("run-9", world={**start_args()["world"], "expires_at": "soon"}),
        {k: v for k, v in start_args("run-9").items() if k != "goal"},
        {k: v for k, v in start_args("run-9").items() if k != "world"},
    ],
)
def test_a_malformed_start_opens_nothing(call, sales, tokens, arguments) -> None:
    with pytest.raises(CallRefusedError) as refused:
        call("start_session", arguments)
    assert TOKEN not in str(refused.value)
    assert sales.op.open_run_id() is None
    assert tokens.load("run-9") is None


# ---------------------------------------------------------------- start_session


def test_a_run_opens_once_and_a_repeat_gets_the_first_answer(call, sales) -> None:
    first = call("start_session", start_args("run-9"))
    assert first == {"accepted": True}
    traces = len(sales.traces("run.opened"))
    assert call("start_session", start_args("run-9")) == first
    assert call("start_session", start_args("run-9", brief="something else")) == first
    assert len(sales.traces("run.opened")) == traces == 1
    assert [t.result for t in sales.traces("call.repeated")] == ["same", "different"]


def test_a_run_is_stored_before_it_is_accepted_and_survives_a_restart(call, sales, tokens) -> None:
    call("start_session", start_args("run-9"))
    sales.restart()
    assert sales.op.open_run_id() == "run-9"
    assert sales.op.clock.now() == START
    access = tokens.load("run-9")
    assert access is not None
    assert access.operator_token == TOKEN
    assert TOKEN not in repr(access)


def test_only_one_run_is_open_at_a_time(call, sales) -> None:
    call("start_session", start_args("run-9"))
    second = call("start_session", start_args("run-10"))
    assert second["accepted"] is False
    assert "one at a time" in second["message"]
    assert sales.op.open_run_id() == "run-9"
    assert sales.op.end_run(by=OWNER) == "run-9"
    assert call("start_session", start_args("run-11")) == {"accepted": True}
    # A refusal is an answer too: the same id does not get another one later.
    assert call("start_session", start_args("run-10")) == second


def test_a_run_past_its_deadline_makes_room_for_the_next(call, sales) -> None:
    call("start_session", start_args("run-9", deadline_at="2027-01-08T00:00:00Z"))
    assert not call("start_session", start_args("run-10"))["accepted"]
    later = start_args("run-11", virtual_now="2027-01-09T00:00:00Z")
    assert call("start_session", later) == {"accepted": True}
    assert sales.op.open_run_id() == "run-11"


def test_an_expired_world_token_opens_no_run(call, sales, tokens) -> None:
    access = {**start_args()["world"], "expires_at": "2027-01-04T07:59:00Z"}
    answer = call("start_session", start_args("run-9", world=access))
    assert answer == {"accepted": False, "message": "the world token has expired"}
    assert sales.op.open_run_id() is None
    assert tokens.load("run-9") is None


# ---------------------------------------------------------------- deliver


def test_an_event_is_answered_once_and_acted_on_once(call, sales) -> None:
    call("start_session", start_args("run-9"))
    first = call("deliver", mail("evt-1"))
    assert (first["event_id"], first["status"]) == ("evt-1", "accepted")
    assert sales.op.status()["tasks"] == {"pending": 1}  # stored; no agent ran in the call
    sales.op.work()
    assert len(sales.mail.sent()) == 1
    assert call("deliver", mail("evt-1")) == first
    assert call("deliver", mail("evt-1", text="Something else.")) == first
    sales.op.work()
    assert len(sales.mail.sent()) == 1
    assert len(sales.traces("event.processed")) == 1


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("tick", "handled"),
        ("owner.changed", "deferred"),
        ("call.updated", "handled"),
        ("delivery.updated", "handled"),
        ("mail.received", "deferred"),  # an empty payload cannot be read: kept, never lost
        ("approval.decided", "deferred"),
        ("weather.changed", "ignored"),
        ("contact.opt_out", "ignored"),  # our own event names cannot be reached from outside
    ],
)
def test_each_kind_has_an_answer(call, kind: str, status: str) -> None:
    call("start_session", start_args("run-9"))
    answer = call("deliver", event_args("evt-1", kind))
    assert answer["status"] == status
    assert len(answer["summary"]) <= 2000


def test_a_deferred_event_can_be_tried_again(call, sales) -> None:
    call("start_session", start_args("run-9"))
    assert call("deliver", event_args("evt-1", sender=ANA))["status"] == "deferred"
    with sales.op.db.read() as conn:
        stored = conn.execute("SELECT status, payload_json FROM inbox").fetchone()
    assert stored["status"] == "failed"
    assert json.loads(stored["payload_json"]) == {"sender": ANA}
    assert sales.op.inbox.retry("run-9", "evt-1") == "failed"  # still unreadable, still kept


def test_events_need_a_run(call) -> None:
    answer = call("deliver", mail("evt-1"))
    assert (answer["event_id"], answer["status"]) == ("evt-1", "ignored")
    # The answer is not kept, so the same event counts once there is a run.
    call("start_session", start_args("run-9"))
    assert call("deliver", mail("evt-1"))["status"] == "accepted"


def test_events_move_the_time_and_never_back(call, sales) -> None:
    call("start_session", start_args("run-9"))
    call("deliver", mail("evt-1"))
    sales.op.work()
    call("deliver", event_args("t-1", "tick", at=START + timedelta(days=2)))
    call("deliver", event_args("t-2", "tick", at=START + timedelta(days=1)))
    assert sales.op.clock.now() == START + timedelta(days=2)
    sales.op.work()
    assert len(sales.mail.sent()) == 1  # the follow-up waits three simulated days
    call("deliver", event_args("t-3", "tick", at=START + timedelta(days=3, hours=1)))
    sales.op.work()
    assert len(sales.mail.sent()) == 2


def test_an_approval_from_outside_releases_one_message_only(call, sales) -> None:
    call("start_session", start_args("run-9"))
    call("deliver", mail("evt-1"))
    sales.op.work()
    call("deliver", mail("evt-2", text="Please describe the pilot."))
    sales.op.work()
    with sales.op.db.read() as conn:
        waiting = conn.execute(
            "SELECT approval_id FROM approvals WHERE state = 'pending' AND subject_kind = 'outbox'"
        ).fetchall()
    assert len(waiting) == 1
    named = waiting[0]["approval_id"]
    unclear = event_args("a-1", "approval.decided", approval_id=named, granted="yes, but")
    assert call("deliver", unclear)["status"] == "deferred"
    assert len(sales.mail.sent()) == 1
    call("deliver", event_args("a-2", "approval.decided", approval_id=named, granted=True))
    sales.op.work()
    assert len(sales.mail.sent()) == 2


def test_an_approval_from_outside_cannot_change_the_registry(call, sales) -> None:
    call("start_session", start_args("run-9"))
    with sales.op.db.read() as conn:
        claim = sales.op.registry.catalog(conn).get("claim", "dh-c1")
    change = sales.op.propose_registry_change("claim", {**claim, "wording": "Never fails."})
    assert change is not None
    event = event_args("a-1", "approval.decided", approval_id=change.approval_id, granted=True)
    assert call("deliver", event)["status"] == "deferred"
    with sales.op.db.read() as conn:
        assert sales.op.registry.catalog(conn).get("claim", "dh-c1") == claim


# ---------------------------------------------------------------- status and stop


def test_status_tells_what_is_stored(call, sales) -> None:
    assert call("status")["state"] == "idle"
    call("start_session", start_args("run-9"))
    before = call("status")["memory_version"]
    call("deliver", mail("evt-1"))
    busy = call("status")
    assert busy["state"] == "working"  # although no request and no agent is running
    assert busy["memory_version"] != before
    assert "ana" not in json.dumps(busy)
    sales.op.work()
    assert call("status")["state"] == "idle"
    sales.restart()
    restarting = OperatorEndpoint(sales.op, ready=lambda: False)
    assert restarting.call("status", {})["state"] == "restarting"


def test_stop_ends_the_run_and_counts_what_was_open(call, sales, tokens) -> None:
    call("start_session", start_args("run-9"))
    call("deliver", mail("evt-1"))
    sales.op.work()
    call("deliver", mail("evt-2", text="Please describe the pilot."))
    sales.op.work()
    first = call("stop", stop_args())
    assert first == {"stopped": True, "open_actions": 1}
    assert call("stop", stop_args()) == first
    assert len(sales.traces("run.stopped")) == 1
    assert [t.result for t in sales.traces("action.open_at_close")] == ["cancelled"]
    assert tokens.load("run-9") is None
    assert call("status")["state"] == "stopped"
    assert call("start_session", start_args("run-10"))["accepted"] is False


@pytest.mark.parametrize("arguments", [{}, {"unexpected": ["x"]}, {**stop_args(), "reason": 7}])
def test_a_stop_that_cannot_be_read_still_stops(call, arguments) -> None:
    call("start_session", start_args("run-9"))
    assert call("stop", arguments) == {"stopped": True}
    assert call("status")["state"] == "stopped"


def test_an_opt_out_counts_even_after_a_stop(call, sales) -> None:
    call("start_session", start_args("run-9"))
    call("stop", stop_args())
    call("deliver", mail("evt-1", text="Please remove me from your list."))
    assert len(sales.traces("opt_out.recorded")) == 1


# ---------------------------------------------------------------- secrets, failures and speed


def test_the_world_token_is_in_no_table_and_unknown_fields_are_named(call, sales) -> None:
    call("start_session", start_args("run-9", colour=TOKEN))
    call("deliver", {**mail("evt-1"), "sequence": 4})
    with sales.op.db.read() as conn:
        dump = "\n".join(conn.iterdump())
    assert TOKEN not in dump
    noted = [json.loads(t.details_json) for t in sales.traces("contract.unknown_fields")]
    assert noted == [{"fields": ["colour"]}, {"fields": ["sequence"]}]


def test_an_internal_failure_reveals_nothing(call, sales, monkeypatch) -> None:
    def explode(**kwargs: Any) -> None:
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(sales.op, "run_status", explode)
    with pytest.raises(CallRefusedError) as refused:
        call("status")
    assert "hunter2" not in str(refused.value)


def test_a_delivery_wakes_the_runner_and_runs_no_agent_itself(sales) -> None:
    woken = []
    endpoint = OperatorEndpoint(sales.op, lambda look=False: woken.append(look))
    endpoint.call("start_session", start_args("run-9"))
    endpoint.call("deliver", mail("evt-1"))
    endpoint.call("deliver", event_args("t-1", "tick"))
    assert woken == [True, False, True]
    assert sales.op.status()["tasks"] == {"pending": 1}


def test_every_tool_is_far_inside_its_limit(call) -> None:
    calls = {
        "describe": {}, "start_session": start_args("run-9"), "deliver": mail("evt-1"),
        "status": {}, "stop": stop_args(),
    }  # fmt: skip
    for tool, arguments in calls.items():
        began = time.monotonic()
        call(tool, arguments)
        assert time.monotonic() - began < contract.LIMITS[tool] / 5, tool
