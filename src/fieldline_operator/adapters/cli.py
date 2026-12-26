"""The owner's command line. Whoever can run it on this machine acts as the owner."""

import argparse
import importlib
import json
import os
import sqlite3
import sys
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from pathlib import Path

import anyio

from fieldline_operator.adapters import preflight
from fieldline_operator.adapters.openrouter import OpenRouterModel
from fieldline_operator.adapters.owner_manual.channel import OwnerManualChannel
from fieldline_operator.adapters.sandbox.clock import FileClock
from fieldline_operator.adapters.sandbox.factory import SIMULATED_WORLD, SandboxFactory
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.http_server import serve_http
from fieldline_operator.adapters.simhours.mapping import (
    MappingError,
    SimHoursMap,
    WorldMail,
    load_map,
)
from fieldline_operator.adapters.simhours.mcp_server import serve_stdio
from fieldline_operator.adapters.simhours.relay import (
    Recorder,
    RelayKeyRefusedError,
    check_key,
    serve_relay,
)
from fieldline_operator.adapters.simhours.world import WorldClient, WorldTokens
from fieldline_operator.adapters.vdh_factory_v1.channel import FactoryV1Channel
from fieldline_operator.adapters.vdh_factory_v1.client import FactoryHttpClient, load_world
from fieldline_operator.adapters.wire import load_webhook
from fieldline_operator.common import Clock, SystemClock
from fieldline_operator.config import ConfigError, Settings
from fieldline_operator.delivery.desk import DeliveryDesk
from fieldline_operator.executor.runner import Runner
from fieldline_operator.memory import lessons
from fieldline_operator.memory.service import Scope
from fieldline_operator.messaging import review
from fieldline_operator.observability.tracing import configure_logging, export_jsonl
from fieldline_operator.persistence import operations
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
from fieldline_operator.persistence.records import Approval
from fieldline_operator.persistence.spend import WeeklyAllowance
from fieldline_operator.policy.approvals import ApprovalError
from fieldline_operator.policy.display import quoted, visible
from fieldline_operator.ports.mail import MailTransport
from fieldline_operator.ports.model import ModelProvider
from fieldline_operator.ports.orders import OrderChannel
from fieldline_operator.ports.world import WorldTools
from fieldline_operator.registry.catalog import load_catalog
from fieldline_operator.registry.evidence import check_evidence
from fieldline_operator.registry.render import GENERATED
from fieldline_operator.runtime import Operator


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fieldline")
    commands = parser.add_subparsers(dest="command", required=True)
    docs = commands.add_parser("render-docs", help="regenerate OFFER.md and RULES.md")
    docs.add_argument("--check", action="store_true", help="only report stale files")
    docs.add_argument("--out", type=Path, default=Path())
    evidence = commands.add_parser("check-evidence", help="compare evidence files with the claims")
    evidence.add_argument("sources", nargs="+", metavar="NAME=FOLDER")
    commands.add_parser("preflight", help="what is missing for a real run; changes nothing")
    commands.add_parser("status", help="show the operational state")
    commands.add_parser("approvals", help="list what waits for the owner")
    commands.add_parser("approve").add_argument("approval_id")
    deny = commands.add_parser("deny", help="refuse, or ask for a version without some claims")
    deny.add_argument("approval_id")
    deny.add_argument("--avoid", action="append", default=[], metavar="CLAIM_ID")
    deny.add_argument("--note", default="", help="why; never put personal data here")
    commands.add_parser("corrections", help="list what you told the operator to avoid")
    commands.add_parser("take-back", help="end a correction").add_argument("entry_id")
    commands.add_parser("progress", help="the goal, the pilots and the forecasts")
    commands.add_parser("notifications", help="everything the operator told you")
    for name in ("stop", "resume"):
        commands.add_parser(name).add_argument("--reason", default="owner command")
    commands.add_parser("security", help="what looked like an attack, and what was refused")
    commands.add_parser("holds", help="list unclear messages that wait for the owner")
    review = commands.add_parser("review", help="answer a hold")
    review.add_argument("contact_id")
    review.add_argument("answer", choices=["contact-ok", "opt-out", "keep-holding"])
    review.add_argument("--seen", help="the code that `holds` showed with the messages")
    commands.add_parser("pauses", help="messages from nobody knows whom, which stop all mail")
    resume = commands.add_parser("resume-sending", help="end such a pause")
    resume.add_argument("ref")
    resume.add_argument("--seen", required=True, help="the code that `pauses` showed")
    who = resume.add_mutually_exclusive_group(required=True)
    who.add_argument("--from", dest="sender", help="who it was: this person is then on hold")
    who.add_argument("--nobody-we-write-to", action="store_true")
    commands.add_parser(
        "rebuild-restrictions", help="after the restriction log was lost: a new one, all on hold"
    )
    resolve = commands.add_parser("resolve", help="settle an action with an uncertain outcome")
    resolve.add_argument("outbox_id")
    resolve.add_argument("outcome", choices=["was-sent", "not-sent"])
    retry = commands.add_parser("retry-event", help="try a failed event again")
    retry.add_argument("session_id")
    retry.add_argument("event_id")
    commands.add_parser("explain", help="why an action happened: its whole trace").add_argument(
        "id", help="an outbox id or a trace id"
    )
    for name in ("backup", "restore"):
        commands.add_parser(name, help=f"{name} the database").add_argument("path", type=Path)
    graph = commands.add_parser("graph", help="draw the sales graph, or show the way work took")
    graph.add_argument("trace_id", nargs="?", help="a trace id, or an outbox id")
    prune = commands.add_parser("prune-graph", help="delete old checkpoints of finished work")
    prune.add_argument("--keep-days", type=int, default=7)
    prune.add_argument("--dry-run", action="store_true", help="only count them")
    traces = commands.add_parser("export-traces", help="write all traces as JSON lines")
    traces.add_argument("path", type=Path)
    commands.add_parser("world", help="a local, synthetic world to rehearse in: `world --help`")
    commands.add_parser("end-run", help="close the open run, so that another can open")
    commands.add_parser("serve", help="serve the five contract tools over local stdio")
    http = commands.add_parser("serve-http", help="serve them over signed Streamable HTTP")
    http.add_argument("--host", default="127.0.0.1")
    http.add_argument("--port", type=int, default=8080)
    commands.add_parser("serve-relay", help="serve them over the Sim Hours relay")
    return parser


