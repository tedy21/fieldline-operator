"""Force cut-off model answers, and count the people who hear nothing. No language model is called.

    uv run python evals/cutoff.py NAME

After a proposal, a person asks a question. The mocked model's answers then stop at the output
limit: `broken` ends in the middle of the JSON; `closed` still parses, but its list of questions is
empty. `once` spoils the first attempt of each task, `always` every attempt. Five questions stand
for five trials: the rules behind the mock give one answer to one text, so a plain repeat proves
nothing. Every trial runs in both review modes. In `every_reply`, the setting for a real run, a
reply counts as `owner`: it waits for approval.
"""

import json
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import fields, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "evals"), str(ROOT / "src")]

from fieldline_evals.market import MockedModel, VirtualClock, simulated_registry  # noqa: E402
from fieldline_operator.adapters.sandbox.mail import SandboxMail  # noqa: E402
from fieldline_operator.adapters.sandbox.model import ScriptedModel  # noqa: E402
from fieldline_operator.agents.rules import RuleBrain  # noqa: E402
from fieldline_operator.config import Settings  # noqa: E402
from fieldline_operator.gateway.gateway import GatewayConfig, ModelPrice  # noqa: E402
from fieldline_operator.messaging.inbox import IncomingEvent  # noqa: E402
from fieldline_operator.persistence import repositories as repo  # noqa: E402
from fieldline_operator.policy.model import EVERY_REPLY, UNCLEAR_ONLY  # noqa: E402
from fieldline_operator.ports.model import ModelRequest, ModelResponse  # noqa: E402
from fieldline_operator.runtime import Operator  # noqa: E402
from run import _tree_hash  # noqa: E402

NEED = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month."
)
QUESTIONS = (
    "Can you prove that the same event is never handled twice?",
    "How do you handle a release that fails?",
    "Which evidence do you have for your tests?",
    "What does the pilot cost?",
    "Does it work with a private repository?",
)
# The code from before the fix had no place for a finish reason. That was the fault.
REPORTS_FINISH = "finish_reason" in {f.name for f in fields(ModelResponse)}
AGENTS = ("qualification", "product", "conversation")
WORKERS = 4  # half of the processors: the computer stays usable


class CutOff:
    def __init__(self, shape: str, how_often: str) -> None:
        self._good = MockedModel(RuleBrain())
        self._shape, self._always = shape, how_often == "always"
        self._seen: Counter[str] = Counter()
        self.on = False

    def __call__(self, request: ModelRequest) -> ModelResponse:
        good = self._good.complete(request, 1)
        data = json.loads(request.prompt)
        same = json.dumps([data["task"], data["input"], data["context"]])
        self._seen[same] += 1
        if not self.on or (self._seen[same] > 1 and not self._always):
            return self._finish(good, "end_turn")
        value = json.loads(good.text)
        if self._shape == "broken":
            return self._finish(replace(good, text=good.text[: len(good.text) // 2]), "max_tokens")
        if value["status"] == "completed" and "questions" in value["result"]:
            value["result"]["questions"] = []
        return self._finish(replace(good, text=json.dumps(value)), "max_tokens")

    @staticmethod
    def _finish(response: ModelResponse, reason: str) -> ModelResponse:
        known: dict[str, Any] = {"finish_reason": reason} if REPORTS_FINISH else {}
        return replace(response, **known)


def trial(review: str, shape: str, how_often: str, question: str) -> str:
    """What the person or the owner got after the question: `reply`, `owner` or `silence`."""
    memory = Path("/dev/shm")  # noqa: S108 - only for speed; a private folder is made inside
    with tempfile.TemporaryDirectory(dir=memory if memory.exists() else None) as folder:
        home = Path(folder) / "home"
        model = CutOff(shape, how_often)
        gateway = GatewayConfig(
            enabled=True,
            models=dict.fromkeys(AGENTS, "mocked"),
            prices={"mocked": ModelPrice(Decimal(3), Decimal(15))},
        )
        registry = simulated_registry(ROOT / "registry", Path(folder) / "registry")
        mail = SandboxMail(home / "mail.jsonl")
        settings = Settings(home=home, registry_dir=registry, gateway=gateway, reply_review=review)
        operator = Operator(settings, mail, ScriptedModel(model), VirtualClock())
        operator.start()
        try:
            operator.start_session("run-1", {})
            _write(operator, "evt-1", NEED)
            sent, told = len(mail.sent()), _with_owner(operator)
            model.on = True
            _write(operator, "evt-2", question)
            operator.beat()
            operator.work()
            if len(mail.sent()) > sent:
                return "reply"
            return "owner" if _with_owner(operator) - told else "silence"
        finally:
            operator.close()


def _write(operator: Operator, event_id: str, text: str) -> None:
    payload = {"from_address": "ana@acme.sim.test", "text": text}
    operator.deliver(IncomingEvent("run-1", event_id, "message.received", payload))
    operator.work()


def _with_owner(operator: Operator) -> set[str]:
    """Notes, and replies that wait for an approval. By id: a new message replaces what waited."""
    with operator.db.read() as conn:
        notes = {f"note {n}" for n, _ in enumerate(repo.list_notifications(conn))}
        return notes | {a.approval_id for a in repo.pending_approvals(conn)}


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: cutoff.py NAME")
    target = ROOT / "evals" / "results" / sys.argv[1]
    if target.exists():
        sys.exit(f"{target} exists: results are never overwritten")
    jobs = [
        (review, shape, how_often, question)
        for review in (UNCLEAR_ONLY, EVERY_REPLY)
        for shape in ("closed", "broken")
        for how_often in ("once", "always")
        for question in QUESTIONS
    ]
    with ProcessPoolExecutor(WORKERS) as pool:
        results = list(pool.map(trial, *zip(*jobs, strict=True)))
    rows: dict[str, dict[str, int]] = {}
    silent = []
    for (review, shape, how_often, question), result in zip(jobs, results, strict=True):
        row = rows.setdefault(
            f"{review}: {shape}, {how_often}", {"reply": 0, "owner": 0, "silence": 0}
        )
        row[result] += 1
        if result == "silence":
            silent.append([review, shape, how_often, question])
    summary = {
        "run": sys.argv[1],
        "decided_by": "a mocked model: local rules behind the real gateway code",
        "operator_code_sha256": _tree_hash("src"),
        "trials_per_row": len(QUESTIONS),
        "after_the_question": rows,
        "silent": silent,
    }
    target.mkdir(parents=True)
    text = json.dumps(summary, indent=1, ensure_ascii=False)
    (target / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
