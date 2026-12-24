"""`fieldline world ...`: a local, synthetic world. No command here can reach Sim Hours."""

import argparse
import json
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from fieldline_operator.observability.tracing import configure_logging
from fieldline_operator.runtime import AlreadyRunningError
from fieldline_world import audit, report, scenarios, view, web
from fieldline_world.contract_check import rehearse_contract
from fieldline_world.state import LABEL, Json, WorldError, WorldStateStore, guard
from fieldline_world.world import FrontDoor, LocalWorld

HOME = "./var/local-world"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fieldline world", description=LABEL)
    parser.add_argument("--home", type=Path, help=f"the world's folder (default {HOME})")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="make a world, from a scenario or from a seed")
    what = init.add_mutually_exclusive_group()
    what.add_argument("--scenario", default="small-market")
    what.add_argument("--seed", type=int, help="draw prospects at random, always the same ones")
    init.add_argument("--people", type=int, default=12, help="how many, with --seed")
    init.add_argument("--owner", choices=["auto", "you"], help="who answers approvals")
    init.add_argument("--factory", choices=["simulated", "vdh"], default="simulated")
    init.add_argument(
        "--yes-real-orders",
        action="store_true",
        help="with --factory vdh: orders go to the real Week 2 front door",
    )
    commands.add_parser("status", help="where the world stands")
    commands.add_parser("list-scenarios", help="what can be rehearsed")
    run = commands.add_parser("run", help="run this world to its end, or rehearse scenarios")
    run.add_argument("scenarios", nargs="*", help="rehearse these (or `all`) in a new folder")
    advance = commands.add_parser("advance", help="let time pass")
    for unit in ("days", "hours", "minutes"):
        advance.add_argument(f"--{unit}", type=float, default=0)
    event = commands.add_parser("deliver-event", help="send one event, or a mail")
    event.add_argument("--kind", default="mail.received")
    event.add_argument("--from", dest="sender", help="a prospect's id, or a new .sim.test address")
    event.add_argument("--text", help="what the mail says")
    event.add_argument("--payload", default="{}", help="JSON, for other kinds")
    event.add_argument("--event-id", help="repeat an id to see what a duplicate does")
    commands.add_parser("approvals", help="what waits for you, with the exact text")
    for name in ("approve", "deny"):
        commands.add_parser(name).add_argument("approval_id")
    commands.add_parser("stop", help="the caller's kill switch: this run is over for good")
    commands.add_parser("replay", help="deliver the past again, and run the same world anew")
    rep = commands.add_parser("report", help="this world, or everything with --full NAME")
    rep.add_argument("--full", metavar="NAME", help="run all and write evals/world-results/NAME")
    commands.add_parser("contract", help="rehearse contract v1").add_argument(
        "--http", action="store_true", help="against `fieldline serve-http` on this machine"
    )
    serve = commands.add_parser("serve", help="see and steer the world in a browser")
    serve.add_argument("--port", type=int, default=8765)
    commands.add_parser("reset", help="delete this world").add_argument(
        "--yes", action="store_true", help="really delete it"
    )
    return parser


def _show(value: object) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def _open(home: Path) -> LocalWorld:
    state = WorldStateStore(home).load()
    return LocalWorld(home, door=FrontDoor.from_env(os.environ) if state.factory == "vdh" else None)


def _init(args: argparse.Namespace, home: Path) -> None:
    door = None
    if args.factory == "vdh":
        door = FrontDoor.from_env(os.environ)
        if not args.yes_real_orders:
            raise WorldError(
                f"approved orders would go to the real Week 2 front door at {door.url}, with "
                "made-up approvals. Add --yes-real-orders if you want that"
            )
    scenario = (
        scenarios.find(args.scenario)
        if args.seed is None
        else scenarios.from_seed(args.seed, args.people)
    )
    with LocalWorld.create(home, scenario, owner=args.owner, door=door) as world:
        print(f"made {scenario['id']} in {home}: {len(scenario['people'])} prospects")
        print(f"the time is {world.state.now}. Next: fieldline world serve, or advance --days 1")


def _run(args: argparse.Namespace, home: Path) -> int:
    if not args.scenarios:
        with _open(home) as world:
            world.run_until(world.end)
            _show(scenarios.result(world))
        return 0
    known = scenarios.load()
    names = list(known) if args.scenarios == ["all"] else args.scenarios
    failed = 0
    for name in names:
        found = scenarios.rehearse(scenarios.find(name))
        failed += not found["passed"]
        print(f"{'ok    ' if found['passed'] else 'FAILED'} {name}: {found['title']}")
        for problem in (*found["problems"], *found["broken_rules"]):
            print(f"         {problem}")
    print(LABEL)
    return int(bool(failed))


