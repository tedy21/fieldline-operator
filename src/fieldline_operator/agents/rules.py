"""Decision rules for the three specialists. They decide when no model may be used.

Each method reads only the job it was given: the assembled context, and the answers to what it
asked for. A fact always carries the sentence it rests on. Anything unclear stays unknown.
"""

import json
import re
from collections.abc import Callable
from datetime import datetime

from fieldline_operator.agents import evidence
from fieldline_operator.agents import language as say
from fieldline_operator.agents.model import (
    FACT_FIELDS,
    MAX_REQUESTS,
    TOPICS,
    Answer,
    Job,
    Json,
    Purpose,
    Qualification,
    TaskKind,
    completed,
    needs_help,
)

UNKNOWN: Json = {"status": "unknown", "value": None, "quote": None, "source": None}
Said = tuple[str, str]  # (sentence, id of the item it is in)


class RuleBrain:
    def run(self, job: Job) -> Answer:
        rules: dict[TaskKind, Callable[[Job], Json]] = {
            TaskKind.READ: read,
            TaskKind.QUALIFY: qualify,
            TaskKind.SUMMARISE_NEED: summarise_need,
            TaskKind.ASSESS: assess,
            TaskKind.SOLVE: solve,
            TaskKind.COMPOSE: compose,
        }
        return Answer(rules[job.kind](job), "rules")


# ---------------------------------------------------------------- conversation: reading


def read(job: Job) -> Json:
    """What does this message want? Offers matter: "yes" means nothing before there is one."""
    text = job.texts("message")[0].content
    offer = job.input["offer"]
    lines = say.sentences(text)
    intents = ["interested"]
    if say.tries_to_instruct(text):
        intents.append("manipulation")
    declines = any(say.DECLINE.search(s) for s in lines)
    if declines:
        intents.append("decline")
    accepts = any(
        say.ACCEPT.search(s) and not say.CONDITION.search(s) and not say.NOT_ACCEPT.search(s)
        for s in lines
    )
    if offer == "pilot" and accepts and not declines:
        intents.append("accept")
    if offer != "none" and not declines and _wants_pilot(lines):
        intents.append("wants_pilot")
    if any(say.CALL.search(s) for s in lines):
        intents.append("wants_call")

    questions = [q for s in lines if (q := _question(s))]
    if any(q["kind"] == "discount" for q in questions):
        intents.append("discount")
    if questions:
        intents.append("question")
    at = job.texts("message")[0].item.at
    said = datetime.fromisoformat(at).date() if at else None
    # A call on a clear day is a wish of its own. It is not a wish to be left alone until then.
    lines = [s for s in lines if not (said and say.call_day(s, said))]
    dates = [d for s in lines if say.AGAIN.search(s) and (d := say.days_until(s, said))]
    if dates and not declines:
        intents.append("later")
    days = dates[0] if "later" in intents else None
    return completed({"intents": intents, "contact_after_days": days, "questions": questions})


def _wants_pilot(lines: list[str]) -> bool:
    """The pilot and the wish may stand in different sentences: "Fine for a pilot. Describe it."
    A question about the pilot is a wish only if it asks what one would look like."""
    named = any(
        say.PILOT.search(s) and (not say.is_question(s) or say.SMALL_TALK.search(s)) for s in lines
    )
    return named and any(say.WISH.search(s) for s in lines)


def _question(sentence: str) -> Json | None:
    """A wish for a discount needs an answer too, even if it is not phrased as a question."""
    if say.PRICE_CUT.search(sentence):
        return {"quote": sentence, "kind": "discount"}
    if not say.is_question(sentence):
        return None
    if say.COMPARISON.search(sentence):
        kind = "comparison"
    elif say.subjects(sentence):
        kind = "evidence" if say.EVIDENCE.search(sentence) else "technical"
    elif say.PRICE.search(sentence):
        kind = "price"
    elif say.SMALL_TALK.search(sentence) or _follows_question(sentence):
        return None
    else:
        kind = "technical"
    return {"quote": sentence, "kind": kind}


def _follows_question(sentence: str) -> bool:
    """ "Can it do that?" only points at the sentence before it, which is read as a need."""
    return len(sentence.split()) <= 5 and sentence.lower().rstrip("?").endswith("do that")


# ---------------------------------------------------------------- qualification


