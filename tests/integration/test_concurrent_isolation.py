"""Many prospects at once, from many threads: nobody's words reach anybody else's agents."""

import threading
from typing import Any

from fieldline_operator.agents.brain import prompt_for, system_for
from fieldline_operator.agents.model import Answer, Job
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.persistence import workflow

PEOPLE = 12
WORKERS = 4


def address(number: int) -> str:
    return f"p{number:02}@market.sim.test"


def secret(number: int) -> str:
    return f"SECRET-{number:02}-ONLY"


class Watching(RuleBrain):
    """The real rules. Keeps the exact text that a model would have been given."""

    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []

    def run(self, job: Job) -> Answer:
        self.prompts.append((job.task_id, system_for(job) + prompt_for(job)))
        return super().run(job)


def test_no_prompt_task_or_mail_contains_another_prospect(make_harness, sales_settings) -> None:
    brain = Watching()
    h = make_harness(using=sales_settings, brain=brain)
    errors: list[BaseException] = []
    delivered = threading.Event()

    def guarded(work: Any, *args: Any) -> None:
        try:
            work(*args)
        except BaseException as exc:
            errors.append(exc)

    def deliver(number: int) -> None:
        for part in range(3):
            text = (
                f"Hello, our project is called {secret(number)} and we want help with it. We have "
                f"a backlog of changes for our backend service. We need to know that the same "
                f"event is not handled twice when it is repeated."
            )
            if part:
                text = f"{secret(number)}: we have a budget and I decide. We want to start soon."
            h.deliver(
                f"{number}-{part}",
                from_address=address(number),
                from_name=f"Person {secret(number)}",
                text=text,
            )

    def work() -> None:
        while not delivered.is_set():
            h.op.work()
        h.op.work()

    workers = [threading.Thread(target=guarded, args=(work,)) for _ in range(WORKERS)]
    senders = [threading.Thread(target=guarded, args=(deliver, n)) for n in range(PEOPLE)]
    for thread in (*workers, *senders):
        thread.start()
    for thread in senders:
        thread.join(60)
    delivered.set()
    for thread in workers:
        thread.join(60)
    assert errors == []
    assert not any(t.is_alive() for t in (*workers, *senders))

    owner_of: dict[str, int] = {}
    for number in range(PEOPLE):
        for task in h.tasks(address(number)):
            owner_of[task.task_id] = number
            stored = f"{task.input_json}{task.output_json}{task.help_json}"
            assert not any(secret(o) in stored for o in range(PEOPLE) if o != number)
            with h.op.db.read() as conn:
                records = [r.manifest_json for r in workflow.contexts_of(conn, task.task_id)]
            assert not any(secret(o) in r for r in records for o in range(PEOPLE) if o != number)
    own = 0
    for task_id, prompt in brain.prompts:
        number = owner_of[task_id]
        assert not any(secret(o) in prompt for o in range(PEOPLE) if o != number)
        own += secret(number) in prompt
    assert own >= PEOPLE * 3  # the check can see secrets: each one reached its own agents
    assert {h.prospect(address(n)).state for n in range(PEOPLE)} == {"SOLUTION_PROPOSED"}
    for message in h.mail.sent():
        number = int(message["recipient"][1:3])
        assert not any(secret(o) in message["body"] for o in range(PEOPLE) if o != number)
    keys = [m["key"] for m in h.mail.sent()]
    assert len(keys) == len(set(keys))