def _render_docs(registry_dir: Path, out: Path, *, check: bool) -> int:
    catalog = load_catalog(registry_dir)
    stale = []
    for name, render in GENERATED.items():
        path, text = out / name, render(catalog)
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        stale.append(name)
        if not check:
            path.write_text(text, encoding="utf-8")
    print(f"{'stale' if check else 'updated'}: {', '.join(stale) or 'none'}")
    return int(check and bool(stale))


def _list_security(operator: Operator) -> None:
    with operator.db.read() as conn:
        for e in operations.list_security_events(conn):
            if e.level != "SAFE":
                print(
                    f"{e.at}  {e.level:<10}  {e.source}: {e.category} ({e.specialist}), "
                    f"{e.enforcement}, owner: {e.owner}  {e.trace_id}"
                )


def _list_approvals(operator: Operator) -> None:
    with operator.db.read() as conn:
        for approval in repo.pending_approvals(conn):
            print(f"{approval.approval_id}  {approval.rule_id}  {visible(approval.reason)}")
            if approval.subject_kind == "outbox":
                lines = review.card(
                    conn, operator.registry.catalog(conn), operator.outbox, approval
                )
            else:
                change = repo.get_change(conn, approval.subject_id)
                lines = (
                    ["Action:     CHANGE THE REGISTRY", *quoted(change.content_json)]
                    if change
                    else ["Action: UNKNOWN, do not approve"]
                )
            lines += [f"-- they wrote: {line}" for line in _last_words(operator, conn, approval)]
            print("\n".join(f"    {line}" for line in lines))


def _last_words(operator: Operator, conn: sqlite3.Connection, approval: Approval) -> list[str]:
    """The rules know fixed phrases only. A withdrawal in other words can still be seen here."""
    item = repo.get_outbox(conn, approval.subject_id)
    said = operator.memory.conversation(conn, item.contact_id) if item else []
    return review.last_words(said)


