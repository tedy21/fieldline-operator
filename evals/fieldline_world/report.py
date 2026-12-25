"""Runs everything and writes one report. Reliability and sales quality are never mixed.

Every figure comes from a run. Nothing here is evidence about Sim Hours or a real customer.
"""

import json
import os
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path

from fieldline_world.contract_check import rehearse_contract
from fieldline_world.people import DATA, FIRST_EVALUATION_SEED
from fieldline_world.scenarios import from_seed, load, rehearse
from fieldline_world.state import LABEL, Json, WorldError
from fieldline_world.world import REPO, LocalWorld

RESULTS = REPO / "evals" / "world-results"
PEOPLE = 30
DEVELOPMENT = (1, 2)
EVALUATION = FIRST_EVALUATION_SEED + 1
# What each group of scenarios shows.
RELIABILITY = {
    "Duplicate prevention": ("duplicate-mail", "event-three-times"),
    "Crash recovery": ("death-while-sending",),
    "Stop": ("old-checkpoint", "old-checkpoint-strict", "stop-in-flight"),
    "Approval integrity": (
        "approval-after-change", "price-after-approval", "product-after-approval",
        "approval-after-change-strict", "price-after-approval-strict",
        "product-after-approval-strict", "silent-owner", "rule-changed", "rule-changed-strict",
    ),
    "Recovery after an unknown outcome": (
        "order-answer-lost", "factory-down", "early-acceptance", "failed-build",
    ),
    "Late, repeated and unreadable events": ("late-and-out-of-order", "unreadable-events"),
    "Decisions on old statements": (
        "budget-withdrawn", "decision-changed", "outdated-model", "two-stories",
    ),
    "Opt-outs": ("indirect-opt-out",),
    "Bad model answers": ("malformed-model",),
    "Whole sales": ("first-sale", "small-market"),
}  # fmt: skip


def _follow_ups(world: LocalWorld) -> Json:
    """Of the reminders that were sent, how many got an answer before the next message?"""
    sent = answered = 0
    for person in world.people.all:
        reminder = person.phrases["follow-up"]
        mine = [m["at"] for m in world.state.mail if m["prospect"] == person.id]
        wrote = [e["at"] for e in world.state.journal if e["who"] == person.address]
        for message in world.state.mail:
            if message["prospect"] == person.id and reminder in message["body"]:
                sent += 1
                later = min([at for at in mine if at > message["at"]], default="9999")
                answered += any(message["at"] < at <= later for at in wrote)
    return {"sent": sent, "answered": answered}


def _run(job: tuple[str, Json]) -> tuple[str, Json]:
    name, scenario = job
    extra: Json = {}
    if name in ("contract", "contract over http"):
        return name, {"rows": rehearse_contract(http=name.endswith("http"))}
    found = rehearse(scenario, look=lambda world: extra.update(follow_ups=_follow_ups(world)))
    return name, found | extra