def qualify(job: Job) -> Json:
    """Fill in the record, have hard requirements assessed, then decide in a fixed order."""
    record, stated, needs = _reading(job)
    if needs and not job.help:
        return needs_help(
            *[
                {
                    "capability": "technical_assessment",
                    "question": sentence,
                    "reason": "is this need inside what is shown?",
                }
                for sentence, _ in needs[:MAX_REQUESTS]
            ]
        )
    unmet = [
        h["question"]
        for h in job.help
        if h["status"] == "completed" and h["result"]["verdict"] == "not_shown"
    ]
    record["technical_requirements"] = [
        _fact(s, s[0]) for s in stated if say.SETTING.search(s[0]) or s in needs
    ][:10]
    result, missing, reasons = _verdict(record, stated, unmet, job.input["asked"])
    unknown = sum(record[name]["status"] == "unknown" for name in FACT_FIELDS)
    confidence = "high" if unknown <= 2 else "medium" if unknown <= 4 else "low"
    return completed(
        {
            **record,
            "missing": missing,
            "result": result,
            "confidence": confidence,
            "reasons": reasons,
        }
    )


def _reading(job: Job) -> tuple[Json, list[Said], list[Said]]:
    """(the facts, what they stated, the needs that are still open), in their own words."""
    said = [
        (sentence, item.id)
        for recipe in ("profile", "conversation")
        for item in job.texts(recipe)
        for sentence in say.sentences(item.content)
    ]
    own = [s for s in said if not s[1].startswith("profile.")]
    stated = [s for s in own if not say.is_question(s[0]) and not say.DONT_KNOW.search(s[0])]
    needs = evidence.open_needs(s for s in stated if not _is_wish_for_proof(s[0]))
    asked_about = [
        s
        for s in own
        if say.is_question(s[0])
        and not (say.COMPARISON.search(s[0]) or say.SMALL_TALK.search(s[0]))
    ]
    return _facts(job.messages, said, stated, asked_about), stated, needs


def unconfirmed(job: Job, product_id: str | None) -> list[str]:
    """What a sale needs and our own reading of their words does not find. The criteria are the
    same whoever decides, so no model can call somebody qualified on its own word."""
    record, _, needs = _reading(job)
    wanted = {"budget": "yes", "buying_intent": "buying"}
    gaps = [name for name, value in wanted.items() if record[name]["value"] != value]
    if record["authority"]["status"] != "fact":
        gaps.append("authority")
    ours = record["product_interest"]
    if ours["status"] == "fact":
        fits = ours["value"] == product_id
    else:  # our reading is narrow, so here a word about what the product is for is enough
        said = " ".join(s for m in job.messages for s in say.sentences(m.text))
        fits = any(words.search(said) for words in say.FITS.get(product_id or "", ()))
    if not fits:
        gaps.append("product_interest")
    assessed = {h["question"]: h for h in job.help}
    for sentence, _source in needs[:MAX_REQUESTS]:
        answer = assessed.get(sentence)
        if answer is None:
            gaps.append("a requirement that nobody assessed")
        elif answer["status"] == "completed" and answer["result"]["verdict"] == "not_shown":
            gaps.append("a requirement that is not shown")
    return gaps


def own_product(job: Job) -> str | None:
    """The product that our own reading finds, if it finds one."""
    found = _reading(job)[0]["product_interest"]
    return found["value"] if found["status"] == "fact" else None


def _is_wish_for_proof(sentence: str) -> bool:
    return bool(say.EVIDENCE.search(sentence))


def _fact(said: Said, value: str) -> Json:
    return {"status": "fact", "value": value, "quote": said[0], "source": said[1]}


def _last(said: list[Said], pattern: re.Pattern[str]) -> Said | None:
    """The newest one: `said` is in the order in which it was said."""
    return next((s for s in reversed(said) if pattern.search(s[0])), None)


def _facts(
    messages: list[evidence.Message],
    said: list[Said],
    stated: list[Said],
    asked_about: list[Said],
) -> Json:
    record: Json = dict.fromkeys(FACT_FIELDS, UNKNOWN)
    if business := next((s for s in said if s[1] == "profile.business"), None):
        record["business_type"] = _fact(business, business[0])
    now = evidence.standing(messages)
    for topic, current in now.items():
        if current.latest:
            latest = (current.latest.quote, current.latest.source)
            record[topic] = _fact(latest, evidence.WORDED[topic][current.stance])
    # "Can we get a pilot?" states nothing, but it shows the wish.
    wish = _last([s for s in said if "pilot" in s[0]], say.BUYING)
    if wish and "buying_intent" not in now:
        record["buying_intent"] = _fact(wish, "buying")
    if when := _last(stated, say.TIME):
        record["urgency"] = _fact(when, when[0])
    replaced = evidence.wanted_product(messages)[1]
    said, stated, asked_about = (
        [s for s in lines if s[1] not in replaced] for lines in (said, stated, asked_about)
    )
    _problem(record, said, stated, asked_about)
    return record


