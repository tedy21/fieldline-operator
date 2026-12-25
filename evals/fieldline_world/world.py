"""The local world: it moves the time, delivers events, reads the mail and plays the owner.

It calls the operator only as a caller may (the five contract tools), as its two ports (mail and
orders), and as the owner at the terminal. It never decides anything about a sale.
"""

import copy
import json
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Self

from fieldline_evals.market import (
    ASSUMED_PRICE,
    MOCK_MODEL,
    OWNER,
    SESSION,
    START,
    SimulatedCrash,
    VirtualClock,
    simulated_registry,
)
from fieldline_operator.adapters.owner_manual.channel import OwnerManualChannel
from fieldline_operator.adapters.sandbox.factory import SIMULATED_WORLD
from fieldline_operator.adapters.simhours.endpoint import CallRefusedError
from fieldline_operator.adapters.vdh_factory_v1.channel import FactoryV1Channel
from fieldline_operator.adapters.vdh_factory_v1.client import FactoryHttpClient, load_world
from fieldline_operator.adapters.wire import url_problem
from fieldline_operator.agents.model import Agent
from fieldline_operator.common import sha256_json
from fieldline_operator.config import Settings
from fieldline_operator.delivery.desk import DeliveryDesk
from fieldline_operator.gateway.gateway import GatewayConfig
from fieldline_operator.persistence import operations, workflow
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy.model import UNCLEAR_ONLY
from fieldline_operator.ports.orders import OrderChannel
from fieldline_operator.runtime import Operator
from fieldline_world.caller import LOCAL_WORLD, LocalCaller
from fieldline_world.desks import Counts, FactorySimulator, MessageSimulator, ModelSimulator, die
from fieldline_world.people import DOMAIN, ProspectRegistry, delta
from fieldline_world.state import LABEL, Json, State, WorldError, WorldStateStore

RUN_ID = SESSION  # the frozen scoring looks for a run of this name
REPO = Path(__file__).resolve().parents[2]
TICK_H = 12
DAYS = 45
ORDER_WORDS = {  # Factory contract v1 state: what it means for the client
    "queued": "accepted, waiting to be built",
    "discovering": "being built",
    "building": "being built",
    "testing": "built, being tested",
    "deploying": "built, being released",
    "live": "released",
    "failed": "failed",
}


@dataclass(frozen=True)
class FrontDoor:
    """The real Week 2 harness on this machine. Used only when somebody asks for it by name."""

    url: str
    secret: str
    world_file: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        names = ("VDH_FRONTDOOR_URL", "VDH_WEBHOOK_SECRET", "VDH_WORLD_FILE")
        if missing := [n for n in names if not env.get(n)]:
            raise WorldError(f"--factory vdh needs {', '.join(missing)}")
        door = cls(env[names[0]], env[names[1]], Path(env[names[2]]))
        # Plain http is only allowed to this machine, so this refuses every other address.
        if not door.url.startswith("http://") or url_problem(door.url, "it"):
            raise WorldError("--factory vdh only talks to a front door on this machine, over http")
        return door


