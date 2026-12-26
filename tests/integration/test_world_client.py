"""Calls into the world, against a mock MCP server on this machine. Its tools are invented: this
shows how the client behaves, not that it fits the real world, whose tools nobody has described."""

import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters.cli import World
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.mapping import MappingError, load_map
from fieldline_operator.adapters.simhours.world import (
    WorldAccess,
    WorldAnswerError,
    WorldClient,
    WorldNotCalledError,
)
from fieldline_operator.config import Settings
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.ports.orders import OrderRefusedError, PilotOrder
from fieldline_operator.runtime import Operator
from simhours import MAP, START, TOKEN, MockWorld, event_args, mock_world, start_args, stop_args

ANA = "ana@acme.sim.test"
NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice."
)
MAIL = {"to": ANA, "body": "Hello", "dedupe": "key-1"}
FIND = {"dedupe": "key-1"}


@pytest.fixture
def world() -> Iterator[MockWorld]:
    with mock_world() as running:
        yield running


@pytest.fixture(params=["a session per call", "one open session"])
def client_for(request) -> Iterator[Callable[..., WorldClient]]:
    """Both ways have to be equally careful about what may have happened."""
    made: list[WorldClient] = []

    def make(world: MockWorld, **changes: Any) -> WorldClient:
        made.append(_client(world, keep_open=request.param == "one open session", **changes))
        return made[-1]

    yield make
    for client in made:
        client.close()


def _client(world: MockWorld, **changes: Any) -> WorldClient:
    access = WorldAccess(world.url, changes.pop("token", TOKEN), START + timedelta(days=30))
    changes.setdefault("timeout_s", 2.0)
    return WorldClient(
        lambda: access,
        changes.pop("stopped", lambda: False),
        changes.pop("now", lambda: START),
        **changes,
    )


# ---------------------------------------------------------------- one call


def test_a_write_and_a_lookup(world, client_for) -> None:
    client = client_for(world)
    assert client.write("mock_post_mail", MAIL) == {"mail": {"id": "w-1"}}
    assert client.read("mock_find_mail", FIND) == {"mail": {"id": "w-1"}}


def _malformed(value: Any) -> Callable[[str, Any], Any]:
    return lambda tool, found: value


@pytest.mark.parametrize("answer", ["not json", "[1, 2]", '"text"', ""])
def test_a_malformed_answer_leaves_the_outcome_open(world, client_for, answer: str) -> None:
    world.answer = _malformed(answer)
    with pytest.raises(WorldAnswerError):
        client_for(world).write("mock_post_mail", MAIL)
    assert len(world.sent) == 1  # it did act: so "not sent" would have been a lie


@pytest.mark.parametrize("status", [401, 403, 404, 429])
def test_a_refusal_before_the_tool_ran_is_certain(world, client_for, status: int) -> None:
    world.status = status
    with pytest.raises(WorldNotCalledError, match=str(status)):
        client_for(world).write("mock_post_mail", MAIL)
    assert world.calls == []


def test_a_server_error_during_a_call_leaves_the_outcome_open(world, client_for) -> None:
    def fail(tool: str, found: Any) -> Any:
        raise RuntimeError(f"secret {TOKEN}")

    world.answer = fail
    with pytest.raises(WorldAnswerError) as doubt:
        client_for(world).write("mock_post_mail", MAIL)
    assert TOKEN not in str(doubt.value)


def test_nobody_listening_means_not_sent(world, client_for) -> None:
    world.stop()
    with pytest.raises(WorldNotCalledError):
        client_for(world).write("mock_post_mail", MAIL)


def test_a_timeout_leaves_the_outcome_open(world, client_for) -> None:
    world.before = lambda tool: time.sleep(1.5)
    began = time.monotonic()
    with pytest.raises(WorldAnswerError):
        client_for(world, timeout_s=0.7).write("mock_post_mail", MAIL)
    assert time.monotonic() - began < 1.4


def test_reads_are_repeated_a_few_times_and_writes_never(world, client_for) -> None:
    world.answer = _malformed("not json")
    client = client_for(world)
    with pytest.raises(WorldAnswerError):
        client.read("mock_find_mail", FIND)
    with pytest.raises(WorldAnswerError):
        client.write("mock_post_mail", MAIL)
    assert world.calls == ["mock_find_mail"] * 3 + ["mock_post_mail"]


