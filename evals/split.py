"""What three roles change against one agent that would see the same things at once.

    uv run python evals/split.py            write evals/results/split.json
    uv run python evals/split.py --check    is it still what traces/steps.jsonl says?

Computed from the contexts that were recorded in the simulated sales weeks. Nobody built the single
agent and no answers are compared, so this shows exposure and size, not quality."""

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STEPS = ROOT / "traces" / "steps.jsonl"
RESULT = ROOT / "evals" / "results" / "split.json"


def chars(items: list[dict[str, Any]]) -> int:
    return sum(item["chars"] for item in items)


def has_messages(items: list[dict[str, Any]]) -> bool:
    return any(item["origin"] == "customer" for item in items)


def measure() -> dict[str, Any]:
    """One piece of work is one trace: an event or a follow-up, with all the steps it caused."""
    work: dict[str, list[tuple[str, list[dict[str, Any]]]]] = defaultdict(list)
    full: list[tuple[dict[str, int], list[dict[str, Any]]]] = []
    for line in STEPS.read_text(encoding="utf-8").splitlines():
        step = json.loads(line)
        for context in step["context"]:
            work[step["trace_id"]].append((context["agent"], context["items"]))
            full.append((context["budgets"], context["items"]))
    split = [(agent, items) for steps in work.values() for agent, items in steps]
    single = {
        trace: list({(i["recipe"], i["id"], i["sha256"]): i for _, s in steps for i in s}.values())
        for trace, steps in work.items()
    }
    judged = [t for t, steps in work.items() if any(agent == "product" for agent, _ in steps)]
    evidence = [items for agent, items in split if agent == "product"]
    sections: dict[str, dict[str, int]] = {}
    for budgets, items in full:
        for section, budget in budgets.items():
            used = chars([i for i in items if i["section"] == section])
            entry = sections.setdefault(section, {"budget_chars": budget, "largest_use_chars": 0})
            entry["largest_use_chars"] = max(entry["largest_use_chars"], used)
    return {
        "source": "traces/steps.jsonl",
        "sections": dict(sorted(sections.items())),
        "pieces_of_work": len(work),
        "three_roles": {
            "contexts": len(split),
            "evidence_contexts": len(evidence),
            "evidence_contexts_with_messages_of_the_prospect": sum(map(has_messages, evidence)),
            "largest_context_chars": max(chars(items) for _, items in split),
            "all_chars": sum(chars(items) for _, items in split),
        },
        "one_agent_computed": {
            "contexts": len(single),
            "evidence_contexts": len(judged),
            "evidence_contexts_with_messages_of_the_prospect": sum(
                has_messages(single[t]) for t in judged
            ),
            "largest_context_chars": max(map(chars, single.values())),
            "all_chars": sum(map(chars, single.values())),
        },
    }


def main() -> int:
    text = json.dumps(measure(), indent=1) + "\n"
    if "--check" in sys.argv[1:]:
        same = RESULT.read_text(encoding="utf-8") == text
        print("ok" if same else f"{RESULT.relative_to(ROOT)} is not what the traces say")
        return int(not same)
    RESULT.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
