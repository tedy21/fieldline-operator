"""The relay client against a local relay that follows the published rules: an item that was not
confirmed is offered again under the same message id, and the first reply counts."""

import json
import socket
import threading
import time
from contextlib import contextmanager
from typing import Any

import anyio
import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.responses import Response

from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.relay import (
    WORKERS,
    Recorder,
    RelayKeyRefusedError,
    answer,
    check_key,
    serve_relay,
)
from fieldline_operator.config import Settings
from fieldline_operator.persistence import repositories as repo
from simhours import event_args, start_args

KEY = "swrelay.v1.agent.synthetic-test-key"
Json = dict[str, Any]


class Relay:
    def __init__(self) -> None:
        self.queue: list[Json] = []
        self.replies: list[Json] = []
        self.acked: list[str] = []
        self.lose_replies = 0
        self.fail_requests = 0
        self.polls = self.most_polls = 0
        self.lock = threading.Lock()

    def offer(self, message_id: str, tool: str, args: Json, kind: str = "call") -> None:
        self.queue.append({"message_id": message_id, "kind": kind, "tool": tool, "args": args})

    def app(self) -> Any:
        mcp = FastMCP("relay", stateless_http=True, json_response=True)

        @mcp.tool()
        async def endpoint_inbox_next(wait_s: float = 20) -> dict[str, Any]:
            self.polls += 1
            self.most_polls = max(self.most_polls, self.polls)
            try:
                for _ in range(10):
                    with self.lock:
                        if self.queue:
                            return {"item": self.queue.pop(0)}
                    await anyio.sleep(0.02)
                return {"item": None}
            finally:
                self.polls -= 1

        @mcp.tool()
        def endpoint_inbox_ack(message_id: str) -> dict[str, Any]:
            self.acked.append(message_id)
            return {"acked": True}

        @mcp.tool()
        def endpoint_reply(
            message_id: str, output: Json | None = None, error: Json | None = None
        ) -> dict[str, Any]:
            if self.lose_replies:
                self.lose_replies -= 1
                raise RuntimeError("lost")
            self.replies.append({"message_id": message_id, "output": output, "error": error})
            return {"status": "accepted"}

        inner = mcp.streamable_http_app()

        async def guard(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                if dict(scope["headers"]).get(b"authorization") != f"Bearer {KEY}".encode():
                    return await Response(status_code=401)(scope, receive, send)
                if self.fail_requests:
                    self.fail_requests -= 1
                    return await Response(status_code=503)(scope, receive, send)
            return await inner(scope, receive, send)

        return guard


@contextmanager
def running(relay: Relay) -> Any:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(relay.app(), log_level="critical"))
        thread = threading.Thread(target=server.run, args=([sock],), daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.01)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        server.should_exit = True
        thread.join(5)


def serve(endpoint: OperatorEndpoint, relay: Relay, acks: int, **more: Any) -> None:
    async def until_done(url: str) -> None:
        with anyio.fail_after(15):
            async with anyio.create_task_group() as group:

                async def client() -> None:
                    await serve_relay(endpoint, KEY, url=url, pause_s=0.05, **more)

                group.start_soon(client)
                while len(relay.acked) < acks:
                    await anyio.sleep(0.02)
                group.cancel_scope.cancel()

    with running(relay) as url:
        anyio.run(until_done, url)


@pytest.fixture
def endpoint(sales) -> OperatorEndpoint:
    return OperatorEndpoint(sales.op)


def test_health_call_and_refusal(endpoint) -> None:
    relay = Relay()
    relay.offer("m1", "describe", {}, kind="health")
    relay.offer("m2", "start_session", start_args("run-9"))
    relay.offer("m3", "submit_order", {})
    serve(endpoint, relay, 3)
    got = {r["message_id"]: r for r in relay.replies}
    assert got["m1"]["output"]["contract"] == "operator"
    assert got["m2"]["output"]["accepted"] is True
    assert got["m3"]["error"] == {"code": "call_refused"}
    assert sorted(relay.acked) == ["m1", "m2", "m3"]
    assert relay.most_polls <= WORKERS


