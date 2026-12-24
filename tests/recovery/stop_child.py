"""One owner command as a real process that kills itself with SIGKILL at a chosen point.

Usage: stop_child.py STAGE COMMAND [ARGS...]. Not a test module; see test_stop_kill.py.
"""

import functools
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

from fieldline_operator.adapters import cli
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.messaging.outbox import Outbox
from fieldline_operator.persistence.db import Database
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.runtime import Operator

# stage -> the method after which the process dies
STAGES: dict[str, tuple[Any, str]] = {
    "file-written": (KillSwitch, "write_file"),
    "recorded-not-committed": (Operator, "_stop_all"),
    "committed-not-waited": (Outbox, "quiesce"),
    "not-reported": (Operator, "stop"),
    "resume-not-committed": (KillSwitch, "resume"),
    "resumed": (Operator, "resume"),
    "copied-not-stopped": (Database, "backup"),
}


def die_after(owner: Any, name: str) -> None:
    real = getattr(owner, name)

    @functools.wraps(real)
    def dying(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGKILL)

    setattr(owner, name, dying)


def hang_while_sending() -> None:
    """The request is out, and stays out until somebody kills this process."""

    def send(self: Any, message: Any) -> str:
        Path(os.environ["FIELDLINE_HOME"], "sending").touch()
        time.sleep(60)
        raise AssertionError("nobody killed this process")

    SandboxMail.send = send  # type: ignore[method-assign]


if __name__ == "__main__":
    if sys.argv[1] in STAGES:
        die_after(*STAGES[sys.argv[1]])
    if sys.argv[1] == "sending":
        hang_while_sending()
        settings = cli.Settings.from_env(os.environ)
        clock = cli.FileClock(settings.clock_file)  # type: ignore[arg-type]
        world = cli.World(settings, clock)
        operator = Operator(settings, world.mail, clock=clock, orders=world.orders)
        world.connect(operator)
        operator.start()
        operator.work()
    else:
        sys.exit(cli.main(sys.argv[2:]))
