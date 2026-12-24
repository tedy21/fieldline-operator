"""Does an answer hold up against its sources and the registry? A schema cannot tell.

Runs on every answer, whoever gave it. An answer with a problem is never applied.
"""

import json
import re
from collections.abc import Callable

from fieldline_operator.agents import evidence
from fieldline_operator.agents.model import (
    FACT_FIELDS,
    TOPICS,
    Job,
    Json,
    Purpose,
    Qualification,
    TaskKind,
)
from fieldline_operator.registry.catalog import Catalog

Check = Callable[[Job, Json, Catalog, str], list[str]]
TOPIC_FIELDS = {
    "problem": "main_problem",
    "budget": "budget",
    "authority": "authority",
    "urgency": "urgency",
}
_LISTS_FROM_REGISTRY = ("deliverables", "limitations")


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _quoted(quote: str | None, sources: list[str]) -> bool:
    wanted = _squash(quote or "")
    return bool(wanted) and any(wanted in _squash(s) for s in sources)


def usable_price(catalog: Catalog, product_id: str, today: str) -> str | None:
    """The price of a pilot (or a setup) of this product, if the owner approved one."""
    return next(
        (
            p["id"]
            for p in catalog.all("price")
            if p["product_id"] == product_id
            and p["unit"] in ("pilot", "setup")
            and catalog.approved_price(p["id"], today)
        ),
        None,
    )


def _read(job: Job, result: Json, catalog: Catalog, today: str) -> list[str]:
    sources = [i.content for i in job.texts("message")]
    problems = [
        "a question is not in the message"
        for q in result["questions"]
        if not _quoted(q["quote"], sources)
    ]
    if ("later" in result["intents"]) != (result["contact_after_days"] is not None):
        problems.append("a later contact needs a number of days, and only then")
    return problems


def _qualify(job: Job, result: Json, catalog: Catalog, today: str) -> list[str]:
    sources = {i.id: i.content for i in (*job.texts("profile"), *job.texts("conversation"))}
    problems = []
    facts = [(name, result[name]) for name in FACT_FIELDS]
    facts += [("technical_requirements", f) for f in result["technical_requirements"]]
    for name, fact in facts:
        if fact["status"] == "fact" and not (
            fact["source"] in sources and _quoted(fact["quote"], [sources[fact["source"]]])
        ):
            problems.append(f"{name} is called a fact but its quote is not in its source")
        if fact["status"] == "unknown" and fact["value"] is not None:
            problems.append(f"{name} is unknown but has a value")
    problems += _outdated(job, result)
    interest = result["product_interest"]["value"]
    if interest is not None and catalog.get("product", interest) is None:
        problems.append("product_interest names no registered product")
    if result["result"] == Qualification.QUALIFIED:
        needed = ("main_problem", "budget", "authority", "product_interest", "buying_intent")
        problems += [
            f"qualified, but {name} is not a fact"
            for name in needed
            if result[name]["status"] != "fact"
        ]
        if result["budget"]["value"] != "yes" or result["buying_intent"]["value"] != "buying":
            problems.append("qualified without a budget or a wish to buy")
    if result["result"] == Qualification.NEEDS_MORE_INFORMATION and not result["missing"]:
        problems.append("asks for more information but names none")
    for topic in result["missing"]:
        field = TOPIC_FIELDS.get(topic)
        if field and result[field]["status"] == "fact":
            problems.append(f"{topic} is called missing but is known")
    return problems


def _outdated(job: Job, result: Json) -> list[str]:
    """A true quote can be out of date. Only what the person said last may be called a fact."""
    problems = []
    for topic, now in evidence.standing(job.messages).items():
        fact = result[topic]
        if fact["status"] != "fact":
            continue
        if now.latest is None:
            problems.append(f"{topic} is called a fact, but what was said about it is unclear")
        elif evidence.rests_on_outdated(fact["quote"], now) or (
            topic != "authority" and fact["value"] != evidence.WORDED[topic][now.stance]
        ):
            problems.append(f"{topic} rests on a statement that was taken back")
    return problems


def _assess(job: Job, result: Json, catalog: Catalog, today: str) -> list[str]:
    problems = [
        f"claim {c} may not be used" for c in result["claim_ids"] if not catalog.usable_claim(c)
    ]
    if result["verdict"] == "shown" and not result["claim_ids"]:
        problems.append("nothing shows this")
    known = {text for p in catalog.all("product") for text in p["limitations"]}
    if not set(result["limitations"]) <= known:
        problems.append("a limitation is not the registered wording")
    return problems