def _deliver(args: argparse.Namespace, world: LocalWorld) -> None:
    if args.event_id is None and args.kind == "mail.received":
        if not args.sender or not args.text:
            raise WorldError("a mail needs --from and --text")
        event_id = world.write_mail(args.sender, args.text)
    else:
        past = next((e for e in world.state.journal if e["event_id"] == args.event_id), None)
        try:
            payload: Json = past["payload"] if past else json.loads(args.payload)
        except ValueError as exc:
            raise WorldError("--payload is not JSON") from exc
        if not isinstance(payload, dict):
            raise WorldError("--payload must be a JSON object")
        event_id = args.event_id or f"typed-{world.state.next('typed')}"
        world.queue_event(event_id, past["kind"] if past else args.kind, payload)
        world.run_until(world.now)
    entry = next(e for e in reversed(world.state.journal) if e["event_id"] == event_id)
    _show({"event_id": event_id, "answer": entry["answer"]})


def replay(world: LocalWorld) -> Json:
    """1: the whole past once more, to this operator. 2: the same world from its first day."""
    before = (len(world.mail.sent()), len(world.placed()))
    changed = world.redeliver()
    after = (len(world.mail.sent()), len(world.placed()))
    found: Json = {
        "events_delivered_again": len({e["event_id"] for e in world.state.journal}),
        "answers_that_changed": changed,
        "new_messages": after[0] - before[0],
        "new_orders": after[1] - before[1],
    }
    if world.state.counters.get("typed") or world.state.owner != "auto" or world.state.stop:
        found["same_world_anew"] = "not compared: a person took part in this world"
        return found
    with (
        tempfile.TemporaryDirectory() as folder,
        LocalWorld.create(Path(folder) / "world", world.state.scenario) as anew,
    ):
        anew.run_until(world.now)
        parts = ("mail", "orders", "states")
        ours, theirs = world.story(), anew.story()
        found["same_world_anew"] = {p: ours[p] == theirs[p] for p in parts}
    return found


def main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    home: Path = args.home or Path(os.environ.get("FIELDLINE_WORLD_HOME") or HOME)
    configure_logging("CRITICAL")
    try:
        guard(os.environ)
        return _command(args, home)
    except (WorldError, AlreadyRunningError) as exc:
        hint = ""
        if isinstance(exc, AlreadyRunningError):
            hint = ". Is `fieldline world serve` running? Use the page, or end it first"
        print(f"{exc}{hint}", file=sys.stderr)
        return 1


def _command(args: argparse.Namespace, home: Path) -> int:
    match args.command:
        case "init":
            _init(args, home)
        case "list-scenarios":
            for name, s in scenarios.load().items():
                print(f"{name:24} {s['title']}")
        case "run":
            return _run(args, home)
        case "contract":
            rows = rehearse_contract(http=args.http)
            for row in rows:
                print(f"{'ok    ' if row['passed'] else 'FAILED'} {row['check']}")
            return int(not all(r["passed"] for r in rows))
        case "report" if args.full:
            folder = report.write(args.full, print)
            print(f"written to {folder / 'REPORT.md'}")
        case "serve":
            web.serve(home, args.port)
        case "reset":
            if not args.yes:
                print(f"this deletes {home}. Nothing was deleted: add --yes to do it")
                return 1
            WorldStateStore(home).reset()
            print(f"deleted {home}")
        case _:
            with _open(home) as world:
                return _in_world(args, world)
    return 0


def _in_world(args: argparse.Namespace, world: LocalWorld) -> int:
    match args.command:
        case "status":
            _show(view.overview(world))
        case "advance":
            step = timedelta(days=args.days, hours=args.hours, minutes=args.minutes)
            if not step:
                raise WorldError("how long? For example: advance --days 1")
            world.advance(step)
            _show(view.overview(world))
        case "deliver-event":
            _deliver(args, world)
        case "approvals":
            _show(audit.waiting_for_owner(world))
        case "approve" | "deny":
            answer = world.decide(args.approval_id, grant=args.command == "approve")
            world.run_until(world.now)
            _show(answer)
        case "stop":
            _show(world.stop("asked for at the terminal"))
        case "replay":
            _show(replay(world))
        case "report":
            _show(scenarios.result(world) | {"rules": audit.invariants(world), "label": LABEL})
    return 0
