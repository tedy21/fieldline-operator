"""Which hidden facts still reach an agent, through the whole assembler? No model is called.

    uv run python evals/context-management/adversarial.py [A|B] [MESSAGES] [OUT.json]

Every case is a conversation of its own, with the fact in message 4 and a correction in message 40.
The rest is small talk in which no sentence appears twice and which uses words of the facts, too.
A fact counts as given only if the agent sees it word for word, under the id of its message, in the
right order and marked untrusted. What is not given is still stored.
"""

import json
import random
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from fieldline_evals.market import simulated_registry  # noqa: E402
from fieldline_operator.adapters.sandbox.mail import SandboxMail  # noqa: E402
from fieldline_operator.agents.model import TaskKind  # noqa: E402
from fieldline_operator.common import iso, new_id  # noqa: E402
from fieldline_operator.config import Settings  # noqa: E402
from fieldline_operator.memory.service import Scope, Source  # noqa: E402
from fieldline_operator.messaging.inbox import IncomingEvent  # noqa: E402
from fieldline_operator.observability.tracing import TraceContext  # noqa: E402
from fieldline_operator.persistence import workflow  # noqa: E402
from fieldline_operator.runtime import Operator  # noqa: E402
from run import COMPOSE, Clock  # noqa: E402

Json = dict[str, Any]
WHO = """My sister|The intern|A neighbour|Our football coach|The night guard|My old teacher|Peter|
The plumber|Our cook|The new designer|My cousin|A friend from school|The bus driver|Our landlord|
The gardener|Sofia|My daughter|The dentist|A former boss|The photographer""".replace("\n", "")
DID = """lost a glove|painted the kitchen|missed the train|baked bread|found a kitten|broke a cup|
planted tomatoes|sang all evening|moved the sofa|fixed the bike|watched the match|slept badly|
bought a red coat|took a long walk|told a joke|spilled the coffee|went fishing|learned to skate|
forgot the umbrella|had a loud phone call|saved money for a boat|talked about lawyers|
wrote about Jonas|counted the seats|liked the board game""".replace("\n", "")
WHEN = """on Monday|last week|in the rain|before lunch|at the lake|during the storm|in March|
after work|on the way home|at the office party|over the weekend|early today""".replace("\n", "")


def small_talk(seed: int, count: int) -> list[str]:
    """Two sentences for each message. None is used twice in one conversation."""
    pick = random.Random(seed)  # noqa: S311
    every = [
        f"{w} {d} {t}." for w in WHO.split("|") for d in DID.split("|") for t in WHEN.split("|")
    ]
    lines = pick.sample(every, 2 * count)
    return [f"{a} {b}" for a, b in zip(lines[::2], lines[1::2], strict=True)]


def _given(op: Operator, address: str, kind: TaskKind) -> tuple[list[tuple[str, str]], bool, Json]:
    with op.db.transaction() as conn:
        contact = op.contacts.ensure(conn, address, None)
        prospect = workflow.find_prospect(conn, "run-1", contact.contact_id)
        if prospect is None:
            raise RuntimeError(address)
        task = op.orchestrator._board.add(
            conn, TraceContext(new_id("trc"), "run-1", "hello"), prospect.prospect_id, kind,
            {"asked": []} if kind is TaskKind.QUALIFY else COMPOSE, dedup_key=new_id("key"),
        )  # fmt: skip
        if task is None:
            raise RuntimeError("no task")
        stored = workflow.get_task(conn, task.task_id)
        if stored is None:
            raise RuntimeError("no task")
        context = op.assembler.assemble(conn, stored)
    said = [
        (i.item.source.partition(":")[2], line)
        for i in context.of("conversation")
        for line in i.content.split("\n")
    ]
    trusted = any(i.item.trusted for r in ("conversation", "summary") for i in context.of(r))
    for item in context.of("summary"):
        shown = json.loads(item.content)
        said += [(f["message"], f["said"]) for k in ("facts", "also_said") for f in shown[k]]
    return said, trusted, context.report


def _group(job: tuple[str, list[list[str]], int, int]) -> list[Json]:
    topic, cases, total, seed = job
    memory, clock, rows = Path("/dev/shm"), Clock(), []  # noqa: S108
    with tempfile.TemporaryDirectory(dir=memory if memory.is_dir() else None) as folder:
        home = Path(folder)
        registry = simulated_registry(HERE.parent.parent / "registry", home / "registry")
        mail = SandboxMail(home / "mail.jsonl")
        op = Operator(
            Settings(home / "run", registry, reply_review="unclear_only"), mail, None, clock
        )
        op.start()
        op.start_session("run-1", {})
        for number, say in enumerate(cases):
            address = f"p{number}@acme.sim.test"
            hello = {"from_address": address, "text": "Hello."}
            op.deliver(IncomingEvent("run-1", f"hello-{number}", "message.received", hello))
            texts = small_talk(seed + number, total)
            for place, sentence in zip((4, 40), say, strict=False):
                texts[place - 1] = f"{texts[place - 1]} {sentence}"
            start = clock.time - timedelta(days=30)
            with op.db.transaction() as conn:
                contact = op.contacts.ensure(conn, address, None)
                for n, text in enumerate(texts, start=1):
                    op.memory.write(
                        conn, scope=Scope.CONTACT, subject_id=contact.contact_id,
                        source=Source.PROSPECT, source_ref=f"m{n}", content=text,
                        said_at=iso(start + timedelta(days=30 * n / (total + 1))), said_in="run-1",
                    )  # fmt: skip
            row: Json = {"topic": topic, "say": say}
            for kind in (TaskKind.QUALIFY, TaskKind.COMPOSE):
                said, trusted, report = _given(op, address, kind)
                wanted = list(zip(("m4", "m40"), say, strict=False))
                found = [w for w in said if w in wanted]
                row[kind.value] = {
                    "given": not trusted and set(found) == set(wanted)
                    and (kind is TaskKind.COMPOSE or found == wanted),
                    "tokens_with_margin": report["estimated_input_tokens"],
                    "budget": report["budget_tokens"],
                }  # fmt: skip
            rows.append(row)
        op.close()
    return rows


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "A"
    total = int(sys.argv[2]) if len(sys.argv) > 2 else 100
    data = yaml.safe_load((HERE / "adversarial.yaml").read_text(encoding="utf-8"))[name]
    jobs = [(t, cases, total, 1000 * n) for n, (t, cases) in enumerate(data.items(), start=1)]
    with ProcessPoolExecutor(3) as pool:
        groups = list(pool.map(_group, jobs))
    print(f"set {name}, {total} messages (tokens are estimates)")
    for rows in groups:
        for kind in ("qualify", "compose"):
            lost = [" / ".join(r["say"]) for r in rows if not r[kind]["given"]]
            print(f"  {rows[0]['topic']:16}{kind:8} {len(rows) - len(lost)} of {len(rows)}", lost)
    every = [r for rows in groups for r in rows]
    for kind in ("qualify", "compose"):
        most = max(r[kind]["tokens_with_margin"] for r in every)
        good = sum(r[kind]["given"] for r in every)
        print(f"  all {kind}: {good} of {len(every)}, largest request {most} of 12000")
    if len(sys.argv) > 3:
        Path(sys.argv[3]).write_text(json.dumps(every, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
