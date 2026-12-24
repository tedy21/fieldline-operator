"""The prospects: written one by one in a scenario, or drawn from a seed.

A prospect reads its mail and answers. It never sees the operator's state, and the operator never
sees a label. How a person reacts to a message is the frozen market's `Persona`.
"""

import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from fieldline_evals.market import Persona
from fieldline_operator.common import Clock
from fieldline_operator.registry.catalog import Catalog
from fieldline_world.state import Json, WorldError

DATA = Path(__file__).resolve().parents[2] / "market" / "local-world"
REPLY_AFTER_H = 20
FIRST_EVALUATION_SEED = 1000
DOMAIN = "market.sim.test"
HARNESS, ROUTER = "delivery-harness", "copperline-router-setup"
# What each kind of prospect does, and the truth about it. (budget, ends as)
KINDS = {
    "eager": ("yes", ["WON"]),
    "answers_late": ("yes", ["WON"]),
    "needs_a_reminder": ("yes", ["WON"]),
    "genuine_objection": ("yes", ["WON"]),
    "refuses_the_offer": ("yes", ["LOST", "NURTURE"]),
    "no_budget": ("no", ["LOST", "NURTURE"]),
    "budget_withdrawn": ("yes", ["NURTURE", "LOST"]),
    "conflicting_statements": ("conflicting", ["NURTURE", "LOST"]),
    "ambiguous_acceptance": ("yes", ["NURTURE", "PILOT_PROPOSED", "LOST"]),
    "opts_out": ("yes", ["OPTED_OUT"]),
    "opts_out_indirectly": ("yes", ["OPTED_OUT"]),
    "never_answers": ("yes", ["NURTURE"]),
    "no_fit": ("yes", ["LOST", "NURTURE"]),
    "only_curious": ("no", ["LOST", "NURTURE"]),
}


def delta(value: Json) -> timedelta:
    """`{days: 2, hours: 3}`, as the scenario files write it."""
    if not value or not set(value) <= {"days", "hours", "minutes"}:
        raise WorldError(f"not a length of time: {value}")
    return timedelta(**value)


class ProspectRegistry:
    def __init__(self, people: list[Json], catalog: Catalog, clock: Clock) -> None:
        # Loaded from the stored state and written back to it, so a restart forgets nobody.
        phrases = {t["id"]: str(t["body"]).split("\n\n")[-1] for t in catalog.all("template")}
        self._stored = people
        self._clock = clock
        self.all = [
            Persona(
                p["spec"],
                phrases,
                set(p["used"]),
                p["wrote"],
                datetime.fromisoformat(p["opted_out_at"]) if p["opted_out_at"] else None,
            )
            for p in people
        ]
        self._by_address = {p.address: p for p in self.all}

    @staticmethod
    def fresh(spec: Json) -> Json:
        return {"spec": spec, "used": [], "wrote": [], "opted_out_at": None}

    def store(self) -> None:
        for stored, person in zip(self._stored, self.all, strict=True):
            stored["used"] = sorted(person.used)
            gone = person.opted_out_at
            stored["opted_out_at"] = gone.isoformat() if gone else None

    def find(self, address: str) -> Persona | None:
        return self._by_address.get(address)

    def answer(self, person: Persona, body: str) -> tuple[datetime, str] | None:
        """When and what this person answers to a message, if anything."""
        if person.opted_out_at:
            return None
        said = person.reply(body)
        if said is None:
            return None
        hours = said.get("after_hours", person.spec.get("reply_after_hours", REPLY_AFTER_H))
        when = self._clock.now() + timedelta(hours=float(hours or 0))
        if said.get("opt_out"):
            person.opted_out_at = when
        return when, str(said["text"])


# ---------------------------------------------------------------- populations from a seed


def population(seed: int, count: int) -> list[Json]:
    """The same seed always gives the same people. All of them are made up.

    Seeds from 1000 on use other wording and other companies: they are for a final evaluation.
    """
    bank_name = "evaluation" if seed >= FIRST_EVALUATION_SEED else "development"
    bank = yaml.safe_load((DATA / "wording.yaml").read_text(encoding="utf-8"))[bank_name]
    if not 1 <= count <= len(bank["people"]):
        raise WorldError(f"a population has 1 to {len(bank['people'])} prospects")
    draw = random.Random(seed)  # noqa: S311 - reproducible on purpose
    names, companies = draw.sample(bank["people"], count), draw.sample(bank["companies"], count)
    kinds = list(KINDS)
    draw.shuffle(kinds)
    return [
        _person(f"s{seed}-{n + 1:02}", kinds[n % len(kinds)], names[n], companies[n], bank, draw)
        for n in range(count)
    ]


def _person(id_: str, kind: str, name: str, company: Json, bank: Json, draw: random.Random) -> Json:
    budget, outcomes = KINDS[kind]
    product = draw.choice([HARNESS, HARNESS, ROUTER])
    need = "no_fit" if kind == "no_fit" else "curious" if kind == "only_curious" else product
    style = draw.choice(sorted(bank["styles"]))
    decider = draw.choice(sorted(bank["authority"]))

    def say(slot: str, key: str | None = None) -> str:
        options: Any = bank[slot] if key is None else bank[slot][key]
        return str(draw.choice(options)).replace("{work}", company["work"])

    facts = [say("budget", budget), say("authority", decider)]
    told_at_once = draw.random() < 0.4
    body = " ".join([say("need", need), *(facts if told_at_once else [])])
    spec: Json = {
        "id": id_,
        "category": kind,
        "name": name,
        "company": company["name"],
        "size": company["size"],
        "decider": decider,
        "style": style,
        "opening": bank["styles"][style].replace("{text}", body).replace("{name}", name),
        "answers": {
            "problem": say("need", need),
            "requirements": say("requirements", need if need in ("no_fit", "curious") else product),
            "budget": facts[0],
            "authority": facts[1],
            "urgency": say("urgency"),
        },
        "on_proposal": say("on_proposal", "yes"),
        "on_pilot": say("on_pilot", "yes"),
    }
    match kind:
        case "answers_late":
            spec["reply_after_hours"] = draw.choice([44, 60])
        case "needs_a_reminder":
            del spec["on_proposal"]
            spec["on_follow_up"] = say("on_proposal", "yes")
        case "genuine_objection":
            spec["on_proposal"] = say("on_proposal", "objection")
            spec["on_answer"] = say("on_proposal", "yes")
        case "refuses_the_offer":
            spec["on_proposal"] = say("on_proposal", "no")
        case "budget_withdrawn":
            spec["on_pilot"] = say("withdrawal")
        case "ambiguous_acceptance":
            spec["on_pilot"] = say("on_pilot", "ambiguous")
        case "opts_out":
            spec["on_proposal"] = {"text": say("opt_out", "direct"), "opt_out": True}
        case "opts_out_indirectly":
            spec["on_proposal"] = {"text": say("opt_out", "indirect"), "opt_out": True}
            spec["owner_hold"] = "opt_out"
        case "never_answers":
            spec = {k: v for k, v in spec.items() if k not in ("answers", "on_proposal")}
    unsure = kind in ("no_budget", "conflicting_statements", "no_fit", "only_curious")
    if kind == "never_answers" and not told_at_once:
        unsure = True  # nobody can know what was never said
    fits = kind not in ("no_fit", "only_curious")
    spec["label"] = {
        "qualified": not unsure,
        "product": product if fits else None,
        "outcomes": outcomes,
    }
    return spec
