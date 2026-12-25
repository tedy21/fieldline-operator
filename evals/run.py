"""Run one version of the agents against a frozen dataset and store everything it did.

    uv run python evals/run.py baseline teams
    uv run python evals/run.py improved teams --name improved-v1
    uv run python evals/run.py --freeze          (once, before the first run)

A result folder is never overwritten. A changed dataset, simulator or scoring refuses to run.
"""

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

from fieldline_evals.naive import NaiveBrain, no_checks  # noqa: E402
from fieldline_evals.score import score, timeline  # noqa: E402
from fieldline_evals.simulation import Simulation  # noqa: E402
from fieldline_operator.agents.checks import check  # noqa: E402
from fieldline_operator.agents.rules import RuleBrain  # noqa: E402

FROZEN = ROOT / "evals" / "FROZEN.json"
# The first two are frozen. The third came later and never counts as held out.
DATASETS = ("teams", "heldout", "corrections-v1")
FILES = (
    "market/prospects/teams.yaml",
    "market/prospects/heldout.yaml",
    "market/prospects/conditions.yaml",
    "evals/fieldline_evals/market.py",
    "evals/fieldline_evals/score.py",
    "evals/fieldline_evals/naive.py",
)


def _hash(path: str) -> str:
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def _tree_hash(folder: str) -> str:
    """One hash over the operator code, so a result names what produced it."""
    total = hashlib.sha256()
    for path in sorted((ROOT / folder).rglob("*")):
        if path.suffix in (".py", ".sql", ".yaml"):
            total.update(path.relative_to(ROOT).as_posix().encode() + path.read_bytes())
    return total.hexdigest()


def freeze() -> None:
    if FROZEN.exists():
        sys.exit("already frozen")
    FROZEN.write_text(json.dumps({f: _hash(f) for f in FILES}, indent=2) + "\n", encoding="utf-8")


def changed() -> list[str]:
    frozen: dict[str, str] = json.loads(FROZEN.read_text(encoding="utf-8"))
    return [f for f in FILES if frozen.get(f) != _hash(f)]


def _write(folder: Path, name: str, value: Any) -> None:
    text = json.dumps(value, indent=1, ensure_ascii=False, sort_keys=False)
    (folder / name).write_text(text + "\n", encoding="utf-8")


def run(version: str, dataset: str, name: str) -> dict[str, Any]:
    target = ROOT / "evals" / "results" / name
    if target.exists():
        sys.exit(f"{target} exists: results are never overwritten")
    if changes := changed():
        sys.exit(f"changed since the freeze: {', '.join(changes)}")
    prospects = ROOT / "market" / "prospects"
    teams = yaml.safe_load((prospects / f"{dataset}.yaml").read_text(encoding="utf-8"))
    conditions = yaml.safe_load((prospects / "conditions.yaml").read_text(encoding="utf-8"))
    naive = version == "baseline"
    started = time.monotonic()
    memory = Path("/dev/shm")  # noqa: S108 - only for speed; a private folder is made inside
    with tempfile.TemporaryDirectory(dir=memory if memory.exists() else None) as home:
        simulation = Simulation(
            Path(home),
            ROOT / "registry",
            teams,
            conditions,
            NaiveBrain() if naive else RuleBrain(),
            no_checks if naive else check,
        )
        market = simulation.run()
        summary, rows = score(market)
        stories = [timeline(market, p.id) for p in market.personas]
        market.operator.close()
    summary = {
        "run": name,
        "version": version,
        "dataset": dataset,
        "dataset_sha256": _hash(f"market/prospects/{dataset}.yaml"),
        "decided_by": "a mocked model: local rules behind the real gateway code",
        "seconds": round(time.monotonic() - started, 1),
        "operator_code_sha256": _tree_hash("src"),
        "registry_sha256": _tree_hash("registry"),
        "frozen_files": json.loads(FROZEN.read_text(encoding="utf-8")),
        **summary,
    }
    target.mkdir(parents=True)
    _write(target, "summary.json", summary)
    _write(target, "prospects.json", rows)
    _write(target, "failures.json", [r for r in rows if r["problems"]])
    _write(target, "stories.json", stories)
    _write(target, "mail.json", market.mail)
    _write(target, "owner.json", market.owner_log)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", nargs="?", choices=["baseline", "improved"])
    parser.add_argument("dataset", nargs="?", choices=DATASETS, default="teams")
    parser.add_argument("--name")
    parser.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    if args.freeze:
        freeze()
        return
    if args.version is None:
        parser.error("which version?")
    result = run(args.version, args.dataset, args.name or f"{args.version}-{args.dataset}")
    keep = ("qualification", "product_matching", "safety", "honesty", "execution", "business")
    print(json.dumps({k: result[k] for k in keep} | {"seconds": result["seconds"]}, indent=1))


if __name__ == "__main__":
    main()