def test_an_expired_token_is_not_used(world, client_for) -> None:
    client = client_for(world, now=lambda: START + timedelta(days=31))
    with pytest.raises(WorldNotCalledError, match="expired"):
        client.write("mock_post_mail", MAIL)
    assert world.calls == []


def test_no_write_begins_after_a_stop_and_a_stop_waits_for_one(world, client_for) -> None:
    stopped, inside = threading.Event(), threading.Event()

    def slow(tool: str) -> None:
        inside.set()
        time.sleep(0.4)

    world.before = slow
    client = client_for(world, stopped=stopped.is_set)
    writer = threading.Thread(target=client.write, args=("mock_post_mail", MAIL))
    writer.start()
    assert inside.wait(5)
    stopped.set()
    assert client.quiesce(0.01) is False
    assert client.quiesce(5) is True
    assert len(world.sent) == 1
    writer.join()
    with pytest.raises(WorldNotCalledError, match="stopped"):
        client.write("mock_post_mail", MAIL)
    assert len(world.sent) == 1


# ---------------------------------------------------------------- one session for many calls


@pytest.fixture
def kept(world) -> Iterator[WorldClient]:
    client = _client(world, keep_open=True)
    yield client
    client.close()


def opened(world: MockWorld) -> int:
    return world.requests.count("initialize")


def test_many_calls_open_one_session(world, kept) -> None:
    for number in range(5):
        kept.write("mock_post_mail", {**MAIL, "dedupe": f"key-{number}"})
    assert len(world.sent) == 5
    assert opened(world) == 1


def test_a_call_after_a_failed_one_opens_a_new_session(world, kept) -> None:
    world.before = lambda tool: time.sleep(1.0)
    slow = _client(world, keep_open=True, timeout_s=0.5)
    with pytest.raises(WorldAnswerError):
        slow.write("mock_post_mail", MAIL)
    world.before = lambda tool: None
    until = time.monotonic() + 5
    while not world.sent and time.monotonic() < until:  # the service works on without us
        time.sleep(0.05)
    assert slow.read("mock_find_mail", FIND) == {"mail": {"id": "w-1"}}
    assert opened(world) == 2
    slow.close()


def test_a_service_that_was_away_is_found_again(world, kept) -> None:
    kept.write("mock_post_mail", MAIL)
    world.stop()
    with pytest.raises((WorldNotCalledError, WorldAnswerError)):
        kept.write("mock_post_mail", {**MAIL, "dedupe": "key-2"})
    world.start()
    assert kept.read("mock_find_mail", FIND) == {"mail": {"id": "w-1"}}
    assert len(world.sent) == 1


def test_a_dead_session_costs_no_call_that_never_ran(world, kept) -> None:
    kept.write("mock_post_mail", MAIL)
    world.refuse_once = 404  # as a server says that it does not know the session any more
    kept.write("mock_post_mail", {**MAIL, "dedupe": "key-2"})
    assert [m["key"] for m in world.sent] == ["key-1", "key-2"]


def test_another_run_never_uses_the_session_of_the_first(world) -> None:
    token = [TOKEN]
    client = WorldClient(
        lambda: WorldAccess(world.url, token[0], START + timedelta(days=30)),
        lambda: False, lambda: START, timeout_s=2.0, keep_open=True,
    )  # fmt: skip
    client.write("mock_post_mail", MAIL)
    token[0] = "another-token"
    with pytest.raises(WorldNotCalledError, match="401"):
        client.write("mock_post_mail", {**MAIL, "dedupe": "key-2"})
    client.close()


def test_closing_does_not_wait_for_an_answer(world) -> None:
    inside = threading.Event()

    def slow(tool: str) -> None:
        inside.set()
        time.sleep(1.5)

    world.before = slow
    client = _client(world, keep_open=True, timeout_s=10.0)
    seen: list[Exception] = []

    def write() -> None:
        try:
            client.write("mock_post_mail", MAIL)
        except RuntimeError as exc:
            seen.append(exc)

    writer = threading.Thread(target=write)
    writer.start()
    assert inside.wait(5)
    began = time.monotonic()
    client.close()
    writer.join(5)
    assert time.monotonic() - began < 1.0
    assert isinstance(seen[0], WorldAnswerError)  # it may have happened


