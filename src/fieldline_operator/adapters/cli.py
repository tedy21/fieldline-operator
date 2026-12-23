"""The owner's command line. Whoever can run it on this machine acts as the owner."""

import argparse
import json
import os
import sys
from pathlib import Path

import anyio

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint
from fieldline_operator.adapters.simhours.mcp_server import serve_stdio
from fieldline_operator.config import Settings
from fieldline_operator.observability.tracing import configure_logging, export_jsonl
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.db import Database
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
    commands.add_parser("status", help="show the operational state")
    commands.add_parser("approvals", help="list what waits for the owner")
    for name in ("approve", "deny"):
        commands.add_parser(name).add_argument("approval_id")
    for name in ("stop", "resume"):
        commands.add_parser(name).add_argument("--reason", default="owner command")
    commands.add_parser("holds", help="list unclear messages that wait for the owner")
    review = commands.add_parser("review", help="answer a hold")
    review.add_argument("contact_id")
    review.add_argument("answer", choices=["contact-ok", "opt-out"])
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
    traces = commands.add_parser("export-traces", help="write all traces as JSON lines")
    traces.add_argument("path", type=Path)
    commands.add_parser("serve", help="serve the five provisional tools over local stdio")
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


def _list_approvals(operator: Operator) -> None:
    with operator.db.read() as conn:
        for approval in repo.pending_approvals(conn):
            print(f"{approval.approval_id}  {approval.rule_id}  {approval.reason}")
            if approval.subject_kind == "outbox":
                text = operator.outbox.preview(conn, approval.subject_id)
            else:
                change = repo.get_change(conn, approval.subject_id)
                text = change.content_json if change else ""
            print("\n".join(f"    {line}" for line in text.splitlines()))


def _list_holds(operator: Operator) -> None:
    with operator.db.read() as conn:
        for hold in repo.open_holds(conn):
            print(f"{hold.contact_id}  {hold.reason}")
            event = repo.get_event(conn, hold.session_id, hold.source_event_id or "")
            print(f"    {event.payload_json if event else '(message not kept)'}")


def _explain(operator: Operator, wanted: str) -> None:
    with operator.db.read() as conn:
        item = repo.get_outbox(conn, wanted)
        for row in repo.list_traces(conn, item.trace_id if item else wanted):
            rule = f" [{row.rule_id}]" if row.rule_id else ""
            print(f"{row.at}  {row.component}.{row.action}: {row.result}{rule} - {row.reason}")


def _restore(settings: Settings, operator: Operator, source: Path) -> int:
    target = settings.home / "operator.db"
    if target.exists():
        print(f"{target} exists. Move it away first; nothing was changed.")
        return 1
    Database(source).backup(target)
    operator.prepare()
    operator.after_restore()
    print("restored and stopped. Check recent opt-outs and sent mail, then run: fieldline resume")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = Settings.from_env(os.environ)
    configure_logging(settings.log_level)

    if args.command == "render-docs":
        return _render_docs(settings.registry_dir, args.out, check=args.check)
    if args.command == "check-evidence":
        roots = {name: Path(folder) for name, _, folder in (s.partition("=") for s in args.sources)}
        problems = check_evidence(load_catalog(settings.registry_dir), roots)
        print("\n".join(problems) or "all evidence files match")
        return int(bool(problems))

    operator = Operator(settings, SandboxMail(settings.home / "sandbox-mail.jsonl"))
    if args.command == "serve":
        operator.start()
        try:
            anyio.run(serve_stdio, OperatorEndpoint(operator))
        finally:
            operator.close()
        return 0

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
        grant = args.command == "approve"
        print(operator.decide(args.approval_id, grant=grant, by=owner).state)
    elif args.command == "holds":
        _list_holds(operator)
    elif args.command == "review":
        found = operator.review_hold(args.contact_id, opt_out=args.answer == "opt-out", by=owner)
        print("recorded" if found else "no open hold for this contact")
    elif args.command == "resolve":
        sent = args.outcome == "was-sent"
        print(operator.resolve_uncertain(args.outbox_id, was_sent=sent, by=owner))
    elif args.command == "retry-event":
        print(operator.inbox.retry(args.session_id, args.event_id))
    elif args.command == "explain":
        _explain(operator, args.id)
    elif args.command == "backup":
        operator.db.backup(args.path)
        print(f"backup written to {args.path}")
    elif args.command == "stop":
        operator.stop(by=owner, reason=args.reason)
        print("stopped")
    elif args.command == "resume":
        operator.resume(by=owner, reason=args.reason)
        print("running")
    elif args.command == "export-traces":
        print(f"{export_jsonl(operator.db, args.path)} traces written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