def test_an_answer_that_was_lost_is_given_again_and_the_event_counts_once(endpoint, sales) -> None:
    endpoint.call("start_session", start_args("run-9"))
    event = event_args("evt-1", from_address="ana@acme.sim.test", from_name="x", text="unsubscribe")
    relay = Relay()
    relay.lose_replies = 1
    relay.offer("m1", "deliver", event)
    relay.offer("m1", "deliver", event)
    serve(endpoint, relay, 1)
    assert [r["message_id"] for r in relay.replies] == ["m1"]
    assert relay.replies[0]["output"]["status"] == "handled"  # an opt-out is, at once
    with sales.op.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM inbox WHERE event_id='evt-1'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM odd_events").fetchone()[0] == 0


def test_it_connects_again_after_the_relay_failed(endpoint) -> None:
    relay = Relay()
    relay.fail_requests = 5
    relay.offer("m1", "describe", {}, kind="health")
    serve(endpoint, relay, 1)
    assert relay.acked == ["m1"]


def test_a_refused_key_ends_it_and_shows_nothing(endpoint, caplog) -> None:
    async def client(url: str) -> None:
        with anyio.fail_after(10):
            await serve_relay(endpoint, "swrelay.v1.agent.wrong", url=url, pause_s=0.05)

    with running(Relay()) as url, pytest.raises(RelayKeyRefusedError) as caught:
        anyio.run(client, url)
    assert "swrelay" not in str(caught.value) + caplog.text


def test_stop_is_carried_out(endpoint, sales) -> None:
    endpoint.call("start_session", start_args("run-9"))
    stop = {"stop_id": "s1", "reason": "test", "virtual_now": "2027-01-04T09:00:00Z"}
    assert answer(endpoint, {"kind": "call", "tool": "stop", "args": stop})["output"]["stopped"]
    assert sales.op.is_stopped()


@pytest.mark.parametrize(
    ("item", "code"),
    [
        ({"kind": "something new"}, "unsupported_kind"),
        ({"kind": "webhook", "type": "tick"}, "unreadable_item"),
        ({"kind": "webhook", "type": "tick", "body": {}}, "call_refused"),
        ({}, "unsupported_kind"),
        ({"kind": "call"}, "unreadable_item"),
        ({"kind": "call", "tool": "status", "args": "x"}, "unreadable_item"),
        ({"kind": "call", "tool": "deliver", "args": {}}, "call_refused"),
    ],
)
def test_an_item_that_cannot_be_carried_out_gets_an_error(endpoint, item: Json, code: str) -> None:
    assert answer(endpoint, item) == {"error": {"code": code}}


def _hook(run_id: str = "run-9", kind: str = "approval.decided", **data: Any) -> Json:
    """The form that the published protocol describes and that Sim Hours sent on 26 Dec 2026."""
    return {
        "message_id": "msg_1_evt_1.a1", "run_id": run_id, "kind": "webhook", "type": kind,
        "webhook_id": "msg_1_evt_1", "target": "webhook_url",
        "body": {"type": kind, "timestamp": "2026-12-26T02:32:33Z", "data": data},
    }  # fmt: skip


def test_a_webhook_is_taken_with_an_empty_answer_and_stored_once(endpoint, sales) -> None:
    endpoint.call("start_session", start_args("run-9"))
    for _ in range(3):  # Sim Hours repeats it under one id
        assert answer(endpoint, _hook(approval_id="ap_1", decision="rejected")) == {"output": {}}
    with sales.op.db.read() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT event_id, type FROM inbox")]
    assert rows == [("msg_1_evt_1", "approval.decided")]


def test_a_webhook_for_another_run_is_taken_and_not_stored(endpoint, sales) -> None:
    assert answer(endpoint, _hook()) == {"output": {}}  # no run at all
    endpoint.call("start_session", start_args("run-9"))
    assert answer(endpoint, _hook(run_id="run-8")) == {"output": {}}
    with sales.op.db.read() as conn:
        assert conn.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0


