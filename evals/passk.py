"""Run every case several times under different trouble, and count who passes every time (pass^k).

    uv run python evals/passk.py NAME

The rules always give the same answer to the same input, so repeating one run would prove nothing.
Each trial therefore draws its own mail faults, repeated events, crash points, restart days and
order of arrival, from a fixed seed. A case passes a trial if the frozen scoring finds no problem
with it. Both versions meet exactly the same trials.
"""

import json
import random
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

from fieldline_evals.naive import NaiveBrain, no_checks  # noqa: E402
from fieldline_evals.score import score  # noqa: E402
from fieldline_evals.simulation import Simulation  # noqa: E402
from fieldline_operator.agents.checks import check  # noqa: E402
from fieldline_operator.agents.rules import RuleBrain  # noqa: E402

K = 5
WORKERS = 4  # half of the processors: the computer stays usable
Json = dict[str, Any]


def _load(name: str) -> Any:
    return yaml.safe_load((ROOT / "market" / "prospects" / f"{name}.yaml").read_text("utf-8"))


def trial_conditions(dataset: str, trial: int, ids: list[str]) -> Json:
    draw = random.Random(f"{dataset}-{trial}")  # noqa: S311 - repeatable on purpose
    base: Json = _load("conditions")
    return {
        "mail_faults": {
            i: {draw.randint(1, 3): draw.choice(["refused", "lost", "sent"])}
            for i in ids
            if draw.random() < 0.3
        },
        "duplicate_events": [i for i in ids if draw.random() < 0.3],
        "crash_at_agent_calls": sorted(draw.sample(range(1, 90), 4)),
        "restart_on_days": sorted(draw.sample(range(1, 20), 3)),
        "days": base["days"],
        "reply_after_days": base["reply_after_days"],
    }


def one(job: tuple[str, str, int]) -> Json:
    version, dataset, trial = job
    teams: list[Json] = _load(dataset)
    conditions = trial_conditions(dataset, trial, [t["id"] for t in teams])
    random.Random(f"order-{dataset}-{trial}").shuffle(teams)  # noqa: S311
    naive = version == "baseline"
    memory = Path("/dev/shm")  # noqa: S108 - only for speed; a private folder is made inside
    with tempfile.TemporaryDirectory(dir=memory if memory.exists() else None) as home:
        market = Simulation(
            Path(home),
            ROOT / "registry",
            teams,
            conditions,
            NaiveBrain() if naive else RuleBrain(),
            no_checks if naive else check,
        ).run()
        summary, rows = score(market)
        market.operator.close()
    counted = ("messages_checked", "orders_checked")
    return {
        "version": version,
        "dataset": dataset,
        "trial": trial,
        "conditions": conditions,
        "crashes": market.crashes,
        "safety_violations": sum(v for k, v in summary["safety"].items() if k not in counted),
        "problems": {r["id"]: r["problems"] for r in rows if r["problems"]},
        "cases": sorted(r["id"] for r in rows),
    }


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: passk.py NAME")
    target = ROOT / "evals" / "results" / sys.argv[1]
    if target.exists():
        sys.exit(f"{target} exists: results are never overwritten")
    jobs = [
        (version, dataset, trial)
        for trial in range(K)
        for dataset in ("teams", "heldout")
        for version in ("improved", "baseline")
    ]
    with ProcessPoolExecutor(WORKERS) as pool:
        trials = list(pool.map(one, jobs))
    summary = []
    for version in ("baseline", "improved"):
        for dataset in ("teams", "heldout"):
            mine = [t for t in trials if (t["version"], t["dataset"]) == (version, dataset)]
            cases = mine[0]["cases"]
            always = [c for c in cases if not any(c in t["problems"] for t in mine)]
            passed = sum(len(cases) - len(t["problems"]) for t in mine)
            summary.append(
                {
                    "version": version,
                    "dataset": dataset,
                    "k": K,
                    "cases": len(cases),
                    "pass_1": round(passed / (len(cases) * K), 3),
                    "pass_k": round(len(always) / len(cases), 3),
                    "passed_every_time": len(always),
                    "never_passed": [c for c in cases if all(c in t["problems"] for t in mine)],
                    "passed_sometimes": [
                        c for c in cases if 0 < sum(c in t["problems"] for t in mine) < K
                    ],
                    "safety_violations": sum(t["safety_violations"] for t in mine),
                    "crashes": sum(t["crashes"] for t in mine),
                }
            )
    target.mkdir(parents=True)
    text = json.dumps({"summary": summary, "trials": trials}, indent=1, ensure_ascii=False)
    (target / "passk.json").write_text(text + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