def _list_holds(operator: Operator) -> None:
    with operator.db.read() as conn:
        reasons: dict[str, list[str]] = {}
        for hold in repo.open_holds(conn):
            reasons.setdefault(hold.address_hash, []).append(hold.reason)
        for block in repo.open_blocks(conn):
            reasons.setdefault(block.address_hash, []).append(block.reason)
        for digest, why in reasons.items():
            contact = repo.find_contact(conn, digest)
            who = contact.contact_id if contact else digest
            print(
                "\n".join(
                    review.hold_card(conn, operator.outbox, who=who, digest=digest, reasons=why)
                )
            )


def _list_pauses(operator: Operator) -> None:
    with operator.db.read() as conn:
        for pause in repo.open_pauses(conn):
            print("\n".join(review.pause_card(conn, pause)))


def _explain(operator: Operator, wanted: str) -> None:
    with operator.db.read() as conn:
        item = repo.get_outbox(conn, wanted)
        for row in repo.list_traces(conn, item.trace_id if item else wanted):
            rule = f" [{row.rule_id}]" if row.rule_id else ""
            reason = visible(row.reason)
            print(f"{row.at}  {row.component}.{row.action}: {row.result}{rule} - {reason}")


def _graph(operator: Operator, wanted: str | None) -> None:
    """The drawing comes from the compiled graph, and the way from its checkpoints."""
    flow = operator.orchestrator.flow
    if wanted is None:
        print(flow.diagram())
        return
    with operator.db.read() as conn:
        item = repo.get_outbox(conn, wanted)
    seen = None
    for thread_id, node in flow.history(item.trace_id if item else wanted):
        if thread_id != seen:
            print(thread_id)
            seen = thread_id
        print(f"    {node}")
    if seen is None:
        print("no checkpoints for this id")
        return
    ahead, _ = flow.place(seen)
    print(f"next: {', '.join(ahead) or 'nothing, this thread is finished'}")


def local_channels(home: Path, clock: Clock) -> dict[str, OrderChannel]:
    """Both are local files. Nothing is built, bought or sent."""
    factory = SandboxFactory(home / "factory-orders.jsonl", clock)
    return {
        "factory_contract_v1": FactoryV1Channel(factory, SIMULATED_WORLD),
        "owner_manual": OwnerManualChannel(home / "owner-jobs.jsonl"),
    }


class World:
    """What reaches outside. By default nothing does: mail and orders are local files."""

    def __init__(self, settings: Settings, clock: Clock) -> None:
        self.tokens = WorldTokens(settings.home / "world")
        self.mapping = load_map(settings.map_file) if settings.map_file else SimHoursMap()
        self.client: WorldClient | None = None
        self.mail: MailTransport = SandboxMail(settings.home / "sandbox-mail.jsonl")
        channels: dict[str, OrderChannel] = {}
        if settings.mode == "sim":  # in their world a local file must not pass for a pilot
            channels = local_channels(settings.home, clock)
        if settings.factory == "vdh" and settings.factory_world_file:
            harness = FactoryHttpClient(
                settings.factory_url, settings.factory_secret, lambda: self.operator.is_stopped()
            )
            channels["factory_contract_v1"] = FactoryV1Channel(
                harness, load_world(settings.factory_world_file)
            )
        self.orders = DeliveryDesk(channels)
        self._operator: Operator | None = None
        self.market: WorldTools | None = None
        if settings.mode in ("simhours", "market"):
            self.client = WorldClient(
                lambda: self.tokens.load(self.operator.open_run_id()),
                lambda: self.operator.is_stopped(),
                lambda: self.operator.clock.earliest(),
                keep_open=settings.mode == "market",
            )
        if settings.mode == "market":
            self.market = self.client
        elif self.client is not None:
            if self.mapping.send_message is None:
                raise MappingError("FIELDLINE_MODE=simhours needs tools.send_message in the map")
            self.mail = WorldMail(self.client, self.mapping.send_message, self.mapping.find_message)

    @property
    def operator(self) -> Operator:
        if self._operator is None:
            raise RuntimeError("the operator is not connected yet")
        return self._operator

    def connect(self, operator: Operator) -> None:
        self._operator = operator


def _over_stdio(endpoint: OperatorEndpoint) -> int:
    anyio.run(serve_stdio, endpoint)
    return 0


