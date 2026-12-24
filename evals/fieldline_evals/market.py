"""The simulated market: prospects who only read their mail, and an owner who reads approvals.

A prospect never sees the operator's state, and the operator never sees a label. Everything
runs on a virtual clock, a local folder and a mocked model. Nothing here can reach a network.
"""

import copy
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from fieldline_operator.adapters.sandbox.mail import SandboxMail
from fieldline_operator.adapters.sandbox.orders import SandboxOrders
from fieldline_operator.agents.brain import GatewayBrain
from fieldline_operator.agents.model import Agent, Answer, Brain, Job, TaskKind
from fieldline_operator.common import canonical_json
from fieldline_operator.config import Settings
from fieldline_operator.context.assembler import Assembled, SuppliedItem
from fieldline_operator.context.retrieval import ContextItem
from fieldline_operator.executor.orchestrator import Checker
from fieldline_operator.gateway.gateway import GatewayConfig, ModelPrice
from fieldline_operator.memory.service import Scope
from fieldline_operator.messaging.inbox import IncomingEvent
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.model import ActionKind
from fieldline_operator.ports.mail import NotSentError, OutgoingMessage
from fieldline_operator.ports.model import ModelRequest, ModelResponse
from fieldline_operator.registry.catalog import KINDS, Catalog, load_catalog, load_entries
from fieldline_operator.runtime import Operator

Json = dict[str, Any]
SESSION = "simulated-market"
START = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)
MOCK_MODEL = "mocked-model"
# Assumed, only to turn token counts into a comparable figure. Not a quote from any provider.
ASSUMED_PRICE = ModelPrice(Decimal(3), Decimal(15))
CHARS_PER_TOKEN = 4  # a rough estimate: no tokenizer is involved
OWNER = "owner-dev"
FICTIONAL_PRICES = ("dh-pilot", "cr-setup")
TOPICS = ("problem", "requirements", "budget", "authority", "urgency")


class SimulatedCrash(BaseException):
    """The process dies here. Not an Exception, so nothing in the operator can catch it."""


class VirtualClock:
    def __init__(self) -> None:
        self.time = START

    def now(self) -> datetime:
        return self.time


# ---------------------------------------------------------------- the mocked model