def test_a_call_outlasts_a_documented_fault_and_still_ends_before_a_stop() -> None:
    from fieldline_operator import runtime
    from fieldline_operator.adapters.simhours import endpoint
    from fieldline_operator.adapters.simhours import world as module

    longest_fault, for_a_stop = 10.0, 15.0  # `real_ms` of tool.latency_window; contract v1
    waits = (endpoint.STOP_BUDGET_S, runtime.STOP_WAIT_S)
    assert longest_fault + 1 < module.CALL_TIMEOUT_S < min(waits)
    assert max(waits) + 2 < for_a_stop


def test_a_look_that_took_too_long_is_not_repeated_at_once(world) -> None:
    def slow(tool: str) -> None:
        time.sleep(0.6)

    world.before = slow
    client = _client(world, keep_open=True, timeout_s=0.3)
    with pytest.raises(WorldAnswerError):
        client.read("mock_find_mail", FIND)
    client.close()
    assert len(world.calls) <= 1


def test_a_question_does_not_hold_up_a_stop(world, monkeypatch) -> None:
    """A person takes 20 seconds to answer, and a stop has 15. A question changes nothing."""
    from fieldline_operator.adapters.simhours import world as module

    monkeypatch.setitem(module.PATIENCE, "mock_find_mail", 5.0)
    inside = threading.Event()

    def slow(tool: str) -> None:
        inside.set()
        time.sleep(0.6)

    world.before = slow
    client = _client(world, keep_open=True, timeout_s=0.3)  # its own patience is longer
    asked: list[Any] = []
    asker = threading.Thread(target=lambda: asked.append(client.write("mock_find_mail", FIND)))
    asker.start()
    assert inside.wait(5)
    assert client.quiesce(0.05) is True
    asker.join(5)
    assert asked == [{"mail": {"id": None}}]  # it was answered in the end
    client.close()


# ---------------------------------------------------------------- the map


@pytest.mark.parametrize(
    "text",
    [
        "tools: {}",
        "tools: {send_message: {tool: x}}",
        "tools: {send_message: {tool: x, arguments: {a: token}, result: id}}",
        "events: {mail.received: {surname: x}}",
        "a: [",
    ],
)
def test_a_map_that_says_something_unknown_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "map.yaml"
    path.write_text(text)
    with pytest.raises(MappingError):
        load_map(path)


# ---------------------------------------------------------------- the operator in a world


class InWorld:
    """The operator in `simhours` mode, wired by the same code as the command line."""

    def __init__(self, settings: Settings, world: MockWorld, clock: Any) -> None:
        self.settings, self.world, self.clock = settings, world, clock
        self._open()

    def _open(self) -> None:
        wiring = World(self.settings, self.clock)
        self.op = Operator(
            self.settings,
            wiring.mail,
            clock=self.clock,
            orders=wiring.orders,
            event_fields=wiring.mapping.events,
        )
        wiring.connect(self.op)
        assert wiring.client is not None
        self.recovered = self.op.start()
        self.endpoint = OperatorEndpoint(
            self.op, tokens=wiring.tokens, quiesce=wiring.client.quiesce
        )
        self.call = self.endpoint.call

    def restart(self) -> None:
        self.op.close()
        self._open()

    def mail(self, event_id: str, text: str = NEED) -> None:
        self.call("deliver", event_args(event_id, from_address=ANA, from_name="Ana", text=text))

    def outbox(self) -> list[tuple[str, str]]:
        with self.op.db.read() as conn:
            return [
                (r["state"], r["last_reason"])
                for r in conn.execute("SELECT state, last_reason FROM outbox ORDER BY rowid")
            ]

    def notes(self) -> list[str]:
        with self.op.db.read() as conn:
            return [kind for kind, _, _ in repo.list_notifications(conn)]


@pytest.fixture
def inside(world, sales_settings, clock, tmp_path) -> Iterator[InWorld]:
    path = tmp_path / "map.yaml"
    path.write_text(MAP)
    settings = Settings(
        home=sales_settings.home,
        registry_dir=sales_settings.registry_dir,
        reply_review="unclear_only",
        mode="simhours",
        map_file=path,
    )
    running = InWorld(settings, world, clock)
    running.call("start_session", start_args("run-9", world=world.access()))
    yield running
    running.op.close()


def test_an_event_ends_in_one_message_in_the_world(inside, world) -> None:
    inside.mail("evt-1")
    inside.op.work()
    assert [m["to"] for m in world.sent] == [ANA]
    assert [state for state, _ in inside.outbox()] == ["sent"]


