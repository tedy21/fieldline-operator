"""The signed factory client where the real harness cannot be made to misbehave."""

import contextlib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolResult, TextContent, Tool
from standardwebhooks import Webhook, WebhookVerificationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from fieldline_operator.adapters.vdh_factory_v1.channel import UnknownOrderError
from fieldline_operator.adapters.vdh_factory_v1.client import FactoryHttpClient, load_world
from fieldline_operator.adapters.wire import NoAnswerError, NotRunError
from fieldline_operator.config import ConfigError, Settings
from fieldline_operator.ports.mail import NotSentError
from fieldline_operator.ports.orders import OrderRefusedError
from simhours import SECRET, LocalServer, free_port

Json = dict[str, Any]
ORDER = {"order_id": "o-1"}
OTHER_SECRET = "whsec_" + "b3RoZXIgc2VjcmV0IGZvciB0ZXN0cw=="


class Factory:
    """Verifies signatures and answers whatever the test wants."""

    def __init__(self) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self.calls: list[str] = []
        self.version = "1"
        self.answer: Callable[[], Any] = lambda: {"accepted": True, "message": "ok"}
        self.seen = lambda tool: None

    def app(self) -> Starlette:
        server: Server[Any, Any] = Server("factory")

        @server.list_tools()
        async def list_tools() -> list[Tool]:
            names = ("describe", "submit_order", "order_status")
            return [Tool(name=name, inputSchema={"type": "object"}) for name in names]

        @server.call_tool(validate_input=False)
        async def call_tool(name: str, arguments: Json) -> Any:
            self.calls.append(name)
            self.seen(name)
            return {"contract_version": self.version} if name == "describe" else self.answer()

        manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True)

        class Guarded:
            async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
                request = Request(scope, receive)
                body = await request.body()

                async def again() -> Json:
                    return {"type": "http.request", "body": body, "more_body": False}

                try:
                    Webhook(SECRET).verify(body, dict(request.headers))
                except (WebhookVerificationError, ValueError):
                    await Response(status_code=401)(scope, again, send)
                    return
                await manager.handle_request(scope, again, send)

        @asynccontextmanager
        async def lifespan(app: Starlette) -> AsyncIterator[None]:
            async with manager.run():
                yield

        return Starlette(routes=[Route("/mcp", endpoint=Guarded())], lifespan=lifespan)


@pytest.fixture
def factory() -> Iterator[Factory]:
    running = Factory()
    with contextlib.closing(LocalServer(running.app(), running.port)):
        yield running


def client(factory: Factory, secret: str = SECRET, stopped: Any = lambda: False) -> Any:
    return FactoryHttpClient(factory.url, secret, stopped)


def test_an_order_asks_for_the_contract_first(factory: Factory) -> None:
    assert client(factory).submit_order(ORDER) == {"accepted": True, "message": "ok"}
    assert factory.calls == ["describe", "submit_order"]


def test_another_contract_version_gets_no_order(factory: Factory) -> None:
    factory.version = "2"
    with pytest.raises(OrderRefusedError, match="version 1"):
        client(factory).submit_order(ORDER)
    assert factory.calls == ["describe"]


def test_a_stop_while_we_ask_keeps_the_order_here(factory: Factory) -> None:
    stops: list[str] = []
    factory.seen = stops.append
    with pytest.raises(NotSentError, match="stopped"):
        client(factory, stopped=lambda: bool(stops)).submit_order(ORDER)
    assert factory.calls == ["describe"]


def test_a_wrong_secret_certainly_ordered_nothing(factory: Factory) -> None:
    with pytest.raises(NotRunError, match="401") as failure:
        client(factory, OTHER_SECRET).submit_order(ORDER)
    assert OTHER_SECRET not in str(failure.value)
    assert factory.calls == []


def text(said: str, *, error: bool) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=said)], isError=error)


@pytest.mark.parametrize("answer", [text("database locked", error=True), text("?", error=False)])
def test_an_unclear_answer_is_not_taken_for_no_order(factory: Factory, answer: Any) -> None:
    """The outbox then looks the order up. Only `NotSentError` would let it send again."""
    factory.answer = lambda: answer
    with pytest.raises(NoAnswerError):
        client(factory).submit_order(ORDER)
    with pytest.raises(NoAnswerError):
        client(factory).order_status("o-1")


def test_only_this_unknown_order_counts_as_unknown(factory: Factory) -> None:
    def says(said: str) -> None:
        factory.answer = lambda: text(said, error=True)

    says("Error executing tool order_status: unknown order_id o-1")
    with pytest.raises(UnknownOrderError):
        client(factory).order_status("o-1")
    says("unknown tenant")
    with pytest.raises(NoAnswerError):
        client(factory).order_status("o-1")


def test_a_factory_that_is_not_there_does_not_end_the_order() -> None:
    """`NotSentError` would: the outbox gives up after three of them."""
    absent = FactoryHttpClient(f"http://127.0.0.1:{free_port()}/mcp", SECRET, lambda: False)
    with pytest.raises(NotRunError):
        absent.submit_order(ORDER)


# ---------------------------------------------------------------- settings

VDH = {
    "FIELDLINE_FACTORY": "vdh",
    "VDH_FRONTDOOR_URL": "https://factory.invalid/mcp",
    "VDH_WEBHOOK_SECRET": SECRET,
    "VDH_WORLD_FILE": "world.yaml",
}


def test_the_factory_is_off_until_every_setting_is_there() -> None:
    assert Settings.from_env({}).factory == "simulated"
    assert SECRET not in repr(Settings.from_env(VDH))
    for name in ("VDH_FRONTDOOR_URL", "VDH_WEBHOOK_SECRET", "VDH_WORLD_FILE"):
        with pytest.raises(ConfigError, match=name):
            Settings.from_env({**VDH, name: ""})
    with pytest.raises(ConfigError, match="not known"):
        Settings.from_env({**VDH, "FIELDLINE_FACTORY": "real"})


def test_tokens_never_travel_without_tls_and_never_lie_open(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="https"):
        FactoryHttpClient("http://factory.example/mcp", SECRET, lambda: False)
    path = tmp_path / "world.yaml"
    path.write_text(yaml.safe_dump({"mcp_url": "x", "factory_token": "tok-1", "app_token": "t"}))
    path.chmod(0o644)
    with pytest.raises(ConfigError, match="chmod 600"):
        load_world(path)
    path.chmod(0o600)
    assert load_world(path)["factory_token"] == "tok-1"  # noqa: S105 - fake
    path.write_text("factory_token: tok-1")
    with pytest.raises(ConfigError, match="needs mcp_url") as failure:
        load_world(path)
    assert "tok-1" not in str(failure.value)
