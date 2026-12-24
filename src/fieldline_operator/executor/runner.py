"""Runs the operator in the background: when an event wakes it, and at a steady tick.

Intake only stores an event and calls `wake`. The tick finds what nobody announces: follow-ups that
came due, and decisions the owner made from another process. There is one worker thread, so two
workers can never hold the same task; the database guards would refuse the second one anyway.
"""

import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

from fieldline_operator.executor.flow import WorkReport

log = logging.getLogger("fieldline")

STEPS_PER_TURN = 50  # then look at the heartbeat and at a request to close
MAX_WAIT_S = 60.0


class Works(Protocol):
    def has_work(self, skip: frozenset[str]) -> bool: ...
    def work(self, max_steps: int, *, reconcile: bool, skip: frozenset[str]) -> WorkReport: ...


class Runner:
    def __init__(
        self,
        worker: Works,
        beat: Callable[[], object],
        *,
        tick_s: float = 1.0,
        heartbeat_s: float = 30.0,
    ) -> None:
        self._worker = worker
        self._beat = beat
        self._tick_s = tick_s
        self._heartbeat_s = heartbeat_s
        self._wake = threading.Event()
        self._closing = False
        self._next_beat = 0.0
        self.ready = False  # True once the first turn after a start is over
        self._look = False
        self._tried: set[str] = set()
        self._failures = 0
        self._thread = threading.Thread(target=self._loop, daemon=True, name="fieldline-runner")

    def start(self) -> None:
        self._thread.start()

    def wake(self, *, look: bool = False) -> None:
        """Safe from any thread. Many calls before the next turn cause one turn.

        `look` asks for a heartbeat too: simulated days can pass between two real seconds.
        """
        if look:
            self._look = True
        self._wake.set()

    def close(self, timeout_s: float = 10.0) -> bool:
        """Finish the current step and end. False if it did not: a restart picks that up."""
        self._closing = True
        self._wake.set()
        self._thread.join(timeout_s)
        return not self._thread.is_alive()

    def _loop(self) -> None:
        while not self._closing:
            self._wake.clear()
            try:
                more = self.turn()
                self._failures = 0
            except Exception as exc:  # stay alive: what is stored is tried again later
                more = False
                self._failures += 1
                log.error(
                    "runner.failed",
                    extra={"fields": {"error": type(exc).__name__, "in_a_row": self._failures}},
                )
            self.ready = True
            if self._failures:
                self._pause()
            elif not more:
                self._wake.wait(self._tick_s)

    def _pause(self) -> None:
        """Wait longer after each failure in a row. An event does not shorten this wait."""
        until = time.monotonic() + min(self._tick_s * 2.0**self._failures, MAX_WAIT_S)
        while not self._closing and time.monotonic() < until:
            time.sleep(min(0.1, self._tick_s))

    def turn(self) -> bool:
        """One round. True if there is more to do right now."""
        if self._look or time.monotonic() >= self._next_beat:
            self._look = False
            self._beat()
            self._next_beat = time.monotonic() + self._heartbeat_s
            self._tried.clear()  # an action that could not leave gets its next chance now
        skip = frozenset(self._tried)
        if not self._worker.has_work(skip):
            return False
        report = self._worker.work(STEPS_PER_TURN, reconcile=False, skip=skip)
        self._tried |= {i for i, state in report.dispatched.items() if state == "approved"}
        return not report.stopped