def test_an_unknown_outcome_is_looked_up_and_never_repeated(inside, world) -> None:
    world.answer = lambda tool, found: "lost" if tool == "mock_post_mail" else _found(found)
    inside.mail("evt-1")
    inside.op.work(reconcile=False)
    assert [state for state, _ in inside.outbox()] == ["uncertain"]
    inside.op.beat()
    assert inside.outbox() == [("sent", "found at the service")]
    assert world.calls == ["mock_post_mail", "mock_find_mail"]


def _found(found: Any) -> Any:
    return {"mail": {"id": found.get("ref")}}


def test_a_message_that_never_arrives_is_not_sent_for_ever(inside, world) -> None:
    """Every answer is lost, and every lookup says that there is no such message."""
    world.answer = lambda tool, found: "lost" if tool == "mock_post_mail" else _found({})
    inside.mail("evt-1")
    for _ in range(6):
        inside.op.work()
        inside.op.beat()
    assert world.calls.count("mock_post_mail") == 3
    assert inside.outbox() == [("failed", "never arrived in 3 attempts")]


def test_a_network_that_comes_back(inside, world) -> None:
    """The first attempts reach nobody. Nothing is lost and nothing is sent twice."""
    world.stop()
    inside.mail("evt-1")
    inside.op.work()
    assert world.sent == []
    assert inside.outbox()[0][0] == "approved"
    world.start()
    inside.op.beat()
    inside.op.work()
    assert len(world.sent) == 1
    assert inside.outbox()[0][0] == "sent"


def test_a_network_that_stays_away_ends_in_a_failure_not_a_loop(inside, world) -> None:
    world.stop()
    inside.mail("evt-1")
    for _ in range(6):
        inside.op.work()
        inside.op.beat()
    state, reason = inside.outbox()[0]
    assert (state, "after 3 attempts" in reason) == ("failed", True)


def test_a_token_that_expires_during_the_run_stops_writes(inside, world, clock) -> None:
    """Expired on both clocks: the run's own time and the real one."""
    end = START + timedelta(days=200)
    clock.time = end
    inside.call("deliver", event_args("t-1", "tick", at=end))
    inside.mail("evt-1")
    inside.op.work()
    assert world.calls == []
    assert "sent" not in {state for state, _ in inside.outbox()}


def test_a_token_the_world_no_longer_takes_is_a_failure_the_owner_sees(inside, world) -> None:
    world.status = 401
    inside.mail("evt-1")
    for _ in range(4):
        inside.op.work()
    assert inside.outbox()[0][0] == "failed"
    assert inside.notes()


def test_a_stop_during_a_write_waits_and_nothing_follows(inside, world) -> None:
    writing = threading.Event()

    def slow(tool: str) -> None:
        writing.set()
        time.sleep(0.4)

    world.before = slow
    inside.mail("evt-1")
    worker = threading.Thread(target=inside.op.work)
    worker.start()
    assert writing.wait(20)
    assert inside.call("stop", stop_args())["stopped"] is True
    before = len(world.calls)
    worker.join()
    inside.restart()
    inside.op.work()
    inside.op.beat()
    inside.op.resume(by="owner-dev", reason="checked")
    inside.op.work()
    writes = [c for c in world.calls[before:] if c == "mock_post_mail"]
    assert writes == []
    assert len(world.sent) == 1


def test_no_pilot_order_leaves_in_a_world(inside, world) -> None:
    """Contract v1 describes no order tool, so a local file must not pass for a delivery."""
    assert inside.op.outbox._orders is not None
    order = PilotOrder("k", "c", "delivery-harness", "factory_contract_v1", "Ana", "x", "r", "t")
    with pytest.raises(OrderRefusedError):
        inside.op.outbox._orders.place(order)


def test_the_token_is_only_in_its_private_file(inside, world, caplog) -> None:
    inside.mail("evt-1")
    world.answer = _malformed("lost")
    inside.op.work()
    inside.op.beat()
    holders = [
        path.relative_to(inside.settings.home)
        for path in inside.settings.home.rglob("*")
        if path.is_file() and TOKEN.encode() in path.read_bytes()
    ]
    assert [str(p.parent) for p in holders] == ["world"]
    private = inside.settings.home / holders[0]
    assert private.stat().st_mode & 0o077 == 0
    assert TOKEN not in caplog.text
    inside.call("stop", stop_args())
    assert not private.exists()