def _over_relay(settings: Settings) -> Callable[[OperatorEndpoint], int]:
    if not settings.relay_key:
        raise ConfigError("serve-relay needs SIMHOURS_RELAY_KEY")
    try:
        key = check_key(settings.relay_key)  # fail before the operator starts
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    record = Recorder(settings.relay_record) if settings.relay_record else None

    def serve(endpoint: OperatorEndpoint) -> int:
        try:
            anyio.run(partial(serve_relay, endpoint, key, record=record))
        except RelayKeyRefusedError as exc:
            print(exc)
        return 1

    return serve


def _serve(settings: Settings, world: World, transport: Callable[[OperatorEndpoint], int]) -> int:
    """Intake and work side by side: the endpoint stores events, the runner acts on them."""
    operator = world.operator
    operator.start()
    runner = Runner(
        operator, operator.beat, tick_s=settings.tick_s, heartbeat_s=settings.heartbeat_s
    )
    endpoint = OperatorEndpoint(
        operator,
        runner.wake,
        tokens=world.tokens,
        ready=lambda: runner.ready,
        quiesce=world.client.quiesce if world.market and world.client else None,
        describe={"repo_url": settings.repo_url} if settings.repo_url else None,
    )
    try:
        runner.start()
        return transport(endpoint)
    finally:
        if world.client:
            world.client.close()
        runner.close()
        operator.close()


def _provider(settings: Settings) -> ModelProvider | None:
    if not settings.gateway.enabled:
        return None
    try:
        return OpenRouterModel(
            settings.model_url,
            settings.model_key,
            prices=settings.gateway.prices,
            call_max_usd=settings.call_max_usd,
            allowance=WeeklyAllowance(
                settings.spend_file or settings.home / "model-spend.db", settings.weekly_usd
            ),
        )
    except ValueError as exc:
        raise ConfigError(str(exc)) from None


def _restore(settings: Settings, operator: Operator, source: Path) -> int:
    target = settings.home / "operator.db"
    if target.exists():
        print(f"{target} exists. Move it away first; nothing was changed.")
        return 1
    settings.home.mkdir(parents=True, exist_ok=True)
    operator.kill.write_file()  # first: a restore that is cut off must not start as if running
    Database(source).backup(target)
    operator.after_restore()
    operator.prepare()
    with operator.db.read() as conn:
        problem = operator.restrictions.problem(conn)
    print("restored and stopped. Check recent sent mail, then run: fieldline resume")
    if problem:
        print(f"{problem}: nothing is sent until you run `fieldline rebuild-restrictions`")
    return 0


def _stop(operator: Operator, world: World, *, by: str, reason: str) -> int:
    """The stop holds in any case. Exit code 1 says that one request is still out."""
    report = operator.stop(by=by, reason=reason)
    world.tokens.keep_only(operator.open_run_id())
    print("stopped")
    if report.run_id:
        print(f"run {report.run_id} is closed for good, with {report.open_actions} actions open")
    if report.write_under_way:
        print("one request is still under way and cannot be called back; look again soon")
    if report.unresolved:
        print(f"{report.unresolved} actions have no known outcome: see `fieldline notifications`")
    return int(report.write_under_way)


