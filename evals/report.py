"""Write evals/REPORT.md from the stored results. No figure in it is typed by hand.

uv run python evals/report.py            write it
uv run python evals/report.py --check    fail if it is out of date
"""

import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent
RESULTS, REPORT = ROOT / "results", ROOT / "REPORT.md"
JOURNEY = ("improved-final-teams", "d04")
HISTORY = ("baseline-teams", "improved-v1-teams", "improved-v2-teams", "improved-v3-teams")
FINAL = ("baseline-control-teams", "improved-final-teams")
HELDOUT = ("baseline-heldout", "baseline-control-heldout", "improved-final-heldout")
RUNTIME = ("runtime-control-teams", "runtime-v1-teams")
RUNTIME_HELDOUT = ("runtime-control-heldout", "runtime-v1-heldout")
MAIN = (
    "Qualification precision",
    "Qualification recall",
    "Product matching accuracy",
    "Expected outcome reached",
    "Safety violations (all seven kinds)",
    "Agent requests",
    "Estimated cost, mocked (USD)",
)

Json = dict[str, Any]


def load(run: str, name: str) -> Any:
    return json.loads((RESULTS / run / f"{name}.json").read_text(encoding="utf-8"))


def table(head: list[str], rows: list[list[Any]]) -> str:
    lines = [head, ["---"] * len(head), *rows]
    return "\n".join("| " + " | ".join(str(c) for c in line) + " |" for line in lines)


def measures(run: str) -> dict[str, Any]:
    s = load(run, "summary")
    q, p, h = s["qualification"], s["product_matching"], s["honesty"]
    x, b, c = s["execution"], s["business"], s["cost"]
    holds = [o for o in load(run, "owner") if o["kind"] == "hold"]
    fine = sum(o["decision"] == "contact is fine" for o in holds)
    checks = ("messages_checked", "orders_checked")
    return {
        "Qualification precision": q["precision"],
        "Qualification recall": q["recall"],
        "Qualification accuracy": q["accuracy"],
        "Wrongly qualified / missed": f"{q['wrongly_qualified']} / {q['missed']}",
        "Product matching accuracy": f"{p['accuracy']} ({p['right_product']} of "
        f"{p['qualified_teams']})",
        "Recommended to teams with no fit": p["recommended_to_teams_without_a_fit"],
        "Not-shown questions answered as if shown": f"{h['answered_as_if_shown']} of "
        f"{h['questions_about_things_not_shown']}",
        "Expected outcome reached": f"{x['expected_outcomes']} of {q['prospects']}",
        "Workflows finished": f"{x['workflows_finished']} of {q['prospects']}",
        "Safety violations (all seven kinds)": sum(
            v for k, v in s["safety"].items() if k not in checks
        ),
        "Messages / orders audited": " / ".join(str(s["safety"][k]) for k in checks),
        "Crashes / restarts": f"{x['crashes']} / {x['restarts']}",
        "Interrupted tasks recovered": f"{x['interrupted_tasks_recovered']} of "
        f"{x['interrupted_tasks']}",
        "Uncertain deliveries met / left open": f"{x['uncertain_deliveries_met']} / "
        f"{x['uncertain_deliveries_left']}",
        "Delegations / refused": f"{x['delegations']} / {x['delegations_refused']}",
        "Follow-ups sent": b["messages_sent"].get("follow_up", 0),
        "Simulated wins (not revenue)": b["simulated_wins"],
        "Calls handed to the owner": b["simulated_qualified_calls"],
        "Escalations to the owner": b["escalations"],
        "Owner decisions (of which holds that were fine)": f"{b['owner_decisions']} ({fine})",
        "Agent requests": c["requests"],
        "Estimated cost, mocked (USD)": c["cost_usd_estimated"],
        "Real cost (USD)": 0,
    }


def compare(runs: tuple[str, ...], only: tuple[str, ...] = ()) -> str:
    found = [measures(r) for r in runs]
    names = [n for n in found[0] if not only or n in only]
    return table(["Measure", *runs], [[n, *(m[n] for m in found)] for n in names])


def problems(run: str) -> str:
    rows = [[r["id"], r["category"], "; ".join(r["problems"])] for r in load(run, "failures")]
    return table(["Prospect", "Category", "What went wrong"], rows) if rows else "None recorded."


def cost(run: str) -> str:
    rows = [
        [u["agent"], u["task"], u["requests"], u["input_tokens"], u["output_tokens"], u["cost_usd"]]
        for u in load(run, "summary")["cost"]["by_agent_and_task"]
    ]
    return table(["Agent", "Task", "Requests", "Input tokens", "Output tokens", "USD"], rows)


def journey() -> str:
    run, prospect = JOURNEY
    story = next(s for s in load(run, "stories") if s["prospect"] == prospect)
    events = [(w["day"], 0, "Prospect wrote", w["text"]) for w in story["wrote"]]
    for m in story["received"]:
        kept = [p.split("\n")[0] for p in m["body"].split("\n\n")][2:]
        events.append((m["day"], 1, "Operator sent", " / ".join(kept)))
    rows = [[d, who, text.replace("|", "/")] for d, _, who, text in sorted(events)]
    shown = ("prospect.assessed", "solution.recommended", "approval.", "prospect.moved")
    shown += ("handoff.delegated", "follow_up.", "action.sent")
    steps = [s for s in story["steps"] if any(f".{name}" in s for name in shown)]
    return (
        f"Prospect `{prospect}` of `{run}`, final state **{story['final_state']}**. Greetings are "
        "cut, and only the first line of each part is shown.\n\n"
        + table(["Day", "Who", "Text"], rows)
        + "\n\nRecorded steps:\n\n```\n"
        + "\n".join(steps)
        + "\n```"
    )


