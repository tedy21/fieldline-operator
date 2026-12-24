"""Streamable HTTP with Standard Webhooks. Requests are signed by the reference library."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.http_server import MAX_BODY, build_app
from fieldline_operator.adapters.wire import load_webhook
from simhours import (
    SECRET,
    LocalServer,
    event_args,
    free_port,
    signed,
    start_args,
    stop_args,
    tool_call,
)

pytestmark = pytest.mark.security


@contextmanager
def serving(sales: Any) -> Iterator[httpx.Client]:
    port = free_port()
    server = LocalServer(build_app(OperatorEndpoint(sales.op), SECRET, sales.op.db), port)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as opened:
            yield opened
    finally:
        server.close()


@pytest.fixture
def client(sales) -> Iterator[httpx.Client]:
    with serving(sales) as opened:
        yield opened


def post(client: httpx.Client, body: bytes, **how: Any) -> Any:
    return client.post("/mcp", content=body, headers=signed(body, **how))


def answer(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()["result"]["structuredContent"]


def test_a_signed_call_is_answered(client) -> None:
    assert answer(post(client, tool_call("describe", {})))["contract"] == "operator"


@pytest.mark.parametrize("missing", ["webhook-id", "webhook-timestamp", "webhook-signature"])
def test_a_call_without_a_full_signature_is_refused(client, missing: str) -> None:
    body = tool_call("stop", stop_args())
    headers = {k: v for k, v in signed(body).items() if k != missing}
    assert client.post("/mcp", content=body, headers=headers).status_code == 401


@pytest.mark.parametrize("changed", ["body", "id", "time", "signature"])
def test_a_forged_call_is_refused_and_changes_nothing(client, sales, changed: str) -> None:
    body = tool_call("start_session", start_args("run-9"))
    headers = signed(body)
    if changed == "body":
        body = tool_call("start_session", start_args("run-8"))
    elif changed == "id":
        headers["webhook-id"] = "msg_other"
    elif changed == "time":
        headers["webhook-timestamp"] = str(int(headers["webhook-timestamp"]) + 1)
    else:
        headers["webhook-signature"] = "v1,AAAA"
    refused = client.post("/mcp", content=body, headers=headers)
    assert (refused.status_code, refused.json()) == (401, {"error": "unauthorized"})
    assert sales.op.open_run_id() is None


@pytest.mark.parametrize(("seconds", "status"), [(-330, 401), (330, 401), (-270, 200), (270, 200)])
def test_a_signature_is_valid_for_five_minutes(client, seconds: int, status: int) -> None:
    at = datetime.now(UTC) + timedelta(seconds=seconds)
    assert post(client, tool_call("describe", {}), at=at).status_code == status


def test_a_replayed_webhook_id_never_acts_twice(client, sales) -> None:
    answer(post(client, tool_call("start_session", start_args("run-9"))))
    event = event_args("evt-1", from_address="ana@acme.sim.test", text="Hello, tell me more.")
    first = answer(post(client, tool_call("deliver", event), webhook_id="msg_1"))
    # The caller's own retry: same id, same call, only a new JSON-RPC id.
    assert answer(post(client, tool_call("deliver", event, 2), webhook_id="msg_1")) == first
    # The same id on a different call is refused, although it is signed.
    other = post(client, tool_call("stop", stop_args()), webhook_id="msg_1")
    assert (other.status_code, other.json()) == (409, {"error": "conflict"})
    assert not sales.op.is_stopped()
    # A new webhook-id with a known event_id: the contract's own id decides.
    assert answer(post(client, tool_call("deliver", event), webhook_id="msg_2")) == first
    assert len(sales.traces("event.processed")) == 1


def test_a_replay_is_refused_after_a_restart_too(sales) -> None:
    for expected, body in (
        (200, tool_call("describe", {})),
        (409, tool_call("stop", stop_args())),
    ):
        with serving(sales) as client:
            assert post(client, body, webhook_id="msg_1").status_code == expected
        sales.restart()


def test_an_oversized_body_is_refused_before_it_is_parsed(client) -> None:
    assert post(client, b"x" * (MAX_BODY + 1)).status_code == 413


def test_a_signed_body_that_is_not_mcp_is_a_client_error(client) -> None:
    assert 400 <= post(client, b"not json").status_code < 500


def test_a_refused_call_is_an_mcp_tool_error(client) -> None:
    result = post(client, tool_call("deliver", {"event_id": "x"})).json()["result"]
    assert result["isError"] is True
    assert "invalid arguments" in json.dumps(result)


@pytest.mark.parametrize("secret", ["", "plain-secret", "whsec_", "whsec_not*base64"])
def test_a_bad_secret_is_refused_at_start_without_showing_it(secret: str) -> None:
    with pytest.raises(ValueError, match="the endpoint secret") as refused:
        load_webhook(secret)
    assert "plain" not in str(refused.value)
    assert "base64" not in str(refused.value)