def _solve(job: Job, result: Json, catalog: Catalog, today: str) -> list[str]:
    product = catalog.get("product", result["product_id"] or "")
    if not result["fits"]:
        said = (result["product_id"], result["product_approval"])
        return [] if said == (None, "not_applicable") else ["does not fit, but names a product"]
    if product is None:
        return ["fits, but names no registered product"]
    problems = [
        f"{name} differ from the registry"
        for name in _LISTS_FROM_REGISTRY
        if result[name] != product[name]
    ]
    if not set(result["capabilities"]) <= {c["text"] for c in product["capabilities"]}:
        problems.append("a capability is not in the registry")
    for claim_id in result["claim_ids"]:
        claim = catalog.usable_claim(claim_id)
        if claim is None or claim["product_id"] != product["id"]:
            problems.append(f"claim {claim_id} may not be used for this product")
    if result["product_approval"] != product["approval_status"]:
        problems.append("the product's approval status is wrong")
    waiting = {
        c["id"]
        for c in catalog.all("claim")
        if c["product_id"] == product["id"]
        and c["evidence_status"] == "verified"
        and c["approval_status"] == "pending"
    }
    if set(result["claims_needing_approval"]) != waiting:
        problems.append("the claims that wait for approval are wrong")
    price = "approved" if usable_price(catalog, product["id"], today) else "not_set"
    if result["pricing_status"] != price:
        problems.append("the pricing status is wrong")
    return problems


def _compose(job: Job, result: Json, catalog: Catalog, today: str) -> list[str]:
    wanted, parts = job.input, result["parts"]
    cited = [(p["type"], p["ref"]) for p in parts if p["type"] != "text"]
    refs = set(cited)
    problems = []
    for part in parts:
        if part["type"] == "claim" and not catalog.usable_claim(part["ref"]):
            problems.append(f"claim {part['ref']} may not be used")
        elif part["type"] == "price" and not catalog.approved_price(part["ref"], today):
            problems.append(f"price {part['ref']} is not approved")
        elif part["type"] in ("template", "product") and not catalog.get(part["type"], part["ref"]):
            problems.append(f"unknown {part['type']} {part['ref']}")
    if len(refs) != len(cited):
        problems.append("the message repeats itself")
    asked = {q["quote"] for q in wanted["questions"]}
    if asked != set(result["answered"]) | set(result["passed_on"]):
        problems.append("a question was dropped or invented")
    topics = {t for t in TOPICS if ("template", f"ask-{t}") in refs}
    if topics != set(wanted["topics"]):
        problems.append("asks for other topics than requested")
    purpose = wanted["purpose"]
    if purpose == Purpose.PROPOSE:
        solution = next((json.loads(i.content) for i in job.texts("solution")), None)
        claims = {ref for kind, ref in refs if kind == "claim"}
        if solution is None or solution["product_id"] != wanted["product_id"]:
            problems.append("a proposal needs the recommended solution")
        elif not wanted["questions"] and not claims <= set(solution["claim_ids"]):
            problems.append("a claim is not part of the recommended solution")
    if (
        purpose in (Purpose.PROPOSE, Purpose.PILOT)
        and (
            "product",
            wanted["product_id"],
        )
        not in refs
    ):
        problems.append("an offer must show the product with its limits")
    if purpose == Purpose.PILOT and not (
        ("template", "pilot-terms") in refs and any(kind == "price" for kind, _ in refs)
    ):
        problems.append("a pilot needs its terms and its price")
    return problems


def _summarise(job: Job, result: Json, catalog: Catalog, today: str) -> list[str]:
    record = " ".join(i.content for i in job.texts("qualification"))
    said = [*result["requirements"], *([result["problem"]] if result["problem"] else [])]
    return [] if all(text in record for text in said) else ["not in the qualification record"]


_CHECKS: dict[TaskKind, Check] = {
    TaskKind.READ: _read,
    TaskKind.QUALIFY: _qualify,
    TaskKind.SUMMARISE_NEED: _summarise,
    TaskKind.ASSESS: _assess,
    TaskKind.SOLVE: _solve,
    TaskKind.COMPOSE: _compose,
}


def check(job: Job, result: Json, catalog: Catalog, today: str) -> list[str]:
    return _CHECKS[job.kind](job, result, catalog, today)
