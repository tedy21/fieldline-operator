"""Measure what an agent is given, and what it can still find, in long conversations.

    uv run python evals/context-management/run.py OUT.json

Runs on any version of the package that is on the path, so the same script measured the code before
the upgrade. No model is called: the rules answer from the assembled context alone, and the check
that guards every answer is applied. Tokens are the estimate of `context/tokens.py`.
"""

import importlib.util
import json
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from fieldline_evals.market import simulated_registry  # noqa: E402
from fieldline_operator.adapters.sandbox.mail import SandboxMail  # noqa: E402
from fieldline_operator.agents.brain import prompt_for, system_for  # noqa: E402
from fieldline_operator.agents.checks import check  # noqa: E402
from fieldline_operator.agents.model import Agent, Job, TaskKind, completed  # noqa: E402
from fieldline_operator.agents.rules import RuleBrain  # noqa: E402
from fieldline_operator.common import iso, new_id  # noqa: E402
from fieldline_operator.config import Settings  # noqa: E402
from fieldline_operator.context.assembler import ContextError, SuppliedItem  # noqa: E402
from fieldline_operator.messaging.inbox import IncomingEvent  # noqa: E402
from fieldline_operator.observability.tracing import TraceContext  # noqa: E402
from fieldline_operator.persistence import workflow  # noqa: E402
from fieldline_operator.runtime import Operator  # noqa: E402

Json = dict[str, Any]
SENDER = "ana@acme.sim.test"
COMPOSE = {
    "purpose": "answer", "topics": [], "questions": [], "product_id": None,
    "first_contact": False, "call_requested": False,
}  # fmt: skip
REPEATS = 5


def _counter() -> Any:
    """The same counter for every version that is measured."""
    path = HERE.parent.parent / "src/fieldline_operator/context/tokens.py"
    if not path.exists():
        path = Path(sys.argv[2])
    spec = importlib.util.spec_from_file_location("measured_tokens", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.EstimatedTokens()


class Clock:
    def __init__(self) -> None:
        self.time = datetime(2027, 1, 4, 8, tzinfo=UTC)

    def now(self) -> datetime:
        return self.time


def written(case: Json, small_talk: list[str], total: int) -> list[str]:
    keys = {k["n"]: k["text"] for k in case["keys"]}
    # A number makes every filler different, as real ones are.
    return [
        keys.get(n) or f"{small_talk[n % len(small_talk)]} This is note {n}."
        for n in range(1, total + 1)
    ]


def measure(case: Json, small_talk: list[str], total: int, home: Path, counter: Any) -> Json:
    clock = Clock()
    registry = simulated_registry(HERE.parent.parent / "registry", home / "registry")
    op = Operator(
        Settings(home / "run", registry, reply_review="unclear_only"),
        SandboxMail(home / "mail.jsonl"),
        None,
        clock,
    )
    op.start()
    op.start_session("run-1", {})
    start = clock.time
    for n, text in enumerate(written(case, small_talk, total), start=1):
        clock.time = start + timedelta(days=case["days"]) * (n / total)
        payload = {"from_address": SENDER, "text": text}
        op.deliver(IncomingEvent("run-1", f"m{n}", "message.received", payload))
    found: Json = {"id": case["id"], "scenario": case["scenario"], "messages": total}
    for kind, task_input in ((TaskKind.QUALIFY, {"asked": []}), (TaskKind.COMPOSE, COMPOSE)):
        found[kind.value] = _one_task(op, kind, task_input, case, counter)
    op.close()
    return found


def _one_task(op: Operator, kind: TaskKind, task_input: Json, case: Json, counter: Any) -> Json:
    with op.db.transaction() as conn:
        contact = op.contacts.ensure(conn, SENDER, None)
        prospect = workflow.find_prospect(conn, "run-1", contact.contact_id)
        prospect = _have(prospect)
        # The operator stops at 80 tasks for one person. The context is measured without that.
        ctx = TraceContext(new_id("trc"), "run-1", "m1")
        op.orchestrator._board._over_limit = lambda *_: False  # type: ignore[method-assign]
        task = op.orchestrator._board.add(
            conn, ctx, prospect.prospect_id, kind, task_input, dedup_key=new_id("key")
        )
        task = _have(task)
        stored = workflow.get_task(conn, task.task_id)
        stored = _have(stored)
    times, context = [], None
    for _ in range(REPEATS):
        began = time.perf_counter()
        try:
            with op.db.transaction() as conn:
                context = op.assembler.assemble(conn, stored)
        except ContextError as exc:
            return {"refused": str(exc)}
        times.append((time.perf_counter() - began) * 1000)
    context = _have(context)
    job = Job(
        stored.task_id, Agent(stored.agent), kind, json.loads(stored.input_json or "{}"), context,
        1, "run-1", "", "m1",
    )  # fmt: skip
    result: Json = {
        "input_tokens": counter.count(system_for(job) + prompt_for(job)),
        "messages_given": len(context.of("conversation")) + len(context.of("recent")),
        "left_out": len(context.dropped),
        "first_ms": round(times[0], 1),
        "again_ms": round(sorted(times[1:])[len(times) // 2 - 1], 1),
    }
    return result | (_facts(op, job, case) if kind is TaskKind.QUALIFY else {})


def _facts(op: Operator, job: Job, case: Json) -> Json:
    """Does the record say the right thing, for the right reason, and does it pass the check?"""
    answer = RuleBrain().run(job).value
    if answer["status"] == "needs_help":  # whether the product can do it is not the subject here
        shown = {"question": "", **completed({"verdict": "shown", "claim_ids": []})}
        item = replace(job.texts("request")[0].item, content=json.dumps(shown))
        items = (*job.context.items, SuppliedItem("help", item))
        job = replace(job, context=replace(job.context, items=items))
        answer = RuleBrain().run(job).value
    record = answer["result"]
    events = {i.id: i.item.source.partition(":")[2] for i in job.texts("conversation")}
    wrong = [f"{k} is {record[k]['value']}" for k, v in case["values"].items()
             if record[k]["value"] != v]  # fmt: skip
    unsourced = [
        k for k, n in case["expect"].items() if events.get(record[k]["source"] or "") != f"m{n}"
    ]
    with op.db.read() as conn:
        problems = check(job, record, op.registry.catalog(conn), iso(op.clock.now())[:10])
    return {
        "facts": len(case["values"]),
        "facts_right": len(case["values"]) - len(wrong),
        "sources": len(case["expect"]),
        "sources_right": len(case["expect"]) - len(unsourced),
        "result_right": record["result"] == case["result"],
        "wrong": wrong,
        "source_lost": unsourced,
        "check_problems": problems,
    }


def _have[T](value: T | None) -> T:
    if value is None:
        raise RuntimeError("the operator did not store what was expected")
    return value


def _alone(job: tuple[Json, list[str], int]) -> Json:
    memory = Path("/dev/shm")  # noqa: S108 - thousands of small commits need no real disk here
    with tempfile.TemporaryDirectory(dir=memory if memory.is_dir() else None) as folder:
        return measure(*job, Path(folder), _counter())


def main() -> int:
    data = yaml.safe_load((HERE / "conversations.yaml").read_text(encoding="utf-8"))
    sizes = [(c, c["messages"]) for c in data["conversations"]]
    sizes += [(data["conversations"][0], n) for n in (10, 25, 50, 200, 400)]
    with ProcessPoolExecutor(4) as pool:  # every conversation has its own database
        rows = list(pool.map(_alone, [(c, data["small_talk"], n) for c, n in sizes]))
    for row in rows:
        print(json.dumps(row))
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