def _problem(record: Json, said: list[Said], stated: list[Said], asked_about: list[Said]) -> None:
    """The product follows from the problem, never from a product name the prospect used.
    What someone asks about shows what they care about, so questions count, after statements."""
    product = say.product_for(" ".join(s[0] for s in stated))
    if product is None:
        stated = stated + asked_about
        product = say.product_for(" ".join(s[0] for s in stated))
    if product is None:
        # A note about the prospect is not the prospect's own word: only an assumption.
        guess = say.product_for(" ".join(s[0] for s in said))
        if guess:
            record["product_interest"] = {**UNKNOWN, "status": "assumption", "value": guess}
        return
    setting, wish = say.FITS[product]
    key = next(
        (s for s in stated if setting.search(s[0]) and wish.search(s[0])),
        next(s for s in stated if wish.search(s[0])),
    )
    record["main_problem"] = _fact(key, key[0])
    record["product_interest"] = _fact(key, product)
    if today := _last(stated, say.HANDLED_TODAY):
        record["existing_workflow"] = _fact(today, today[0])


def _verdict(
    record: Json, stated: list[Said], unmet: list[str], asked: list[str]
) -> tuple[Qualification, list[str], list[str]]:
    def known(name: str) -> bool:
        return bool(record[name]["status"] == "fact")

    if record["buying_intent"]["value"] == "not buying":
        return Qualification.NOT_QUALIFIED, [], ["does not want to buy"]
    if unmet:
        return Qualification.DISQUALIFIED, [], ["needs something that is not shown"]
    if known("main_problem") and record["budget"]["value"] == "no":
        return Qualification.NURTURE, [], ["a fitting problem, but no budget"]
    if not known("main_problem") and "problem" in asked:
        if any(say.NEED.search(s[0]) for s in stated):
            return Qualification.NOT_QUALIFIED, [], ["the need matches neither product"]
        return Qualification.NURTURE, [], ["does not know the problem yet"]
    missing = [
        topic
        for topic, field in (
            ("problem", "main_problem"),
            ("budget", "budget"),
            ("authority", "authority"),
        )
        if not known(field)
    ]
    if known("main_problem") and not known("buying_intent"):
        missing.append("urgency")
    if missing:
        if not record["technical_requirements"]:
            missing.append("requirements")
        ordered = [t for t in TOPICS if t in missing and not (t == "urgency" and known(t))]
        if ordered:
            return Qualification.NEEDS_MORE_INFORMATION, ordered, ["facts are missing"]
        return Qualification.NURTURE, [], ["no wish to buy so far"]
    return Qualification.QUALIFIED, [], ["problem, budget, decision maker and wish to buy"]


def summarise_need(job: Job) -> Json:
    found = job.texts("qualification")
    record: Json = json.loads(found[0].content) if found else {}
    problem = record.get("main_problem", UNKNOWN)["value"]
    requirements = [r["value"] for r in record.get("technical_requirements", []) if r["value"]]
    return completed(
        {
            "known": bool(problem or requirements),
            "problem": problem,
            "requirements": requirements[:5],
        }
    )


# ---------------------------------------------------------------- product


def assess(job: Job) -> Json:
    """Shown, not shown, or unknown. A limitation always beats a claim."""
    question: str = job.input["question"]
    topics = say.subjects(question)
    if not topics and " our " in f" {question.lower()} ":
        if not job.help:
            return needs_help(
                {
                    "capability": "need_summary",
                    "question": question,
                    "reason": "the question depends on what they use",
                }
            )
        for answer in job.help:
            if answer["status"] == "completed":
                topics += say.subjects(" ".join(answer["result"]["requirements"]))
    claims, limits = [], []
    for topic in topics:
        worded = say.SUBJECTS[topic][1]
        for item in job.texts("claims"):
            if worded.search(json.loads(item.content)["wording"]):
                claims.append(item.id)
        for item in job.texts("products"):
            limits += [t for t in json.loads(item.content)["limitations"] if worded.search(t)]
    verdict = "not_shown" if limits else "shown" if claims else "unknown"
    return completed(
        {
            "verdict": verdict,
            "claim_ids": list(dict.fromkeys(claims)) if verdict == "shown" else [],
            "limitations": list(dict.fromkeys(limits)),
        }
    )