def test_a_webhook_cannot_name_an_event_of_our_own(endpoint, sales) -> None:
    endpoint.call("start_session", start_args("run-9"))
    answer(endpoint, _hook(kind="contact.opt_out", address="ana@acme.sim.test"))
    with sales.op.db.read() as conn:
        (kind,) = conn.execute("SELECT type FROM inbox").fetchone()
    assert kind == "undocumented:contact.opt_out"


def test_a_refused_delivery_still_counts_as_a_message(endpoint, sales) -> None:
    """The same rule as over HTTP: who wrote something unreadable is on hold."""
    endpoint.call("start_session", start_args("run-9"))
    bad = event_args("evt-1", from_address="ana@acme.sim.test", text="stop") | {"virtual_now": "?"}
    answer(endpoint, {"kind": "call", "tool": "deliver", "args": bad})
    with sales.op.db.read() as conn:
        assert repo.open_holds(conn) or repo.open_blocks(conn) or repo.open_pauses(conn)


def test_a_start_without_a_token_is_answered_and_not_an_error(endpoint) -> None:
    args = start_args("run-9")
    del args["world"]["operator_token"]
    reply = answer(endpoint, {"kind": "call", "tool": "start_session", "args": args})
    assert reply == {"output": {"accepted": False, "message": "world.operator_token is missing"}}


@pytest.mark.parametrize(
    ("token", "shown"), [(None, "<absent>"), ("", "<empty>"), ("tok-zq7w", "<removed>")]
)
def test_the_record_says_if_a_token_came(tmp_path, token: str | None, shown: str) -> None:
    """Our first record showed a removed token where none had come, and hid a failed check."""
    args = start_args("r")
    del args["world"]["operator_token"]
    if token is not None:
        args["world"]["operator_token"] = token
    Recorder(tmp_path / "r.jsonl")({"message_id": "m", "args": args}, {"output": {}})
    row = json.loads((tmp_path / "r.jsonl").read_text(encoding="utf-8"))
    assert row["operator_token"] == shown
    assert row["item"]["args"]["world"].get("operator_token", "<absent>") == shown
    assert "zq7w" not in str(row)


def test_the_record_hides_a_token_that_comes_in_another_place(tmp_path) -> None:
    world = {
        "mcp_url": "https://x.invalid",
        "headers": {"Authorization": "Bearer tok-zq7w"},
        "doors": [{"run_token": "tok-zq7w", "token_expires_at": "2027-01-04T08:00:00Z"}],
    }
    Recorder(tmp_path / "r.jsonl")({"message_id": "m", "args": {"world": world}}, {})
    text = (tmp_path / "r.jsonl").read_text(encoding="utf-8")
    assert "zq7w" not in text
    kept = json.loads(text)["item"]["args"]["world"]
    assert kept["headers"] == {"Authorization": "<removed>"}
    assert kept["doors"] == [{"run_token": "<removed>", "token_expires_at": "2027-01-04T08:00:00Z"}]


def test_the_record_is_private_and_holds_no_token(endpoint, tmp_path) -> None:
    path = tmp_path / "relay" / "items.jsonl"
    item = {"message_id": "m1", "kind": "call", "tool": "start_session", "args": start_args("r")}
    token = item["args"]["world"]["operator_token"]
    Recorder(path)(item, {"output": {}})
    text = path.read_text(encoding="utf-8")
    assert token not in text
    assert json.loads(text)["item"]["args"]["run_id"] == "r"
    assert path.stat().st_mode & 0o077 == 0
    assert item["args"]["world"]["operator_token"] == token


@pytest.mark.parametrize("key", ["", "whsec_abc", "swrelay.v1.a b", "swrelay.v1.a\n"])
def test_a_wrong_key_is_refused_before_anything_starts(key: str) -> None:
    with pytest.raises(ValueError, match="must start with swrelay"):
        check_key(key)


def test_the_key_is_not_shown_with_the_settings() -> None:
    assert KEY not in repr(Settings.from_env({"SIMHOURS_RELAY_KEY": KEY}))
