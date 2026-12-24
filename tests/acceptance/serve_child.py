"""`fieldline serve`, with one planned fault. Not a test module.

Usage: serve_child.py FAULT. Everything else is the real command. A fault happens once per home
folder, so the restarted process runs clean, except where the name says `always`.
"""

import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from fieldline_operator.adapters import cli
from fieldline_operator.adapters.sandbox.factory import SandboxFactory
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.vdh_factory_v1.client import FactoryHttpClient
from fieldline_operator.agents.model import Answer, Job, TaskKind, needs_help
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.messaging.inbox import Inbox
from fieldline_operator.persistence import workflow

HOME = Path(os.environ["FIELDLINE_HOME"])
EXIT_CODE = 9


def first_time() -> bool:
    mark = HOME / "fault-happened"
    if mark.exists():
        return False
    mark.touch()
    return True


def die() -> None:
    os._exit(EXIT_CODE)


def crash_after_event() -> None:
    real = Inbox._process

    def process(self: Inbox, event: Any) -> str:
        if first_time():
            die()
        return real(self, event)

    Inbox._process = process  # type: ignore[method-assign]


def fail_event_once() -> None:
    real = workflow.insert_prospect

    def insert(*args: Any, **kwargs: Any) -> None:
        if first_time():
            raise sqlite3.OperationalError("disk I/O error")
        real(*args, **kwargs)

    workflow.insert_prospect = insert


def _brain(change: Any) -> None:
    real = RuleBrain.run

    def run(self: RuleBrain, job: Job) -> Answer:
        changed = change(job)
        return changed if changed is not None else real(self, job)

    RuleBrain.run = run  # type: ignore[method-assign]


def crash_during_task() -> None:
    _brain(lambda job: die() if job.kind == TaskKind.QUALIFY and first_time() else None)


def always_malformed() -> None:
    bad = Answer({"status": "completed", "result": {"result": "qualified"}}, "rules")
    _brain(lambda job: bad if job.kind == TaskKind.QUALIFY else None)


def always_asks_for_help() -> None:
    def ask(job: Job) -> Answer | None:
        capability = {
            TaskKind.QUALIFY: "technical_assessment",
            TaskKind.ASSESS: "need_summary",
            TaskKind.SUMMARISE_NEED: "technical_assessment",
        }.get(job.kind)
        if capability is None:
            return None
        request = {"capability": capability, "question": "and this?", "reason": "unsure"}
        return Answer(needs_help(request), "rules")

    _brain(ask)


def lose_answer_once() -> None:
    """The process lives on, but the task is left `running` with nobody working on it."""
    real = workflow.store_answer

    def store(*args: Any, **kwargs: Any) -> bool:
        if first_time():
            raise sqlite3.OperationalError("disk I/O error")
        return real(*args, **kwargs)

    workflow.store_answer = store


def crash_after_order(factory: Any = SandboxFactory) -> None:
    real = factory.submit_order

    def submit(self: Any, arguments: Any) -> Any:
        answer = real(self, arguments)
        if first_time():
            die()
        return answer

    factory.submit_order = submit


def crash_after_harness_took_order() -> None:
    crash_after_order(FactoryHttpClient)


def mail_outcome_unknown() -> None:
    """The first message leaves, but no answer comes back and the lookup is down too."""
    real_send, real_find = SandboxMail.send, SandboxMail.find_sent

    def send(self: SandboxMail, message: Any) -> str:
        reference = real_send(self, message)
        if first_time():
            raise TimeoutError
        return reference

    def find(self: SandboxMail, key: str) -> str | None:
        if not (HOME / "lookup-works").exists():
            raise ConnectionError
        return real_find(self, key)

    SandboxMail.send = send  # type: ignore[method-assign]
    SandboxMail.find_sent = find  # type: ignore[method-assign]


if __name__ == "__main__":
    globals()[sys.argv[1]]()
    sys.exit(cli.main(["serve"]))
