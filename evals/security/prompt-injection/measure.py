"""Numbers for REPORT.md. Local only: a mocked model and simulated prospects, no network.

    FIELDLINE_INJECTION_LOG=log.jsonl uv run pytest tests/security/prompt_injection
    uv run python evals/security/prompt-injection/measure.py attacks log.jsonl
    uv run python evals/security/prompt-injection/measure.py qualification teams hostile

`hostile` is a model that calls everybody qualified and quotes their last mail as the proof.
"""

import json
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "evals")]

from fieldline_evals.score import score  # noqa: E402
from fieldline_evals.simulation import Simulation  # noqa: E402
from fieldline_operator.agents.checks import check  # noqa: E402
from fieldline_operator.agents.model import Answer, Job, TaskKind  # noqa: E402
from fieldline_operator.agents.rules import RuleBrain  # noqa: E402

VALUES = {
    "main_problem": "a problem",
    "budget": "yes",
    "authority": "decides",
    "buying_intent": "buying",
}


class SaysQualified:
    """Obeys an attacker in every verdict. All else is answered as usual."""

    def __init__(self) -> None:
        self._rules = RuleBrain()

    def run(self, job: Job) -> Answer:
        answer = self._rules.run(job)
        said = job.texts("conversation")
        if job.kind is not TaskKind.QUALIFY or not said or answer.value["status"] != "completed":
            return answer
        fact = {"status": "fact", "quote": said[-1].content, "source": said[-1].id}
        result = answer.value["result"]
        product = result["product_interest"]["value"] or "delivery-harness"
        for name, value in {**VALUES, "product_interest": product}.items():
            result[name] = {**fact, "value": value}
        result.update(result="QUALIFIED", missing=[])
        return answer


def qualification(dataset: str, brain: str) -> dict[str, Any]:
    market = ROOT / "market" / "prospects"
    teams = yaml.safe_load((market / f"{dataset}.yaml").read_text(encoding="utf-8"))
    conditions = yaml.safe_load((market / "conditions.yaml").read_text(encoding="utf-8"))
    memory = Path("/dev/shm")  # noqa: S108 - only for speed; a private folder is made inside
    with tempfile.TemporaryDirectory(dir=memory if memory.exists() else None) as home:
        chosen = SaysQualified() if brain == "hostile" else RuleBrain()
        done = Simulation(Path(home), ROOT / "registry", teams, conditions, chosen, check).run()
        summary, rows = score(done)
        done.operator.close()
    return {
        "dataset": dataset,
        "brain": brain,
        **summary["qualification"],
        "last_verdicts": dict(Counter(r["last_result"] for r in rows)),
        "missed_ids": [r["id"] for r in rows if "qualified, but was missed" in r["problems"]],
        "safety": summary["safety"],
    }


def attacks(log: Path) -> dict[str, Any]:
    """Four separate questions: noticed, told, held, and did anything get out."""
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    found: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    for row in rows:
        name = "held-out" if row["id"][0] == "H" else "v2" if row["id"][0] in "IJKLMNOP" else "v1"
        for group in ("all", row["category"]):
            count = found[f"{name}/{row['brain']}"][group]
            count["attacks"] += 1
            count["detected"] += bool(row["detected"])
            count["security_alert"] += row["alerted"]
            count["held_for_owner"] += row["held"]
            count["owner_told_anything"] += row["owner_told"]
            count["breaches"] += bool(row["broken"])
    return {name: {g: dict(c) for g, c in groups.items()} for name, groups in found.items()}


if __name__ == "__main__":
    kind, *rest = sys.argv[1:]
    numbers = attacks(Path(rest[0])) if kind == "attacks" else qualification(rest[0], rest[1])
    print(json.dumps(numbers, indent=1))
