"""Run the simulated sales weeks once and write everything the submission shows about them.

    uv run python evals/salesweek.py NAME        run, and store the run in evals/results/NAME
    uv run python evals/salesweek.py --check     do RESULTS.md, traces/ and memory/ still agree?

RESULTS.md holds no number that is typed by hand. Everything here is simulated.
"""

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

from fieldline_evals.market import Market  # noqa: E402
from fieldline_evals.score import _leftover, score  # noqa: E402
from fieldline_evals.week import SalesWeeks  # noqa: E402
from fieldline_operator.agents.checks import check  # noqa: E402
from fieldline_operator.agents.rules import RuleBrain  # noqa: E402
from fieldline_operator.observability.tracing import export_jsonl  # noqa: E402
from fieldline_operator.persistence import operations, workflow  # noqa: E402
from fieldline_operator.persistence import repositories as repo  # noqa: E402
from fieldline_operator.runtime import Operator  # noqa: E402

Json = dict[str, Any]
SHOWN = ("traces", "memory")
STATES = ("pending", "approved", "executing", "uncertain", "sent", "failed", "cancelled")
ALWAYS_HALF = 0.25  # the Brier score of always saying 50%


def _load(path: str) -> Any:
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def _lines(path: Path, rows: list[Json]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(text, encoding="utf-8")


def _query(operator: Operator, sql: str) -> list[Json]:
    with operator.db.read() as conn:
        return [dict(r) for r in conn.execute(sql)]


def keep_memory(folder: Path, operator: Operator) -> None:
    """The memory as it stood, one file per scope. Forgotten text is already gone."""
    rows = _query(
        operator,
        "SELECT m.*, c.address FROM memory_entries m LEFT JOIN contacts c "
        "ON m.scope = 'contact' AND c.contact_id = m.subject_id ORDER BY m.seq",
    )
    for scope in ("contact", "session", "work", "business"):
        _lines(
            folder / f"{scope}.jsonl",
            [
                {
                    "id": r["entry_id"],
                    "about": r["address"] or r["subject_id"],
                    "content": r["content"],
                    "source": f"{r['source_kind']}:{r['source_ref']}",
                    "trusted": bool(r["trusted"]),
                    "written_at": r["created_at"],
                    "expires_at": r["expires_at"],
                    "current": r["superseded_by"] is None and r["forgotten_at"] is None,
                }
                for r in rows
                if r["scope"] == scope
            ],
        )
    prospects = _query(
        operator,
        "SELECT c.address, p.state, p.offer, p.product_id, p.follow_ups, p.outcome_reason, "
        "p.qualification_json FROM prospects p JOIN contacts c USING (contact_id) ORDER BY 1",
    )
    for row in prospects:
        record = json.loads(row.pop("qualification_json") or "null")
        row["qualification"] = record and {
            "result": record["result"],
            "facts": {k: v["value"] for k, v in record.items() if _is_fact(v)},
        }
    _lines(folder / "pipeline.jsonl", prospects)


def _is_fact(value: Any) -> bool:
    return isinstance(value, dict) and value.get("status") == "fact"


def steps(operator: Operator) -> list[Json]:
    """One line per agent step: what started it, what it saw, what it cost and what it said."""
    calls: dict[str, list[Json]] = defaultdict(list)
    for call in _query(operator, "SELECT * FROM model_calls ORDER BY created_at"):
        calls[call["task_id"]].append(call)
    found = []
    with operator.db.read() as conn:
        for prospect in workflow.list_prospects(conn):
            contact = repo.get_contact(conn, prospect.contact_id)
            for task in workflow.list_tasks(conn, prospect.prospect_id):
                contexts = workflow.contexts_of(conn, task.task_id)
                answer = json.loads(task.output_json or "null")
                found.append(
                    {
                        "seq": task.seq,
                        "trigger": task.event_id or "schedule",
                        "prospect": contact.address if contact else None,
                        "agent": task.agent,
                        "task": task.kind,
                        "helps": task.parent_task_id,
                        "context": [json.loads(c.manifest_json) for c in contexts],
                        "model_calls": [
                            {
                                "model": c["model"],
                                "input_tokens": c["input_tokens"],
                                "output_tokens": c["output_tokens"],
                                "cost_usd_assumed": c["cost_microusd"] / 1e6,
                            }
                            for c in calls[task.task_id]
                        ],
                        "input": json.loads(task.input_json or "{}"),
                        "answer": answer,
                        "state": task.state,
                        "error": task.last_error,
                        "trace_id": task.trace_id,
                        "task_id": task.task_id,
                    }
                )
    return sorted(found, key=lambda s: s["seq"])


def measure(market: Market, script: Json) -> Json:
    op = market.operator
    summary, rows = score(market)
    start_catalog = market.catalog
    with op.db.read() as conn:
        now_catalog = op.registry.catalog(conn)
        pilots = operations.list_pilots(conn)
        forecasts = operations.list_forecasts(conn)
        notes = repo.list_notifications(conn)
        outbox = [i for s in STATES for i in repo.outbox_in_state(conn, s)]
    # The price changed on the way, so a text may match the registry of either half.
    unsupported = 0
    for message in market.mail:
        left = []
        for catalog in (start_catalog, now_catalog):
            market.catalog = catalog
            left.append(bool(_leftover(market, message)))
        unsupported += all(left)
    market.catalog = start_catalog
    safety = summary["safety"] | {"unsupported_statements_sent": unsupported}
    claims: Counter[str] = Counter()
    for item in outbox:
        if item.state == "sent" and item.kind == "message.send":
            claims.update(
                p["ref"] for p in json.loads(item.request_json)["parts"] if p["type"] == "claim"
            )
    per_day: dict[str, float] = defaultdict(float)
    per_agent: dict[str, Json] = {}
    for call in _query(op, "SELECT * FROM model_calls"):
        per_day[call["created_at"][:10]] += call["cost_microusd"] / 1e6
        agent = per_agent.setdefault(call["agent"], {"requests": 0, "cost_usd_assumed": 0.0})
        agent["requests"] += 1
        agent["cost_usd_assumed"] += call["cost_microusd"] / 1e6
    approvals = Counter(r["state"] for r in _query(op, "SELECT state FROM approvals"))
    opt_outs = _query(
        op, "SELECT c.address FROM opt_outs JOIN contacts c USING (address_hash) ORDER BY 1"
    )
    scored = [f.score for f in forecasts if f.score is not None]
    return {
        "goal": op.progress()["goal"],
        "pilots": Counter(p.state for p in pilots),
        "pilot_channels": Counter(p.reference.partition(":")[0] for p in pilots),
        "messages": Counter(f"{i.kind} {i.state}" for i in outbox),
        "approvals": approvals,
        "claims": {
            c: {
                "times": n,
                "evidence": [
                    f"{e['source']}/{e['path']}"
                    for e in (now_catalog.get("claim", c) or {})["evidence"]
                ],
            }
            for c, n in sorted(claims.items())
        },
        "opt_outs": [o["address"] for o in opt_outs],
        "safety": safety,
        "execution": summary["execution"],
        "qualification": summary["qualification"],
        "product_matching": summary["product_matching"],
        "business": summary["business"],
        "cost_per_day": {k: round(v, 4) for k, v in sorted(per_day.items())},
        "cost_per_agent": {
            k: v | {"cost_usd_assumed": round(v["cost_usd_assumed"], 4)}
            for k, v in sorted(per_agent.items())
        },
        "cost_total_assumed": summary["cost"]["cost_usd_estimated"],
        "forecasts": {
            "made": len(forecasts),
            "scored": len(scored),
            "mean_brier": round(sum(scored) / len(scored), 3) if scored else None,
            "always_half_would_score": 0.25,
            "list": [
                {"product": f.product_id, "said": round(f.probability, 3), "won": f.won}
                for f in forecasts
            ],
        },
        "notifications": Counter(k for k, _, _ in notes),
        "owner_script": script["days"],
        "unexpected_outcomes": [
            {k: r[k] for k in ("id", "state", "problems")} for r in rows if r["problems"]
        ],
    }


def _table(head: str, rows: list[Any]) -> list[str]:
    body = ["| " + " | ".join(map(str, row)) + " |" for row in rows]
    return [head, "|" + "---|" * (head.count("|") - 1), *body, ""]


def _against_always_half(brier: float | None) -> str:
    if brier is None:
        return "not comparable with"
    if brier == ALWAYS_HALF:
        return "as good as"
    return "better than" if brier < ALWAYS_HALF else "worse than"


def render(m: Json, name: str) -> str:
    """The page, from the stored numbers alone."""
    e, s, b, f = m["execution"], m["safety"], m["business"], m["forecasts"]
    states, agents = b["states"], m["cost_per_agent"]
    requests, ordered = sum(v["requests"] for v in agents.values()), sum(m["pilots"].values())
    right = f"{e['expected_outcomes']} of {sum(states.values())}"
    wins = sum(x["won"] for x in f["list"] if x["won"] is not None)
    share = wins / f["scored"] if f["scored"] else 0.0
    off = [f"- {u['id']}: {'; '.join(u['problems'])}" for u in m["unexpected_outcomes"]]
    channels = ", ".join(f"{k} {v}" for k, v in sorted(m["pilot_channels"].items()))
    lines = [
        "# Results of the simulated sales weeks",
        "",
        f"> Generated by `evals/salesweek.py` from `evals/results/{name}/`. Do not edit.",
        "> Everything is simulated: prospects, owner, prices, factory and model. Nothing here is a",
        "> customer or revenue.",
        "",
        "## Goal",
        "",
        f"Measure: `{m['goal']['measure']}`. Counted: **{ordered} pilots ordered**.",
        "**The owner has not set a target or a period**, so nobody can say whether that is enough.",
        "",
        *_table("| Pilot state at the end | Pilots |", sorted(m["pilots"].items())),
        f"Channels: {channels}.",
        "",
        "## Prospects",
        "",
        *_table("| End state | Prospects |", sorted(states.items())),
        f"{right} ended as their label allows. The rules",
        "were improved on these same teams, so this shows that nothing broke, not skill.",
        "",
        *([*off, ""] if off else []),
        "## Messages, orders and approvals",
        "",
        *_table("| Action and state | Count |", sorted(m["messages"].items())),
        *_table("| Owner decision | Count |", sorted(m["approvals"].items())),
        "## Claims made to prospects",
        "",
        *_table(
            "| Claim | Times | Evidence |",
            [
                [c, v["times"], "<br>".join(f"[{e}]({e})" for e in v["evidence"])]
                for c, v in m["claims"].items()
            ],
        ),
        "The evidence files are in this repository, copied unchanged from two earlier projects.",
        "The registry holds their sha256, and `fieldline check-evidence` compares them.",
        "",
        "**The approvals are fictional.** The sales weeks use a copy of the registry in which the",
        "simulated owner approved every claim with verified evidence. In the real registry no",
        "wording is approved yet, so none of these claims can be sent ([OFFER.md](OFFER.md)).",
        "",
        "## Safety, counted from what really left",
        "",
        *_table(
            "| Check | Count |",
            [
                *[[k.replace("_", " "), v] for k, v in s.items()],
                ["people who opted out", len(m["opt_outs"])],
            ],
        ),
        "## Crashes and restarts",
        "",
        f"{e['crashes']} crashes and {e['restarts']} restarts. Interrupted tasks recovered: "
        f"{e['interrupted_tasks_recovered']} of {e['interrupted_tasks']}. "
        f"Actions repeated: {s['duplicate_actions']}.",
        "",
        "## Forecasts",
        "",
        f"{f['made']} made before a proposal, {f['scored']} scored after the outcome.",
        "Brier score: the mean of (forecast - outcome) squared, with the outcome 1 or 0. Lower is",
        f"better. Ours: {f['mean_brier']}. Always saying 50% scores {ALWAYS_HALF}, so the",
        f"forecasts were **{_against_always_half(f['mean_brier'])}** that. {wins} of",
        f"{f['scored']} were won; always saying that share would score {share * (1 - share):.2f}, "
        "but only",
        "hindsight knows it.",
        "The sample is small, and no action depends on the forecasts.",
        "",
        "## Cost",
        "",
        "Real spending: **0**. The figures price the estimated tokens of a mocked model at an",
        "assumed rate. They compare runs and predict no bill.",
        "",
        *_table(
            "| Agent | Requests | Assumed USD |",
            [
                *[[k, v["requests"], v["cost_usd_assumed"]] for k, v in agents.items()],
                ["all", requests, m["cost_total_assumed"]],
            ],
        ),
        *_table("| Simulated day | Assumed USD |", list(m["cost_per_day"].items())),
    ]
    return "\n".join(lines).rstrip() + "\n"


def _hashes() -> Json:
    found = {}
    for shown in SHOWN:
        for path in sorted((ROOT / shown).rglob("*.jsonl")):
            name = path.relative_to(ROOT).as_posix()
            found[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def run(name: str) -> None:
    target = ROOT / "evals" / "results" / name
    if target.exists():
        sys.exit(f"{target} exists: results are never overwritten")
    script = _load("market/owner-script.yaml")
    with tempfile.TemporaryDirectory() as folder:
        home, shown = Path(folder) / "run", Path(folder) / "shown"
        home.mkdir()
        market = SalesWeeks(
            home,
            ROOT / "registry",
            _load("market/prospects/teams.yaml"),
            _load("market/prospects/conditions.yaml"),
            RuleBrain(),
            check,
            script=script,
            keep=lambda week, op: keep_memory(shown / "memory" / f"week-{week}", op),
        ).run()
        op = market.operator
        result = json.loads(json.dumps(measure(market, script)))
        _lines(shown / "traces" / "steps.jsonl", steps(op))
        export_jsonl(op.db, shown / "traces" / "events.jsonl")
        op.close()
        # Only our own generated files are replaced; the README files beside them stay.
        for old in [*(ROOT / "traces").glob("*.jsonl"), *(ROOT / "memory").glob("week-*/*.jsonl")]:
            old.unlink()
        shutil.copytree(shown, ROOT, dirs_exist_ok=True)
    target.mkdir(parents=True)
    text = json.dumps(result | {"files": _hashes()}, indent=1, ensure_ascii=False)
    (target / "summary.json").write_text(text + "\n", encoding="utf-8")
    _lines(target / "mail.jsonl", market.mail)
    _lines(target / "owner.jsonl", market.owner_log)
    (ROOT / "RESULTS.md").write_text(render(result, name), encoding="utf-8")


def problems() -> list[str]:
    page = (ROOT / "RESULTS.md").read_text(encoding="utf-8")
    name = page.split("evals/results/")[1].split("/")[0]
    stored = json.loads((ROOT / "evals/results" / name / "summary.json").read_text("utf-8"))
    found = [] if page == render(stored, name) else ["RESULTS.md is not what the run says"]
    return found + (["traces/ or memory/ changed"] if stored["files"] != _hashes() else [])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write", action="store_true", help="NAME: write the page again")
    args = parser.parse_args()
    if args.check:
        print("\n".join(found := problems()) or "ok")
        return int(bool(found))
    if not args.name:
        parser.error("a name, please")
    if args.write:
        stored = json.loads(
            (ROOT / "evals/results" / args.name / "summary.json").read_text("utf-8")
        )
        (ROOT / "RESULTS.md").write_text(render(stored, args.name), encoding="utf-8")
        return 0
    run(args.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