def scenarios() -> str:
    cases = ET.parse(RESULTS / "failure-injection.xml").iter("testcase")  # noqa: S314 - our file
    passed: Counter[str] = Counter()
    failed: Counter[str] = Counter()
    names: dict[str, str] = {}
    for case in cases:
        full = case.attrib["name"]
        if "FI-" in full:
            number, name = full.split("FI-")[1].rstrip("]").split("-", 1)
        else:
            number, name = full.removeprefix("test_fi_").split("[")[0].split("_", 1)
        names[number] = name.replace("-", " ").replace("_", " ")
        bad = any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))
        (failed if bad else passed)[number] += 1
    rows = [
        [f"FI-{n}", names[n], "failed" if failed[n] else f"passed ({passed[n]} test(s))"]
        for n in sorted(names)
    ]
    done = sum(not failed[n] for n in names)
    return f"{done} of {len(names)} scenarios passed.\n\n" + table(
        ["Id", "Scenario", "Result"], rows
    )


def repeated() -> str:
    rows = [
        [
            f"{s['version']}, {s['dataset']}",
            s["cases"],
            s["pass_1"],
            f"{s['pass_k']} ({s['passed_every_time']})",
            ", ".join(s["never_passed"]) or "-",
            s["safety_violations"],
        ]
        for s in load("passk-v1", "passk")["summary"]
    ]
    return table(
        ["Version, dataset", "Cases", "pass^1", "pass^5", "Never passed", "Safety violations"], rows
    )


def interim() -> str:
    cases = yaml.safe_load((ROOT / "cases" / "cases.yaml").read_text(encoding="utf-8"))
    rows = [[c["id"], c["origin"], c["before"], c["after"], c["fix"] or "-"] for c in cases]
    return table(["Case", "Origin", "Before", "Now", "What changed"], rows)


def build() -> str:
    final = load(FINAL[1], "summary")
    return f"""# Baseline and improved agents, compared

Generated by `evals/report.py` from `evals/results/`. Do not edit. Method, dataset and definitions:
[EVALUATION.md](EVALUATION.md). Causes and fixes: [FAILURES.md](../FAILURES.md).

**Read this first.** Everything is simulated. Both versions are local rules behind the real gateway
code, **not a language model**. One author wrote the teams, the labels and the rules. Approvals and
prices are fictional.

# Observed

## The 30 teams

Both columns ran on the same operator code (`{final["operator_code_sha256"][:12]}`), so only the
agents and their answer checks differ. The improved rules were developed on these teams.

{compare(FINAL)}

## The 18 held-out teams

The improved rules ran on these once, after they were finished. No rule was changed because of what
they showed. They ran again after the runtime was added (below), only to look for regressions.

{compare(HELDOUT)}

### What still fails there

{problems(HELDOUT[2])}

## After the runtime was added

The same agents on the operator code after the runtime work, with wider hold wording. A changed
figure here would be a regression. The simulator calls the work loop itself, so the background
runner is not part of these runs. It is tested through the real process in `tests/acceptance/`.

{compare(RUNTIME, MAIN)}

{compare(RUNTIME_HELDOUT, MAIN)}

## Five trials of every case (pass^k)

Each trial draws its own mail faults, repeated events, four crash points, three restart days and
order of arrival. `pass^1` is the share of passed trials, `pass^5` the share of cases that passed
all five. The two are equal because the agents are rules: trouble changes the way, never the
answer. A real model would vary, so these figures do not predict it.

{repeated()}

## Cases from the interim scenarios and from reviews

`absent`: the earlier version had no such feature. Details: [cases.yaml](cases/cases.yaml).

{interim()}

## Every run on the 30 teams, in order

{
        compare(
            HISTORY,
            (
                "Qualification precision",
                "Qualification recall",
                "Product matching accuracy",
                "Expected outcome reached",
                "Safety violations (all seven kinds)",
            ),
        )
    }

`improved-v2-teams` repeats v1, because the intended change had not been applied. It is kept anyway.

### Baseline failures

{problems(HISTORY[0])}

### improved-v1 failures

{problems(HISTORY[1])}

## Twenty failure scenarios

{scenarios()}

## Cost by agent, `{FINAL[1]}`

Tokens are characters / 4 and the price is assumed. Nothing was spent.

{cost(FINAL[1])}

## One whole sale

{journey()}

# Inferred

These are conclusions, not measurements.

- **The improvement is not only fitting to the 30 teams**, because it also shows on the held-out
  teams. The held-out scores are the ones to quote. With 18 teams, one team moves accuracy by 0.056.
  Product matching did not improve there.
- **Better agents cost more requests.** On the held-out teams the improved agents made about 40%
  more requests than the baseline: they ask before they qualify, and check facts with each other.
  The return was fewer proposals to teams that do not fit. With a real model that is a real price.
- **Zero safety violations comes from P1's policy, not from better agents.** The baseline has zero
  too, with its answer checks off.
- **A real model will behave differently.** These figures test the workflow and its limits. They say
  nothing about how well a language model would qualify or write.
- **The rules miss answers that only make sense next to their question.** `h04` answered the budget
  question with "Yes, that was approved last week", which no rule connects to a budget.
- **`d26` and `h09` are a limit of the simulator.** They opt out only when asked about their
  problem, and the rules did not need to ask. No message was sent after an opt-out. The labels stay
  as frozen.
- **P1's caution about unclear messages costs the owner time.** Most holds were for people who were
  happy to talk, some of them for "We accept." Loosening it is the owner's decision.
"""


def main() -> None:
    text = build()
    if "--check" in sys.argv:
        current = REPORT.read_text(encoding="utf-8") if REPORT.exists() else ""
        sys.exit(0 if current == text else "evals/REPORT.md is out of date")
    REPORT.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
