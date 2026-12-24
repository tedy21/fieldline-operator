"""The mailbox, the factory and the model of the local world, with trouble on request.

Each trouble is planned by number, and the count is in a file, so that it does not happen a second
time to a process that was started again.
"""

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fieldline_evals.market import MockedModel, SimulatedCrash
from fieldline_operator.adapters.sandbox.factory import SandboxFactory
from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.agents.rules import RuleBrain
from fieldline_operator.common import Clock
from fieldline_operator.ports.mail import NotSentError, OutgoingMessage
from fieldline_operator.ports.model import ModelRequest, ModelResponse
from fieldline_world.people import DOMAIN
from fieldline_world.state import Json


def die() -> None:
    """The process dies here, as far as the operator can tell. A test may really kill it."""
    raise SimulatedCrash


class Counts:
    def __init__(self, path: Path) -> None:
        self._path = path

    def next(self, name: str) -> int:
        """Stored before the thing that it counts happens."""
        counts = json.loads(self._path.read_text(encoding="utf-8")) if self._path.exists() else {}
        counts[name] = counts.get(name, 0) + 1
        fresh = self._path.with_suffix(".new")
        fresh.write_text(json.dumps(counts), encoding="utf-8")
        fresh.replace(self._path)
        return int(counts[name])


class MessageSimulator(SandboxMail):
    """`plan`: prospect id, then message number, then what goes wrong.

    refused: certainly not sent. lost: no answer, and it never arrived. sent: it arrived, but no
    answer came back. dies_before, dies_after: the process dies. stop: a stop comes meanwhile.
    """

    def __init__(self, path: Path, plan: dict[str, Json], counts: Counts) -> None:
        super().__init__(path)
        self._plan = {
            f"{who}@{DOMAIN}": {int(n): what for n, what in faults.items()}
            for who, faults in plan.items()
        }
        self._counts = counts
        self.die: Callable[[], None] = die
        self.stop_now: Callable[[], None] = lambda: None

    def send(self, message: OutgoingMessage) -> str:
        number = self._counts.next(message.recipient)
        trouble = self._plan.get(message.recipient, {}).get(number)
        if trouble == "refused":
            raise NotSentError("simulated refusal")
        if trouble == "dies_before":
            self.die()
        if trouble == "lost":
            raise TimeoutError
        if trouble == "stop":
            self.stop_now()
        reference = super().send(message)
        if trouble == "dies_after":
            self.die()
        if trouble == "sent":
            raise TimeoutError
        return reference


class FactorySimulator(SandboxFactory):
    """`plan`: fails {client: state}, answer_lost and dies_after [client], down_until (a date)."""

    def __init__(self, path: Path, clock: Clock, plan: Json, counts: Counts) -> None:
        super().__init__(path, clock, plan.get("fails"))
        self._plan = plan
        self._now = clock.now
        self._counts = counts
        self.die: Callable[[], None] = die

    def _reachable(self) -> None:
        until = self._plan.get("down_until")
        if until and self._now() < datetime.fromisoformat(until):
            raise ConnectionError("the simulated factory is down")

    def submit_order(self, arguments: Json) -> Json:
        self._reachable()
        answer = super().submit_order(arguments)
        client = arguments["client_name"]
        first = self._counts.next(f"order for {client}") == 1
        if first and client in self._plan.get("dies_after", []):
            self.die()
        if first and client in self._plan.get("answer_lost", []):
            raise TimeoutError("the order is stored, but the answer was lost")
        return answer

    def order_status(self, order_id: str) -> Json:
        self._reachable()
        return super().order_status(order_id)

    def really(self, order_id: str) -> str:
        """The state inside the factory, also while nobody can reach it. For the world only."""
        return str(super().order_status(order_id)["state"])


class ModelSimulator(MockedModel):
    """Local rules in the place of a model: no provider, no cost. `plan`: malformed_calls, or
    `outdated`, a model that overlooks the newest message when it qualifies somebody."""

    def __init__(self, plan: Json, counts: Counts) -> None:
        super().__init__(RuleBrain())
        self._plan = plan
        self._counts = counts

    def complete(self, request: ModelRequest, timeout_s: float) -> ModelResponse:
        if self._counts.next("model") in self._plan.get("malformed_calls", []):
            return ModelResponse("Sure! They look like a great customer.", 100, 12)
        if self._plan.get("outdated"):
            request = ModelRequest(**{**vars(request), "prompt": _without_newest(request.prompt)})
        return super().complete(request, timeout_s)


def _without_newest(prompt: str) -> str:
    data = json.loads(prompt)
    said = [i for i in data["context"] if i["recipe"] == "conversation"]
    if data["task"] == "qualify" and len(said) > 1:
        data["context"].remove(max(said, key=lambda i: i["at"]))
    return json.dumps(data)