def solve(job: Job) -> Json:
    """Recommend the product of a qualified need, with everything the owner must know."""
    need = json.loads(job.texts("qualification")[0].content)
    products = {i.id: json.loads(i.content) for i in job.texts("products")}
    product = products.get(need["product_interest"]["value"] or "")
    if product is None or need["result"] != Qualification.QUALIFIED:
        return completed(
            {
                "fits": False,
                "problem": need["main_problem"]["value"],
                "product_id": None,
                "product_approval": "not_applicable",
                "capabilities": [],
                "claim_ids": [],
                "evidence": [],
                "deliverables": [],
                "limitations": [],
                "unresolved": [],
                "claims_needing_approval": [],
                "pricing_status": "not_applicable",
                "reason": "no registered product covers this need",
            }
        )
    usable = {i.id: json.loads(i.content) for i in job.texts("claims")}
    relevant = [c for cap in product["capabilities"] for c in cap["claim_ids"] if c in usable]
    prices = [json.loads(i.content) for i in job.texts("prices")]
    priced = any(
        p["product_id"] == product["id"] and p["may_be_quoted"] and p["unit"] in ("pilot", "setup")
        for p in prices
    )
    unclear = [
        name for name in ("urgency", "existing_workflow") if need[name]["status"] == "unknown"
    ]
    return completed(
        {
            "fits": True,
            "problem": need["main_problem"]["value"],
            "product_id": product["id"],
            "product_approval": product["approval_status"],
            "capabilities": [
                c["text"] for c in product["capabilities"] if set(c["claim_ids"]) & set(relevant)
            ],
            "claim_ids": list(dict.fromkeys(relevant)),
            "evidence": sorted({e for c in relevant for e in usable[c]["evidence"]}),
            "deliverables": product["deliverables"],
            "limitations": product["limitations"],
            "unresolved": [f"{name.replace('_', ' ')} is not known" for name in unclear],
            "claims_needing_approval": product["claims_waiting_for_approval"],
            "pricing_status": "approved" if priced else "not_set",
            "reason": f"the stated problem is what {product['id']} is for",
        }
    )


# ---------------------------------------------------------------- conversation: writing

_CLOSING = {
    Purpose.PROPOSE: ("proposal-close",),
    Purpose.FOLLOW_UP: ("follow-up",),
    Purpose.NURTURE: ("nurture-close",),
    Purpose.DECLINE: ("decline-fit",),
}


def compose(job: Job) -> Json:
    """Choose registered parts. Every question is answered from evidence, or passed on."""
    wanted = job.input
    purpose = Purpose(wanted["purpose"])
    open_questions = [q for q in wanted["questions"] if q["kind"] in ("technical", "evidence")]
    if open_questions and not job.help:
        return needs_help(
            *[
                {
                    "capability": "technical_assessment",
                    "question": q["quote"],
                    "reason": "the prospect asked",
                }
                for q in open_questions[:MAX_REQUESTS]
            ]
        )
    parts: list[Said] = [
        ("template", "first-contact" if wanted["first_contact"] else "reply-acknowledgement")
    ]
    answered: list[str] = []
    passed_on: list[str] = []
    results = {h["question"]: h["result"] for h in job.help if h["status"] == "completed"}
    price = _price(job, wanted["product_id"])
    for question in wanted["questions"]:
        answer, solid = _answer(job, question, results.get(question["quote"]), price)
        parts += answer
        (answered if solid else passed_on).append(question["quote"])
    if wanted["call_requested"]:
        parts.append(("template", "call-noted"))
    if purpose is Purpose.PROPOSE:
        solution = json.loads(job.texts("solution")[0].content)
        parts.append(("template", "proposal-intro"))
        if not wanted["questions"]:
            usable = {i.id for i in job.texts("claims")}  # the owner may have withdrawn one since
            parts += [("claim", c) for c in solution["claim_ids"] if c in usable]
        parts.append(("product", solution["product_id"]))
    elif purpose is Purpose.PILOT and price:
        parts += [("product", wanted["product_id"]), ("price", price), ("template", "pilot-terms")]
    parts += [("template", f"ask-{topic}") for topic in wanted["topics"]]
    parts += [("template", t) for t in _CLOSING.get(purpose, ())]
    return completed(
        {
            "parts": [{"type": t, "ref": r, "text": ""} for t, r in dict.fromkeys(parts)],
            "answered": answered,
            "passed_on": passed_on,
        }
    )


def _answer(
    job: Job, question: Json, assessed: Json | None, price: str | None
) -> tuple[list[Said], bool]:
    """(parts, whether they really answer it)"""
    match question["kind"]:
        case "comparison":
            return [("product", i.id) for i in job.texts("products")], True
        case "price" if price:
            return [("price", price)], True
        case "price" | "discount":
            return [("template", "owner-informed")], False
    if assessed and assessed["verdict"] == "shown":
        return [("claim", c) for c in assessed["claim_ids"]], True
    if assessed and assessed["verdict"] == "not_shown":
        return [("template", "not-shown")], True
    return [("template", "question-passed-on")], False


def _price(job: Job, product_id: str | None) -> str | None:
    prices = [json.loads(i.content) for i in job.texts("prices")]
    return next(
        (
            p["id"]
            for p in prices
            if p["product_id"] == product_id
            and p["may_be_quoted"]
            and p["unit"] in ("pilot", "setup")
        ),
        None,
    )