def _local_world(argv: list[str]) -> int:
    """The simulator is not part of the installed package, so only a checkout has it."""
    try:
        world = importlib.import_module("fieldline_world.cli")
    except ModuleNotFoundError as exc:
        if exc.name is None or not exc.name.startswith("fieldline_world"):
            raise
        print("`fieldline world` needs a checkout of the repository: it is not in the package")
        return 1
    return int(world.main(argv))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["world"]:
        return _local_world(argv[1:])
    args = _parser().parse_args(argv)
    if args.command == "preflight":  # first: it also reports settings that nothing else accepts
        return preflight.report(os.environ)
    settings = Settings.from_env(os.environ)
    configure_logging(settings.log_level)

    if args.command == "render-docs":
        return _render_docs(settings.registry_dir, args.out, check=args.check)
    if args.command == "check-evidence":
        roots = {name: Path(folder) for name, _, folder in (s.partition("=") for s in args.sources)}
        problems = check_evidence(load_catalog(settings.registry_dir), roots)
        print("\n".join(problems) or "all evidence files match")
        return int(bool(problems))

    clock: Clock = FileClock(settings.clock_file) if settings.clock_file else SystemClock()
    world = World(settings, clock)
    operator = Operator(
        settings,
        world.mail,
        _provider(settings),
        clock=clock,
        orders=world.orders,
        event_fields=world.mapping.events,
        market=world.market,
    )
    world.connect(operator)
    if args.command == "serve":
        return _serve(settings, world, _over_stdio)
    if args.command == "serve-relay":
        return _serve(settings, world, _over_relay(settings))
    if args.command == "serve-http":
        if not settings.endpoint_secret:
            raise ConfigError("serve-http needs SIMHOURS_OPERATOR_SECRET: nothing runs unsigned")
        secret = settings.endpoint_secret
        load_webhook(secret)  # fail before the operator starts

        def over_http(endpoint: OperatorEndpoint) -> int:
            serve_http(endpoint, secret, operator.db, args.host, args.port)
            return 0

        return _serve(settings, world, over_http)

    if args.command == "restore":
        return _restore(settings, operator, args.path)
    operator.prepare()
    with operator.db.read() as conn:
        owner = operator.registry.catalog(conn).owner_id
    if args.command == "status":
        print(json.dumps(operator.status(), indent=2))
    elif args.command == "approvals":
        _list_approvals(operator)
    elif args.command in ("approve", "deny"):
        if args.command == "approve":
            done = operator.decide(args.approval_id, grant=True, by=owner)
        else:
            done = operator.decide(
                args.approval_id, grant=False, by=owner, avoid=tuple(args.avoid), note=args.note
            )
        print(done.state)
    elif args.command == "corrections":
        with operator.db.read() as conn:
            for row in operator.memory.current(conn, Scope.BUSINESS, lessons.SUBJECT):
                print(f"{row.entry_id}  {row.created_at}  {row.content}")
    elif args.command == "take-back":
        found = operator.take_back_correction(args.entry_id, by=owner)
        print("taken back" if found else "no such correction")
    elif args.command == "progress":
        print(json.dumps(operator.progress(), indent=2))
    elif args.command == "notifications":
        with operator.db.read() as conn:
            for kind, subject, message in repo.list_notifications(conn):
                print(visible(f"{kind}  {subject}  {message}"))
    elif args.command == "security":
        _list_security(operator)
    elif args.command == "end-run":
        print(operator.end_run(by=owner) or "no run is open")
    elif args.command == "holds":
        _list_holds(operator)
    elif args.command == "review":
        if args.answer == "keep-holding":
            print("nothing changed: the contact stays on hold")
            return 0
        try:
            found = operator.review_hold(
                args.contact_id, opt_out=args.answer == "opt-out", by=owner, seen=args.seen
            )
        except ApprovalError as exc:
            print(f"not recorded: {exc}. Run `fieldline holds` again.")
            return 1
        print("recorded" if found else "no open hold for this contact")
    elif args.command == "pauses":
        _list_pauses(operator)
    elif args.command == "resume-sending":
        try:
            found = operator.resume_sending(args.ref, by=owner, seen=args.seen, sender=args.sender)
        except ApprovalError as exc:
            print(f"not recorded: {exc}. Run `fieldline pauses` again.")
            return 1
        print("recorded" if found else "no such pause is open")
    elif args.command == "rebuild-restrictions":
        whole = operator.rebuild_restrictions(by=owner)
        print("rebuilt, nothing was missing" if whole else "rebuilt: everybody is on hold now")
    elif args.command == "resolve":
        sent = args.outcome == "was-sent"
        print(operator.resolve_uncertain(args.outbox_id, was_sent=sent, by=owner))
    elif args.command == "retry-event":
        print(operator.inbox.retry(args.session_id, args.event_id))
    elif args.command == "explain":
        _explain(operator, args.id)
    elif args.command == "graph":
        _graph(operator, args.trace_id)
    elif args.command == "prune-graph":
        if args.keep_days < 0:
            raise ConfigError("--keep-days must be zero or more")
        keep = timedelta(days=args.keep_days)
        threads, freed = operator.prune_graph(keep, dry_run=args.dry_run)
        print(f"{threads} finished threads {'found' if args.dry_run else 'deleted'}, {freed} bytes")
    elif args.command == "backup":
        operator.db.backup(args.path)
        print(f"backup written to {args.path}")
    elif args.command == "stop":
        return _stop(operator, world, by=owner, reason=args.reason)
    elif args.command == "resume":
        operator.resume(by=owner, reason=args.reason)
        print("running")
    elif args.command == "export-traces":
        print(f"{export_jsonl(operator.db, args.path)} traces written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