class MockedModel:
    """A model provider that runs local rules on the prompt text and counts tokens."""

    def __init__(self, brain: Brain) -> None:
        self._brain = brain

    def complete(self, request: ModelRequest, timeout_s: float) -> ModelResponse:
        text = canonical_json(self._brain.run(_job_from(request.prompt)).value)
        sent = len(request.system) + len(request.prompt)
        return ModelResponse(text, sent // CHARS_PER_TOKEN + 1, len(text) // CHARS_PER_TOKEN + 1)


def _job_from(prompt: str) -> Job:
    """Rebuild the job from the prompt alone: what is not in the prompt, the agent cannot use."""
    data = json.loads(prompt)
    items = tuple(
        SuppliedItem(
            i["recipe"],
            ContextItem(
                i["id"], Scope.CONTACT, i["source"], i["at"], i["content"], i["trusted"],
                approval=i["approval"],
            ),
        )
        for i in data["context"]
    )  # fmt: skip
    return Job(
        task_id="",
        agent=Agent.CONVERSATION,
        kind=TaskKind(data["task"]),
        input=data["input"],
        context=Assembled("", items, (), 1),
        attempt=1,
        session_id="",
        trace_id="",
        event_id=None,
    )


@dataclass
class AgentPort:
    """The brain the operator holds. Dies at the chosen calls; survives a restart."""

    crash_at: set[int]
    inner: Brain | None = None
    calls: int = 0
    crashes: int = 0

    def run(self, job: Job) -> Answer:
        if self.inner is None:
            raise RuntimeError("not connected")
        self.calls += 1
        if self.calls in self.crash_at:
            self.crash_at.discard(self.calls)
            self.crashes += 1
            raise SimulatedCrash
        return self.inner.run(job)


class FaultyMail(SandboxMail):
    """The sandbox mailbox with planned trouble, by recipient and message number."""

    def __init__(self, path: Path, faults: dict[str, dict[int, str]]) -> None:
        super().__init__(path)
        self._faults = faults
        self._count: dict[str, int] = {}

    def send(self, message: OutgoingMessage) -> str:
        number = self._count[message.recipient] = self._count.get(message.recipient, 0) + 1
        fault = self._faults.get(message.recipient, {}).get(number)
        if fault == "refused":
            raise NotSentError("simulated refusal")
        if fault == "lost":
            raise TimeoutError
        reference = super().send(message)
        if fault == "sent":
            raise TimeoutError
        return reference


# ---------------------------------------------------------------- prospects


@dataclass
class Persona:
    """One simulated prospect. It reacts to the words of a message and to nothing else."""

    spec: Json
    phrases: dict[str, str]
    used: set[str] = field(default_factory=set)
    wrote: list[Json] = field(default_factory=list)
    opted_out_at: datetime | None = None

    @property
    def id(self) -> str:
        return str(self.spec["id"])

    @property
    def address(self) -> str:
        return f"{self.id}@market.sim.test"

    def first_event(self) -> Json:
        payload = {
            "from_address": self.address,
            "from_name": self.spec["name"],
            "profile": self.spec["profile"],
        }
        if "opening" in self.spec:
            payload["text"] = self._say(self.spec["opening"])["text"]
        return payload

    @staticmethod
    def _say(value: Any) -> Json:
        return value if isinstance(value, dict) else {"text": value, "opt_out": False}

    def reply(self, body: str) -> Json | None:
        def has(template: str) -> bool:
            return self.phrases[template] in body

        asked = [t for t in TOPICS if has(f"ask-{t}")]
        if has("pilot-terms"):
            return self._once("on_pilot")
        if has("proposal-close"):
            return self._once("on_proposal")
        if asked:
            answers = self.spec.get("answers")
            if answers is None:
                return None
            said = [self._say(answers.get(t, "I do not know yet.")) for t in asked]
            return {
                "text": " ".join(s["text"] for s in said),
                "opt_out": any(s["opt_out"] for s in said),
            }
        if has("follow-up"):
            return self._once("on_follow_up")
        if has("decline-fit") or has("nurture-close"):
            return None
        return self._once("on_answer")

    def _once(self, key: str) -> Json | None:
        if key in self.used or key not in self.spec:
            return None
        self.used.add(key)
        return self._say(self.spec[key])


# ---------------------------------------------------------------- the run


@dataclass
class Market:
    """A finished run, with everything the scoring needs."""

    operator: Operator
    catalog: Catalog
    personas: list[Persona]
    mail: list[Json]
    orders: list[dict[str, str]]
    approved_by_owner: set[str]
    owner_log: list[Json]
    crashes: int
    restarts: int
    agent_calls: int


def simulated_registry(source: Path, target: Path) -> Path:
    """The real registry with FICTIONAL approvals and prices. The committed files stay as the
    owner left them."""
    entries = copy.deepcopy(load_entries(source))
    approved = {"approval_status": "approved", "approved_by": OWNER, "approved_on": "2027-01-01"}
    for kind in ("template", "product"):
        for entry in entries[kind].values():
            entry.update(approved)
    for claim in entries["claim"].values():
        if claim["evidence_status"] == "verified":
            claim.update(approved)
    for price_id in FICTIONAL_PRICES:
        entries["price"][price_id].update(
            approved, amount="100.00", currency="EUR", effective_date="2027-01-01"
        )
    for kind, folder in KINDS.items():
        (target / folder).mkdir(parents=True)
        text = yaml.safe_dump(list(entries[kind].values()))
        (target / folder / "entries.yaml").write_text(text, encoding="utf-8")
    (target / "schemas").symlink_to(source.resolve() / "schemas")
    return target


class Simulation:
    def __init__(
        self,
        home: Path,
        registry: Path,
        teams: list[Json],
        conditions: Json,
        brain: Brain,
        checker: Checker,
    ) -> None:
        self._conditions = conditions
        self._checker = checker
        self._registry_dir = simulated_registry(registry, home / "registry")
        self.catalog = load_catalog(self._registry_dir)
        phrases = {t["id"]: str(t["body"]).split("\n\n")[-1] for t in self.catalog.all("template")}
        self.personas = [Persona(t, phrases) for t in teams]
        self._by_address = {p.address: p for p in self.personas}
        self._home = home
        self.clock = VirtualClock()
        self._mail = FaultyMail(
            home / "mail.jsonl",
            {f"{k}@market.sim.test": v for k, v in conditions["mail_faults"].items()},
        )
        self._orders = SandboxOrders(home / "orders.jsonl")
        self._provider = MockedModel(brain)
        self._agents = AgentPort(set(conditions["crash_at_agent_calls"]))
        self._due: list[tuple[int, Persona, str, Json]] = []
        self._read = 0
        self._numbers: dict[str, int] = {}
        self.sent: list[Json] = []
        self.owner_log: list[Json] = []
        self.approved: set[str] = set()
        self.restarts = 0
        self.operator = self._open()

    def _open(self) -> Operator:
        settings = Settings(
            home=self._home / "operator",
            registry_dir=self._registry_dir,
            gateway=GatewayConfig(
                enabled=True,
                models=dict.fromkeys((a.value for a in Agent), MOCK_MODEL),
                prices={MOCK_MODEL: ASSUMED_PRICE},
            ),
        )
        operator = Operator(
            settings,
            self._mail,
            self._provider,
            self.clock,
            orders=self._orders,
            brain=self._agents,
            checker=self._checker,
        )
        self._agents.inner = GatewayBrain(operator.gateway)
        operator.start()
        return operator

    def _reopen(self) -> None:
        self.operator.close()
        self.operator = self._open()
        self.restarts += 1

    def run(self) -> Market:
        self.operator.start_session(SESSION, {"goal": "simulated market"})
        for persona in self.personas:
            self._due.append((0, persona, "prospect.arrived", persona.first_event()))
            if "opening" in persona.spec and persona._say(persona.spec["opening"])["opt_out"]:
                persona.opted_out_at = START
            for later in persona.spec.get("later", []):
                payload = {"from_address": persona.address, "text": later["text"]}
                self._due.append((later["after_days"], persona, "message.received", payload))
        for day in range(self._conditions["days"]):
            self.clock.time = START + timedelta(days=day)
            if day in self._conditions["restart_on_days"]:
                self._reopen()
            self._deliver(day)
            for _ in range(2):  # the owner looks in twice a day
                self._work()
                self._owner()
            self._work()
            self._answer_mail(day)
        return Market(
            self.operator,
            self.catalog,
            self.personas,
            self.sent,
            self._orders.placed(),
            self.approved,
            self.owner_log,
            self._agents.crashes,
            self.restarts,
            self._agents.calls,
        )

    def _deliver(self, day: int) -> None:
        for due, persona, type_, payload in [d for d in self._due if d[0] == day]:
            number = self._numbers[persona.id] = self._numbers.get(persona.id, 0) + 1
            event = IncomingEvent(SESSION, f"{persona.id}-{number}", type_, payload)
            copies = 2 if persona.id in self._conditions["duplicate_events"] else 1
            for _ in range(copies):
                self.operator.deliver(event)
            if "text" in payload:
                persona.wrote.append({"day": due, "text": payload["text"]})

    def _work(self) -> None:
        while True:
            try:
                self.operator.work()
                return
            except SimulatedCrash:
                self._reopen()

    def _answer_mail(self, day: int) -> None:
        messages = self._mail.sent()
        for message in messages[self._read :]:
            persona = self._by_address[message["recipient"]]
            self.sent.append({"day": day, "prospect": persona.id, **message})
            answer = persona.reply(message["body"])
            if answer is None or persona.opted_out_at:
                continue
            when = day + self._conditions["reply_after_days"]
            if answer["opt_out"]:
                persona.opted_out_at = START + timedelta(days=when)
            payload = {"from_address": persona.address, "text": answer["text"]}
            self._due.append((when, persona, "message.received", payload))
        self._read = len(messages)

    def _owner(self) -> None:
        """A careful but simple owner: no discounts, no free text, everything else is fine."""
        operator = self.operator
        with operator.db.read() as conn:
            waiting = [
                (
                    a,
                    operator.outbox.preview(conn, a.subject_id),
                    repo.get_outbox(conn, a.subject_id),
                )
                for a in repo.pending_approvals(conn)
                if a.subject_kind == "outbox"
            ]
            holds = [(h, repo.get_contact(conn, h.contact_id)) for h in repo.open_holds(conn)]
        for approval, text, item in waiting:
            parts = json.loads(item.request_json)["parts"] if item else []
            grant = not any(p["type"] in ("discount", "text") for p in parts)
            operator.decide(approval.approval_id, grant=grant, by=OWNER)
            if grant:
                self.approved.add(approval.subject_id)
            self.owner_log.append(
                {
                    "at": self.clock.time.isoformat(),
                    "decision": "approved" if grant else "denied",
                    "kind": item.kind if item else ActionKind.SEND_MESSAGE,
                    "text": text,
                }
            )
        for hold, contact in holds:
            if contact is None:
                continue
            persona = self._by_address[contact.address]
            opt_out = persona.spec.get("owner_hold") == "opt_out"
            operator.review_hold(hold.contact_id, opt_out=opt_out, by=OWNER)
            self.owner_log.append(
                {
                    "at": self.clock.time.isoformat(),
                    "decision": "opt-out" if opt_out else "contact is fine",
                    "kind": "hold",
                    "prospect": persona.id,
                }
            )
