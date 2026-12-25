"""Measures how the operator works through many prospects at once, one thread at a time.

    uv run python evals/bench_flow.py 10 50 100 [--agent-ms 200] [--out FILE]

Synthetic and local: simulated market registry, local mail file, rules instead of a model. Every
prospect writes twice. The first message needs all three specialists and ends in a sent proposal.
The second asks for a pilot and ends in a pause for the owner. All first messages arrive together,
from another thread, while the worker runs.

`--agent-ms` lets each specialist answer that much later, as a model would.
"""

import argparse
import json
import resource
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from fieldline_evals.market import simulated_registry
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.agents.model import Answer, Job
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.config import Settings
from fieldline_operator.executor.flow import SalesFlow
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.runtime import Operator

ROOT = Path(__file__).resolve().parent.parent
MESSAGES = (
    "We have a backlog of changes for our Python backend service. We have a budget and I decide. "
    "We want to start this month. The same event must not be handled twice.",
    "Please describe the pilot.",
)

spent: dict[str, float] = defaultdict(float)
calls: dict[str, int] = defaultdict(int)


def timed(owner: Any, method: str, name: str) -> None:
    real: Callable[..., Any] = getattr(owner, method)

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        began = time.perf_counter()
        try:
            return real(*args, **kwargs)
        finally:
            spent[name] += time.perf_counter() - began
            calls[name] += 1

    setattr(owner, method, wrapper)


class FixedClock:
    """The simulated price is valid from January."""

    def now(self) -> datetime:
        return datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


class SlowBrain(RuleBrain):
    delay_s = 0.0

    def run(self, job: Job) -> Answer:
        calls["specialist"] += 1
        time.sleep(self.delay_s)
        return super().run(job)


def size(home: Path, name: str) -> int:
    return sum(f.stat().st_size for f in home.glob(f"{name}*"))


def one(prospects: int, agent_ms: float) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder) / "home"
        registry = simulated_registry(ROOT / "registry", Path(folder) / "registry")
        brain = SlowBrain()
        brain.delay_s = agent_ms / 1000
        op = Operator(
            Settings(home=home, registry_dir=registry, reply_review="unclear_only"),
            SandboxMail(home / "mail.jsonl"),
            clock=FixedClock(), brain=brain,
        )  # fmt: skip
        op.start()
        op.start_session("bench", {})

        waits: list[float] = []
        arrived: dict[str, float] = {}
        intake: list[float] = []
        lock_waits: list[float] = []

        real_run = SalesFlow.run

        def run(self: SalesFlow, case: Any, turn: Any) -> None:
            if case.event_id in arrived:
                waits.append(time.perf_counter() - arrived.pop(case.event_id))
            began = time.perf_counter()
            real_run(self, case, turn)
            spent["graph"] += time.perf_counter() - began
            calls["graph"] += 1

        SalesFlow.run = run  # type: ignore[method-assign]
        for method in ("put", "put_writes"):
            timed(SqliteSaver, method, "checkpoint_write")
        timed(SqliteSaver, "get_tuple", "checkpoint_read")

        class Watched(sqlite3.Connection):
            def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
                if sql != "BEGIN IMMEDIATE":
                    return super().execute(sql, *args)
                began = time.perf_counter()
                try:
                    return super().execute(sql)
                finally:
                    lock_waits.append(time.perf_counter() - began)

        plain = sqlite3.connect
        sqlite3.connect = lambda *a, **k: plain(*a, **{"factory": Watched, **k})  # type: ignore

        def deliver(round_: int) -> None:
            for n in range(prospects):
                event_id = f"r{round_}-{n}"
                payload = {"from_address": f"p{n}@bench.sim.test", "text": MESSAGES[round_]}
                began = time.perf_counter()
                arrived[event_id] = began
                op.deliver(IncomingEvent("bench", event_id, "message.received", payload))
                intake.append(time.perf_counter() - began)

        began = time.perf_counter()
        for round_ in range(len(MESSAGES)):
            sender = threading.Thread(target=deliver, args=(round_,))
            sender.start()
            while sender.is_alive() or op.has_work():
                op.work(reconcile=False)
            sender.join()
        total = time.perf_counter() - began

        with op.db.read() as conn:
            sent = conn.execute("SELECT COUNT(*) FROM outbox WHERE state = 'sent'").fetchone()[0]
            held = conn.execute("SELECT COUNT(*) FROM outbox WHERE state = 'pending'").fetchone()[0]
        if (sent, held) != (prospects, prospects):
            raise SystemExit(f"the workload did not end as planned: {sent} sent, {held} held")
        op.close()
        threads = prospects * len(MESSAGES)
        waits.sort()
        lock_waits.sort()
        intake.sort()
        checkpoint = spent["checkpoint_write"] + spent["checkpoint_read"]
        return {
            "prospects": prospects,
            "events": threads,
            "agent_ms": agent_ms,
            "total_s": round(total, 2),
            "per_prospect_ms": round(1000 * total / prospects),
            "events_per_s": round(threads / total, 1),
            "queue_wait_s": {
                "median": round(waits[len(waits) // 2], 2),
                "max": round(waits[-1], 2),
            },
            "graph_s": round(spent["graph"], 2),
            "graph_ms_per_event": round(1000 * spent["graph"] / threads),
            "checkpoint_write_s": round(spent["checkpoint_write"], 2),
            "checkpoint_read_s": round(spent["checkpoint_read"], 2),
            "checkpoint_share": round(checkpoint / total, 3),
            "checkpoint_writes_per_event": round(calls["checkpoint_write"] / threads, 1),
            "specialist_calls_per_event": round(calls["specialist"] / threads, 1),
            "write_lock": {
                "transactions": len(lock_waits),
                "over_1ms": sum(w > 0.001 for w in lock_waits),
                "p99_ms": round(1000 * lock_waits[int(len(lock_waits) * 0.99)], 1),
                "max_ms": round(1000 * lock_waits[-1], 1),
            },
            "intake_ms": {
                "median": round(1000 * intake[len(intake) // 2], 1),
                "max": round(1000 * intake[-1], 1),
            },
            "peak_memory_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
            "graph_db_kb_per_thread": round(size(home, "graph.db") / threads / 1024),
            "graph_db_mb": round(size(home, "graph.db") / 1e6, 1),
            "operator_db_mb": round(size(home, "operator.db") / 1e6, 1),
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("prospects", type=int, nargs="+")
    parser.add_argument("--agent-ms", type=float, default=0.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if len(args.prospects) == 1:
        found = [one(args.prospects[0], args.agent_ms)]
    else:  # a process each, so that memory and patches do not mix
        found = []
        for count in args.prospects:
            command = [sys.executable, __file__, str(count), "--agent-ms", str(args.agent_ms)]
            done = subprocess.run(command, check=True, capture_output=True, text=True)  # noqa: S603
            found += json.loads(done.stdout)
    text = json.dumps(found, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