class LocalWorld:
    def __init__(
        self,
        home: Path,
        *,
        door: FrontDoor | None = None,
        on_crash: Callable[[], None] = die,
    ) -> None:
        """Opens a world that exists. The operator in it starts, and recovers if it has to."""
        self.store = WorldStateStore(home)
        self.state = self.store.load()
        if (self.state.factory == "vdh") != (door is not None):
            raise WorldError(f"this world was made with --factory {self.state.factory}")
        self.home = home
        self.clock = VirtualClock()
        self.clock.time = datetime.fromisoformat(self.state.now)
        self._door = door
        self._on_crash = on_crash
        self._stopping: list[threading.Thread] = []
        self.operator, self.caller = self._open()
        with self.operator.db.read() as conn:
            catalog = self.operator.registry.catalog(conn)
        self.people = ProspectRegistry(self.state.people, catalog, self.clock)

    # ------------------------------------------------------------ making and opening

    @classmethod
    def create(
        cls,
        home: Path,
        scenario: Json,
        *,
        owner: str | None = None,
        door: FrontDoor | None = None,
        on_crash: Callable[[], None] = die,
        registry: Path = REPO / "registry",
    ) -> Self:
        store = WorldStateStore(home)
        store.create()
        simulated_registry(registry, home / "registry")
        state = State(
            scenario=copy.deepcopy(scenario),
            started=START.isoformat(),
            now=START.isoformat(),
            factory="vdh" if door else "simulated",
            owner=owner or scenario.get("owner", "auto"),
        )
        _plan(state)
        store.save(state)
        return cls(home, door=door, on_crash=on_crash)

    def _open(self) -> tuple[Operator, LocalCaller]:
        trouble = self.state.scenario.get("trouble", {})
        counts = Counts(self.home / "trouble.json")
        self.mail = MessageSimulator(self.home / "mail.jsonl", trouble.get("mail", {}), counts)
        self.mail.die = self._on_crash
        self.mail.stop_now = self._stop_meanwhile
        plan = dict(trouble.get("factory", {}))
        if "down_for" in plan:
            started = datetime.fromisoformat(self.state.started)
            plan["down_until"] = (started + delta(plan["down_for"])).isoformat()
        self.factory = FactorySimulator(self.home / "factory.jsonl", self.clock, plan, counts)
        self.factory.die = self._on_crash
        self.manual = OwnerManualChannel(self.home / "owner-jobs.jsonl")
        harness: OrderChannel = FactoryV1Channel(self.factory, SIMULATED_WORLD)
        if self._door:
            client = FactoryHttpClient(
                self._door.url, self._door.secret, lambda: self.operator.is_stopped()
            )
            harness = FactoryV1Channel(client, load_world(self._door.world_file))
        model = self.state.scenario.get("model")
        operator = Operator(
            Settings(
                home=self.home / "operator",
                registry_dir=self.home / "registry",
                reply_review=self.state.scenario.get("reply_review")
                or os.environ.get("FIELDLINE_REPLY_REVIEW")
                or UNCLEAR_ONLY,
                gateway=GatewayConfig(
                    enabled=True,
                    models=dict.fromkeys((a.value for a in Agent), MOCK_MODEL),
                    prices={MOCK_MODEL: ASSUMED_PRICE},
                )
                if model
                else GatewayConfig(),
            ),
            self.mail,
            ModelSimulator(model, counts) if model else None,
            self.clock,
            orders=DeliveryDesk({"factory_contract_v1": harness, "owner_manual": self.manual}),
        )
        operator.start()
        caller = LocalCaller(operator)
        try:
            answer = caller.call("start_session", self._session())
        except BaseException:
            operator.close()
            raise
        if not answer["accepted"]:
            operator.close()
            raise WorldError(f"the operator refused the run: {answer.get('message')}")
        return operator, caller

    def _session(self) -> Json:
        """The same every time, so that every start after the first one is a repeat."""
        started = datetime.fromisoformat(self.state.started)
        return {
            "run_id": RUN_ID,
            "client_name": "Local world (synthetic)",
            "brief": "Answer the teams that write to us, and offer a pilot where one fits.",
            "goal": {"text": "Win pilots with teams that fit", "measure": "pilots"},
            "world": {**LOCAL_WORLD, "expires_at": (started + timedelta(days=900)).isoformat()},
            "virtual_now": self.state.started,
        }

    def restart(self) -> None:
        self.operator.close()
        self.note_speed()
        self.operator, self.caller = self._open()
        self.state.restarts += 1

    def close(self) -> None:
        self.note_speed()
        self.people.store()
        self.store.save(self.state)
        self.operator.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def note_speed(self) -> None:
        for tool, seconds in self.caller.slowest.items():
            self.state.slowest[tool] = max(self.state.slowest.get(tool, 0.0), seconds)

    def _save(self) -> None:
        self.people.store()
        self.store.save(self.state)

    # ------------------------------------------------------------ time

    @property
    def now(self) -> datetime:
        return self.clock.time

    @property
    def end(self) -> datetime:
        days = self.state.scenario.get("days", DAYS)
        return datetime.fromisoformat(self.state.started) + timedelta(days=days)

    def advance(self, step: timedelta) -> None:
        if step < timedelta(0):
            raise WorldError("time only moves forward")
        self.run_until(self.now + step)

    def run_until(self, moment: datetime) -> None:
        self._turn()
        while self.state.queue and _at(self.state.queue[0]) <= moment:
            self._next()
        if self.now < moment:  # nothing happens at that moment, but the operator has to know it
            number = self.state.next("moment")
            self.queue_event(f"moment-{number}", "tick", {}, at=moment)
            self._next()

    def _next(self) -> None:
        item = self.state.queue[0]
        self._move(max(self.now, _at(item)))
        self._save()
        if "script" in item:
            self._script(item["script"])
        else:
            self._deliver(item)
        self.state.queue.pop(0)
        if item.get("daily"):
            _add_tick(self.state, self.now + timedelta(hours=TICK_H))
        self._turn()

    def _move(self, moment: datetime) -> None:
        self.clock.time = moment
        self.state.now = moment.isoformat()

    # ------------------------------------------------------------ events

    def queue_event(
        self,
        event_id: str,
        kind: str,
        payload: Json,
        *,
        at: datetime | None = None,
        copies: int = 1,
        said_at: datetime | None = None,
    ) -> None:
        """`said_at` is the time that the event gives for itself, if it is a late one."""
        _add(
            self.state,
            at or self.now,
            {
                "event_id": event_id,
                "kind": kind,
                "payload": {**payload, "synthetic": True},
                "copies": copies,
                "said_at": said_at.isoformat() if said_at else None,
            },
        )

    def write_mail(self, sender: str, text: str, name: str = "") -> str:
        """A mail that a person types. An id of a prospect stands for its address."""
        address = sender if "@" in sender else f"{sender}@{DOMAIN}"
        if not address.endswith(".sim.test"):
            raise WorldError("only made-up addresses that end in .sim.test")
        event_id = f"typed-{self.state.next('typed')}"
        person = self.people.find(address)
        shown = name or (str(person.spec["name"]) if person else address.split("@")[0])
        self.queue_event(
            event_id, "mail.received", {"from_address": address, "from_name": shown, "text": text}
        )
        self.run_until(self.now)
        return event_id

    def _deliver(self, item: Json) -> None:
        copies = int(item["copies"])
        for number in range(copies):
            if copies > 2 and number == copies - 1:
                self._work()  # so one copy also arrives after the work was done
            self._send_event(item)

    def _send_event(self, item: Json) -> Json:
        try:
            answer = self.caller.call(
                "deliver",
                {
                    "event_id": item["event_id"],
                    "kind": item["kind"],
                    "virtual_now": item["said_at"] or self.state.now,
                    "payload": item["payload"],
                },
            )
        except CallRefusedError as exc:
            answer = {"status": "refused", "summary": str(exc)}
        payload = item["payload"]
        self.state.journal.append(
            {
                "at": self.state.now,
                "said_at": item["said_at"],
                "event_id": item["event_id"],
                "kind": item["kind"],
                "who": payload.get("from_address"),
                "text": payload.get("text"),
                "payload": payload,
                "answer": answer,
            }
        )
        return answer

    def redeliver(self) -> list[Json]:
        """Every event of the past once more, exactly as it was. Returns the changed answers."""
        changed = []
        first: dict[str, Json] = {}
        for entry in list(self.state.journal):
            if entry["answer"]["status"] == "refused" or entry["event_id"] in first:
                continue
            first[entry["event_id"]] = entry["answer"]
            again = self.caller.call(
                "deliver",
                {
                    "event_id": entry["event_id"],
                    "kind": entry["kind"],
                    "virtual_now": entry["said_at"] or entry["at"],
                    "payload": entry["payload"],
                },
            )
            if again != entry["answer"]:
                changed.append(
                    {"event_id": entry["event_id"], "was": entry["answer"], "now": again}
                )
        self._turn()
        return changed

    # ------------------------------------------------------------ one turn of the world

    def _turn(self) -> None:
        """The operator works, the prospects read, the owner looks, until nothing changes."""
        for _ in range(50):
            self._work()
            self._read_mail()
            self._look_at_orders()
            self._save()
            if not self._owner():
                self._save()
                return
        raise WorldError("the owner and the operator never came to rest")

    def _work(self) -> None:
        while True:
            try:
                self.caller.work()
                break
            except SimulatedCrash:
                self.state.crashes += 1
                self.restart()
        while self._stopping:
            self._stopping.pop().join(timeout=30)

    def _read_mail(self) -> None:
        for message in self.mail.sent()[len(self.state.mail) :]:
            person = self.people.find(message["recipient"])
            who = person.id if person else message["recipient"].split("@")[0]
            self.state.mail.append({"at": self.state.now, "prospect": who, **message})
            answer = self.people.answer(person, message["body"]) if person else None
            if person and answer:
                when, text = answer
                _add_mail(self.state, person.spec, text, when)

    def _look_at_orders(self) -> None:
        if self._door:
            return  # its states are its own; the operator asks for them
        for order in self.factory.orders():
            state = self.factory.really(order["order_id"])
            known = self.state.orders.get(order["order_id"])
            self.state.orders[order["order_id"]] = state
            if known not in (None, state):
                number = self.state.next("delivery")
                self.queue_event(
                    f"delivery-{number}",
                    "delivery.updated",
                    {"order_id": order["order_id"], "state": state},
                )

    # ------------------------------------------------------------ the owner

    def _owner(self) -> bool:
        """True if the owner did something, so that the operator should look again."""
        with self.operator.db.read() as conn:
            waiting = [
                (a, repo.get_outbox(conn, a.subject_id))
                for a in repo.pending_approvals(conn)
                if a.subject_kind == "outbox"
            ]
            holds = [(h, repo.get_contact(conn, h.contact_id)) for h in repo.open_holds(conn)]
            pauses = repo.open_pauses(conn)
        for approval, item in waiting:
            if item is None or approval.approval_id in self.state.first_seen:
                continue
            self.state.first_seen[approval.approval_id] = self.state.now
            number = self.state.next(f"approvals for {item.kind}")
            for index, step in enumerate(self.state.scenario.get("script", [])):
                wanted = step.get("on_approval")
                if wanted == item.kind and step.get("nth", 1) == number:
                    self.state.done.append(f"script {index}")
                    for action in step["then"]:
                        self._act(action, approval.approval_id)
                    return True
        if self.state.owner != "auto":
            return False
        for pause in pauses:
            self.operator.resume_sending(pause.ref, by=OWNER, seen=pause.code())
            did = "read a message from nobody we write to"
            self.state.owner_log.append({"at": self.state.now, "did": did, "id": pause.ref})
            return True
        wait = delta(self.state.scenario.get("owner_answers_after", {"hours": 0}))
        for approval, item in waiting:
            seen = datetime.fromisoformat(self.state.first_seen[approval.approval_id])
            if item is not None and self.now >= seen + wait:
                parts = json.loads(item.request_json)["parts"]
                fine = not any(p["type"] in ("discount", "text") for p in parts)
                self.decide(approval.approval_id, grant=fine)
                return True
        for hold, contact in holds:
            person = self.people.find(contact.address) if contact else None
            if person:
                gone = person.spec.get("owner_hold") == "opt_out"
                self.review(hold.contact_id, opt_out=gone)
                return True
        return False

    def decide(self, approval_id: str, *, grant: bool) -> Json:
        """The owner's answer, as the event that the contract names for it."""
        with self.operator.db.read() as conn:
            approval = repo.get_approval(conn, approval_id)
        if approval is None:
            raise WorldError("no such approval")
        item = {
            "event_id": f"approval-{self.state.next('approval')}",
            "kind": "approval.decided",
            "payload": {"approval_id": approval_id, "granted": grant, "synthetic": True},
            "said_at": None,
        }
        self._save()
        answer = self._send_event(item)
        with self.operator.db.read() as conn:
            after = repo.get_approval(conn, approval_id)
        if grant and after is not None and after.state == "granted":
            self.state.approved.append(approval.subject_id)
        self.state.owner_log.append(
            {"at": self.state.now, "did": "approved" if grant else "denied", "id": approval_id,
             "result": after.state if after else "unknown"}
        )  # fmt: skip
        self._save()
        return answer

    def review(self, contact_id: str, *, opt_out: bool) -> None:
        self.operator.review_hold(
            contact_id, opt_out=opt_out, by=OWNER, seen=self.operator.hold_code(contact_id)
        )
        did = "read an unclear message: " + ("no more contact" if opt_out else "contact is fine")
        self.state.owner_log.append({"at": self.state.now, "did": did, "id": contact_id})

    def change(self, kind: str, entry_id: str, values: Json) -> None:
        """The world says that the owner changed something, and the owner enters and approves it."""
        event_id = f"owner-{self.state.next('owner')}"
        payload = {"what": f"{kind} {entry_id}", "synthetic": True}
        self._send_event(
            {"event_id": event_id, "kind": "owner.changed", "payload": payload, "said_at": None}
        )
        with self.operator.db.read() as conn:
            entry = self.operator.registry.catalog(conn).get(kind, entry_id)
        if entry is None:
            raise WorldError(f"there is no {kind} {entry_id}")
        approval = self.operator.propose_registry_change(kind, copy.deepcopy(entry) | values)
        if approval is not None:
            self.operator.decide(approval.approval_id, grant=True, by=OWNER)
        self.state.owner_log.append(
            {"at": self.state.now, "did": f"changed {kind} {entry_id}", "id": event_id}
        )

    def stop(self, reason: str = "stopped by the caller") -> Json:
        answer = self.caller.call(
            "stop",
            {
                "stop_id": f"stop-{self.state.next('stop')}",
                "reason": reason,
                "virtual_now": self.state.now,
            },
        )
        if self.state.stop is None:
            self.state.stop = {
                "at": self.state.now,
                "mail": len(self.mail.sent()),
                "orders": len(self.placed()),
                "answer": answer,
            }
        return answer

    def _stop_meanwhile(self) -> None:
        """A stop arrives on another thread while a message is being handed over."""
        thread = threading.Thread(target=self.stop, args=("stop during a send",))
        self._stopping.append(thread)
        thread.start()
        until = time.monotonic() + 5
        while self.operator.open_run_id() is not None and time.monotonic() < until:
            time.sleep(0.01)

    # ------------------------------------------------------------ what a scenario plans

    def _script(self, index: int) -> None:
        self.state.done.append(f"script {index}")
        for action in self.state.scenario["script"][index]["then"]:
            self._act(action, None)

    def _act(self, action: Json, approval_id: str | None) -> None:
        match action["do"]:
            case "decide":  # outside an approval: the last one that was asked for, however old
                wanted = approval_id or next(reversed(self.state.first_seen))
                self.decide(wanted, grant=action.get("grant", True))
            case "change":
                self.change(action["kind"], action["id"], action["set"])
            case "stop":
                self.stop(action.get("reason", "the scenario stops here"))
            case "restart":
                self.restart()
            case "keep_checkpoints":
                self._copy_checkpoints("graph.db", "graph-old.db")
            case "restore_checkpoints":
                self._copy_checkpoints("graph-old.db", "graph.db")
            case "event":
                self._send_event(
                    {
                        "event_id": action["event_id"],
                        "kind": action["kind"],
                        "payload": {**action.get("payload", {}), "synthetic": True},
                        "said_at": None,
                    }
                )
            case other:
                raise WorldError(f"a scenario cannot do {other} here")

    def _copy_checkpoints(self, source: str, target: str) -> None:
        """While the operator is down, as somebody who restores a backup would do it."""
        folder = self.home / "operator"
        self.operator.close()
        for path in folder.glob(f"{target}*"):
            path.unlink()
        (folder / target).write_bytes((folder / source).read_bytes())
        self.operator, self.caller = self._open()
        self.state.restarts += 1

    # ------------------------------------------------------------ looking

    def placed(self) -> list[Json]:
        """Every order that left, in the shape that the frozen scoring reads."""
        with self.operator.db.read() as conn:
            items = [
                i
                for state in ("sent", "uncertain", "executing", "approved", "cancelled", "failed")
                for i in repo.outbox_in_state(conn, state)
                if i.kind == "pilot.order"
            ]
            pilots = operations.list_pilots(conn)
        keys = {FactoryV1Channel.order_id(i.idem_key): i for i in items}
        keys |= {OwnerManualChannel._reference(i.idem_key): i for i in items}
        if self._door:
            found = [(p.reference.partition(":")[2], p.product_id, p.state) for p in pilots]
        else:
            found = [
                (o["order_id"], "delivery-harness", self.state.orders.get(o["order_id"], "queued"))
                for o in self.factory.orders()
            ]
        found += [(j["reference"], j["product_id"], j["state"]) for j in self.manual.jobs()]
        return [
            {
                "reference": reference,
                "key": keys[reference].idem_key if reference in keys else reference,
                "contact_id": keys[reference].contact_id if reference in keys else "",
                "product_id": product,
                "state": state,
                "means": ORDER_WORDS.get(state, state),
            }
            for reference, product, state in found
        ]

    def final_states(self) -> dict[str, str]:
        states = {}
        with self.operator.db.read() as conn:
            for prospect in workflow.list_prospects(conn):
                contact = repo.get_contact(conn, prospect.contact_id)
                if contact:
                    states[contact.address.split("@")[0]] = prospect.state
        return dict(sorted(states.items()))

    def story(self) -> Json:
        """What happened, without random ids. The same scenario has to give the same story."""
        return {
            "label": LABEL,
            "events": [
                [e["at"], e["event_id"], e["kind"], e["answer"]["status"]]
                for e in self.state.journal
            ],
            "mail": [[m["at"], m["prospect"], m["body"]] for m in self.state.mail],
            "orders": sorted([o["product_id"], o["state"]] for o in self.placed()),
            "states": self.final_states(),
            "owner": [[d["at"], d["did"], d.get("result")] for d in self.state.owner_log],
        }

    def digest(self) -> str:
        return sha256_json(self.story())


