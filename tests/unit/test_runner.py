"""The background worker: when it runs, when it stays quiet, and what a failure does to it."""

import threading
import time
from typing import Any

from fieldline_operator.executor.orchestrator import WorkReport
from fieldline_operator.executor.runner import Runner


class FakeWorker:
    def __init__(self) -> None:
        self.todo = 0
        self.held: set[str] = set()
        self.fail = 0
        self.worked: list[frozenset[str]] = []
        self.busy = threading.Lock()

    def has_work(self, skip: frozenset[str]) -> bool:
        return self.todo > 0 or bool(self.held - skip)

    def work(self, max_steps: int, *, reconcile: bool, skip: frozenset[str]) -> WorkReport:
        assert not reconcile, "lookups belong to the heartbeat"
        assert self.busy.acquire(blocking=False), "two turns at the same time"
        try:
            self.worked.append(skip)
            if self.fail:
                self.fail -= 1
                raise RuntimeError
            self.todo = 0
            return WorkReport(dispatched=dict.fromkeys(self.held - skip, "approved"))
        finally:
            self.busy.release()


def _until(condition: Any) -> None:
    end = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.005)


def test_an_idle_operator_does_no_work_between_heartbeats() -> None:
    worker, beats = FakeWorker(), []
    runner = Runner(worker, lambda: beats.append(1), heartbeat_s=3600)
    assert [runner.turn() for _ in range(5)] == [False] * 5
    assert (len(beats), worker.worked) == (1, [])


def test_a_wake_up_does_not_wait_for_the_tick() -> None:
    worker = FakeWorker()
    runner = Runner(worker, lambda: None, tick_s=30, heartbeat_s=3600)
    runner.start()
    time.sleep(0.05)
    worker.todo = 1
    started = time.monotonic()
    runner.wake()
    _until(lambda: worker.worked)
    assert time.monotonic() - started < 2
    assert runner.close()


def test_an_action_that_could_not_leave_waits_for_the_next_heartbeat() -> None:
    worker = FakeWorker()
    worker.held = {"out-1"}
    runner = Runner(worker, lambda: None, heartbeat_s=3600)
    assert runner.turn() is True
    assert [runner.turn() for _ in range(5)] == [False] * 5
    assert worker.worked == [frozenset()]
    runner._next_beat = 0  # the next heartbeat is due
    runner.turn()
    assert worker.worked == [frozenset(), frozenset()]


def test_a_failure_does_not_end_the_worker_and_slows_it_down() -> None:
    worker = FakeWorker()
    worker.todo, worker.fail = 1, 3
    runner = Runner(worker, lambda: None, tick_s=0.02, heartbeat_s=3600)
    started = time.monotonic()
    runner.start()
    _until(lambda: worker.todo == 0)
    assert len(worker.worked) == 4
    assert time.monotonic() - started >= 0.02 * (2 + 4 + 8)
    assert runner.close()


def test_a_failing_heartbeat_does_not_stop_later_ones() -> None:
    beats = []

    def beat() -> None:
        beats.append(1)
        if len(beats) == 1:
            raise RuntimeError

    runner = Runner(FakeWorker(), beat, tick_s=0.01, heartbeat_s=0.01)
    runner.start()
    _until(lambda: len(beats) > 2)
    assert runner.close()
