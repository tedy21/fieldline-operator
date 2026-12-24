"""The world in a browser, on this machine only.

It listens on 127.0.0.1 and nowhere else. Another web page cannot steer it: every change needs a
key that only our own page holds, and requests for another host name are refused.
"""

import secrets
import threading
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from fieldline_operator.adapters.simhours.endpoint import CallRefusedError
from fieldline_operator.runtime import AlreadyRunningError
from fieldline_world import scenarios
from fieldline_world.people import delta
from fieldline_world.state import LABEL, Json, WorldError, WorldStateStore
from fieldline_world.view import snapshot
from fieldline_world.world import LocalWorld

HOST = "127.0.0.1"
PAGE = Path(__file__).with_name("page.html")
MAX_STEP = timedelta(days=7)  # so that the page can always be used again soon


class Desk:
    """One world, one change at a time."""

    def __init__(self, home: Path) -> None:
        self._home = home
        self._lock = threading.Lock()
        self._world: LocalWorld | None = None
        store = WorldStateStore(home)
        if store.exists:
            if store.load().factory != "simulated":
                raise WorldError("the page only steers worlds with the simulated factory")
            self._world = LocalWorld(home)

    def close(self) -> None:
        with self._lock:
            if self._world:
                self._world.close()
                self._world = None

    def look(self) -> Json:
        with self._lock:
            return self._look()

    def _look(self) -> Json:
        known = [{"id": s["id"], "title": s["title"]} for s in scenarios.load().values()]
        world = snapshot(self._world) if self._world else None
        return {"label": LABEL, "scenarios": known, "world": world}

    def act(self, name: str, wanted: Json) -> Json:
        actions: dict[str, Callable[[LocalWorld, Json], object]] = {
            "advance": _advance,
            "mail": lambda w, a: w.write_mail(str(a["from"]).strip(), str(a["text"])),
            "decide": _decide,
            "review": _review,
            "price": _price,
            "stop": lambda w, a: w.stop("the stop button on the local page"),
            "restart": lambda w, a: w.restart(),
        }
        with self._lock:
            if name == "new":
                self._new(wanted)
            elif name not in actions:
                raise WorldError("there is no such action")
            elif self._world is None:
                raise WorldError("there is no world yet: start one first")
            else:
                actions[name](self._world, wanted)
            return self._look()

    def _new(self, wanted: Json) -> None:
        scenario = (
            scenarios.from_seed(int(wanted["seed"]), int(wanted.get("people", 12)))
            if wanted.get("seed")
            else scenarios.find(str(wanted["scenario"]))
        )
        store = WorldStateStore(self._home)
        if store.exists and wanted.get("replace") is not True:
            raise WorldError("this would delete the world you have")
        if self._world:
            self._world.close()
            self._world = None
        store.reset()
        owner = "you" if wanted.get("owner") == "you" else "auto"
        self._world = LocalWorld.create(self._home, scenario, owner=owner)
        self._world.run_until(self._world.now)


def _advance(world: LocalWorld, wanted: Json) -> None:
    step = delta({"hours": float(wanted["hours"])})
    if not timedelta(0) < step <= MAX_STEP:
        raise WorldError("between a moment and a week, please")
    world.advance(step)


def _decide(world: LocalWorld, wanted: Json) -> None:
    world.decide(str(wanted["approval_id"]), grant=wanted["grant"] is True)
    world.run_until(world.now)


def _review(world: LocalWorld, wanted: Json) -> None:
    world.review(str(wanted["contact_id"]), opt_out=wanted["opt_out"] is True)
    world.run_until(world.now)


def _price(world: LocalWorld, wanted: Json) -> None:
    amount = float(wanted["amount"])
    if not 0 < amount < 1_000_000:
        raise WorldError("that is not a price")
    world.change("price", str(wanted["id"]), {"amount": f"{amount:.2f}"})
    world.run_until(world.now)


def build_app(desk: Desk, key: str) -> Starlette:
    page = PAGE.read_text(encoding="utf-8").replace("__KEY__", key)

    async def show(request: Request) -> Response:
        policy = "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'"
        headers = {
            "Content-Security-Policy": policy + "; img-src data:; frame-ancestors 'none'",
            "Cache-Control": "no-store",
        }
        return HTMLResponse(page, headers=headers)

    async def look(request: Request) -> Response:
        return await _answer(desk.look)

    async def act(request: Request) -> Response:
        given = request.headers.get("x-world-key", "")
        if not secrets.compare_digest(given.encode(), key.encode()):
            return JSONResponse({"error": "only the page itself can do this"}, status_code=403)
        try:
            wanted = await request.json()
        except ValueError:
            wanted = None
        if not isinstance(wanted, dict):
            return JSONResponse({"error": "not a JSON object"}, status_code=400)
        return await _answer(lambda: desk.act(request.path_params["name"], wanted))

    return Starlette(
        routes=[
            Route("/", show),
            Route("/api/world", look),
            Route("/api/{name}", act, methods=["POST"]),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])],
    )


async def _answer(work: Callable[[], Json]) -> Response:
    try:
        return JSONResponse(await anyio.to_thread.run_sync(work))
    except (WorldError, CallRefusedError, AlreadyRunningError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (KeyError, ValueError, TypeError):
        return JSONResponse({"error": "something in the request is missing or wrong"}, 400)


def serve(home: Path, port: int) -> None:
    desk = Desk(home)
    print(f"{LABEL}\nopen http://{HOST}:{port} in your browser. End with Ctrl+C.", flush=True)
    try:
        uvicorn.run(
            build_app(desk, secrets.token_urlsafe(24)), host=HOST, port=port, log_level="warning"
        )
    finally:
        desk.close()