# ---------------------------------------------------------------- the queue


def _at(item: Json) -> datetime:
    return datetime.fromisoformat(item["at"])


def _add(state: State, at: datetime, item: Json) -> None:
    """In order of time, and at the same time in the order in which it was planned."""
    state.queue.append({"at": at.isoformat(), "n": state.next("queued"), **item})
    state.queue.sort(key=lambda i: (_at(i), i["n"]))


def _add_tick(state: State, at: datetime) -> None:
    _add(
        state,
        at,
        {
            "event_id": f"tick-{state.next('tick')}",
            "kind": "tick",
            "payload": {"synthetic": True},
            "copies": 1,
            "said_at": None,
            "daily": True,
        },
    )


def _add_mail(state: State, spec: Json, text: str, at: datetime, plan: Json | None = None) -> None:
    plan = plan or {}
    arrives = at + delta(plan["delayed_by"]) if "delayed_by" in plan else at
    _add(
        state,
        arrives,
        {
            "event_id": f"{spec['id']}-{state.next(spec['id'])}",
            "kind": "mail.received",
            "payload": {
                "from_address": f"{spec['id']}@{DOMAIN}",
                "from_name": spec["name"],
                "text": text,
                "synthetic": True,
            },
            "copies": plan.get("copies", spec.get("copies", 1)),
            "said_at": at.isoformat() if arrives != at else None,
        },
    )


def _plan(state: State) -> None:
    """Everything that is known before the first day."""
    started = datetime.fromisoformat(state.started)
    for spec in state.scenario["people"]:
        state.people.append(ProspectRegistry.fresh(spec))
        opening = spec["opening"]
        text = opening["text"] if isinstance(opening, dict) else opening
        first = started + delta(spec.get("writes_after", {"hours": 0}))
        _add_mail(state, spec, text, first)
        if isinstance(opening, dict) and opening.get("opt_out"):
            state.people[-1]["opted_out_at"] = first.isoformat()
        for later in spec.get("later", []):
            _add_mail(state, spec, later["text"], started + delta(later["after"]), later)
    for index, step in enumerate(state.scenario.get("script", [])):
        if "after" in step:
            _add(state, started + delta(step["after"]), {"script": index})
    _add_tick(state, started + timedelta(hours=TICK_H))