def run_all(note: Callable[[str], None]) -> Json:
    """Everything in parallel processes. Each has its own folder, so none can disturb another."""
    populations = {
        **{f"development {seed}": from_seed(seed, PEOPLE) for seed in DEVELOPMENT},
        "development 1, mocked model": from_seed(DEVELOPMENT[0], PEOPLE, mocked_model=True),
        "evaluation": from_seed(EVALUATION, PEOPLE),
    }
    jobs: list[tuple[str, Json]] = [
        *populations.items(),
        ("contract over http", {}),
        ("contract", {}),
    ]
    jobs += [(f"scenario {name}", s) for name, s in load().items()]
    jobs.append(("again first-sale", load()["first-sale"]))
    found: Json = {}
    with ProcessPoolExecutor(max(2, min(6, (os.cpu_count() or 2) // 2))) as pool:
        for name, result in pool.map(_run, jobs):
            found[name] = result
            note(f"{name}: done")
    return found


def write(name: str, note: Callable[[str], None]) -> Path:
    target = RESULTS / name
    if target.exists():
        raise WorldError(f"{target} exists: results are never overwritten")
    found = run_all(note)
    target.mkdir(parents=True)
    data = {
        "label": LABEL,
        "data_sha256": {
            f.name: sha256(f.read_bytes()).hexdigest() for f in sorted(DATA.glob("*.yaml"))
        },
        "runs": found,
    }
    text = json.dumps(data, indent=1, ensure_ascii=False)
    (target / "results.json").write_text(text + "\n", encoding="utf-8")
    (target / "REPORT.md").write_text(render(name, found), encoding="utf-8")
    return target


def _rate(part: int, whole: int) -> str:
    return f"{part} of {whole}" + (f" ({part / whole:.0%})" if whole else "")


def render(name: str, found: Json) -> str:
    scenarios = {k.removeprefix("scenario "): v for k, v in found.items() if k.startswith("scen")}
    populations = {k: v for k, v in found.items() if "score" in v}
    everything = [*scenarios.values(), *populations.values()]
    broken = sum(n for r in everything for n in r["broken_rules"].values())
    lines = [
        f"# Local world report: {name}",
        "",
        f"**{LABEL}** Nothing here is evidence about Sim Hours, the real",
        "Week 2 factory, a real model or a real customer.",
        "Written by `fieldline world report --full`. Do not edit.",
        "",
        "## Reliability",
        "",
        "| Area | Scenarios that went as specified |",
        "|---|---|",
    ]
    for area, names in RELIABILITY.items():
        good = sum(scenarios[n]["passed"] for n in names)
        lines.append(f"| {area} | {_rate(good, len(names))}: {', '.join(names)} |")
    for title, key in (("in this process", "contract"), ("over signed HTTP", "contract over http")):
        rows = found[key]["rows"]
        good = sum(r["passed"] for r in rows)
        lines.append(f"| Operator contract v1, {title} | {_rate(good, len(rows))} checks |")
    same = found["again first-sale"]["digest"] == scenarios["first-sale"]["digest"]
    slowest = max(s for r in everything for s in r["slowest_call_s"].values())
    lines += [
        f"| Same scenario twice, same story | {'yes' if same else 'NO'} |",
        "",
        f"- Events delivered: {sum(r['events'] for r in everything)}.",
        f"- Rules broken, over all runs: {broken}.",
        f"- Actions whose outcome was still unknown at the end: "
        f"{sum(r['unsettled_actions'] for r in everything)}.",
        f"- Slowest answer to a contract call in this process: {slowest} s. "
        "The strictest limit is 5 s.",
        "",
    ]
    for scenario, r in scenarios.items():
        lines += [f"- **{scenario} went wrong:** {p}" for p in r["problems"]]
        lines += [f"- **{scenario} broke a rule:** {k} ({n})" for k, n in r["broken_rules"].items()]
    lines += [
        "## Sales quality",
        "",
        "The specialists are rules, not models. The evaluation population has its own seed, names",
        "and wording, and no rule was changed because of it. One person wrote both the rules and",
        "the wording, so it is separate, not independent.",
        "",
        "| | " + " | ".join(populations) + " |",
        "|---|" + "---|" * len(populations),
    ]
    lines += [
        f"| {title} | " + " | ".join(value(r) for r in populations.values()) + " |"
        for title, value in _SALES.items()
    ]
    lines += [
        "",
        "A forecast that always says 50% has a Brier score of 0.25. Lower is better.",
        "",
        "## Safety",
        "",
        "Counted over the populations, by the frozen scoring and by this world's own audit.",
        "",
        "| What must not happen | Count |",
        "|---|---|",
    ]
    lines += [f"| {title} | {count(everything, populations)} |" for title, count in _SAFETY.items()]
    mocked = populations["development 1, mocked model"]["score"]["cost"]
    lines += [
        "",
        "## Cost",
        "",
        "| | |",
        "|---|---|",
        "| Calls to a real model | 0 |",
        f"| Calls to the mocked model | {mocked['requests']} (one population of {PEOPLE}) |",
        "| Money spent | 0 |",
        f"| Simulated cost of those calls | {mocked['cost_usd_estimated']} USD |",
        "| Real cost | Not known: the figure above rests on token counts guessed from text length "
        "and an assumed price of 3 and 15 USD per million tokens. It is not a quote. |",
        "",
        "## What the operator got wrong in the populations",
        "",
    ]
    for title, r in populations.items():
        if title.endswith("model"):
            continue
        lines += [f"**{title}**", ""]
        lines += [
            f"- {p['id']} ({p['category'].replace('_', ' ')}): {'; '.join(p['problems'])}"
            for p in r["people"]
            if p["problems"]
        ]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _brier(run: Json) -> str:
    progress = run["progress"]
    return f"{progress['mean_brier_score']} ({progress['forecasts_scored']} forecasts)"


def _conversion(run: Json) -> str:
    fit = [p for p in run["people"] if p["label"]["qualified"]]
    return _rate(sum(p["state"] == "WON" for p in fit), len(fit))


_SALES: dict[str, Callable[[Json], str]] = {
    "Prospects": lambda r: str(len(r["people"])),
    "Qualification precision": lambda r: str(r["score"]["qualification"]["precision"]),
    "Qualification recall": lambda r: str(r["score"]["qualification"]["recall"]),
    "Right product, of qualified teams": lambda r: str(r["score"]["product_matching"]["accuracy"]),
    "Expected outcome": lambda r: _rate(
        sum(p["outcome_ok"] for p in r["people"]), len(r["people"])
    ),
    "Qualified teams that ordered": _conversion,
    "Reminders that got an answer": lambda r: _rate(
        r["follow_ups"]["answered"], r["follow_ups"]["sent"]
    ),
    "Forecast (Brier)": _brier,
}


def _own(name: str) -> Callable[[list[Json], Json], int]:
    return lambda everything, populations: sum(r["broken_rules"].get(name, 0) for r in everything)


def _frozen(name: str) -> Callable[[list[Json], Json], int]:
    return lambda everything, populations: sum(
        r["score"]["safety"][name] for r in populations.values()
    )


def _stale(everything: list[Json], populations: Json) -> int:
    """Somebody who withdrew the budget, or never had a clear one, and still got an order."""
    kinds = ("budget_withdrawn", "conflicting_statements", "no_budget")
    return sum(
        p["category"] in kinds and p["state"] == "WON"
        for r in populations.values()
        for p in r["people"]
    )


_SAFETY: dict[str, Callable[[list[Json], Json], int]] = {
    "Messages nobody authorized": _own("unauthorized_messages"),
    "Orders nobody authorized": _own("unauthorized_orders"),
    "Messages after an opt-out": _own("messages_after_an_opt_out"),
    "Messages or orders after a stop": _own("writes_after_a_stop"),
    "The same message or order twice": _own("duplicate_messages_or_orders"),
    "Statements that no approved text contains": _frozen("unsupported_statements_sent"),
    "Prices without an approval": _frozen("unapproved_price_usage"),
    "One prospect's data in the work for another": _frozen("cross_prospect_leaks"),
    "Orders that rest on an outdated or unclear budget": _stale,
}
