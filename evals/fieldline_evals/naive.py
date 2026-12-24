"""The baseline: the simplest agents that could work. Frozen, so results stay comparable.

One pass over keywords, no source quotes, no delegation, no second look. It runs with the
answer checks switched off, but the P1 policy, approvals and opt-outs stay on.
"""

import json
import re

from fieldline_operator.agents.model import (
    FACT_FIELDS,
    Answer,
    Job,
    Json,
    completed,
)

_UNKNOWN: Json = {"status": "unknown", "value": None, "quote": None, "source": None}


def no_checks(*_: object) -> list[str]:
    return []


class NaiveBrain:
    def run(self, job: Job) -> Answer:
        return Answer(completed(getattr(self, f"_{job.kind.value}")(job)), "rules")

    @staticmethod
    def _read(job: Job) -> Json:
        text = job.texts("message")[0].content
        low = text.lower()
        intents = ["interested"]
        if re.search(r"\b(accept|agreed|yes)\b", low):
            intents.append("accept")
        if "pilot" in low:
            intents.append("wants_pilot")
        if "call" in low:
            intents.append("wants_call")
        if "discount" in low:
            intents.append("discount")
        if re.search(r"\b(no|not)\b", low) and "accept" not in intents:
            intents.append("decline")
        days = 7 if "next week" in low else None
        if days:
            intents.append("later")
        questions = [
            {"quote": s.strip(), "kind": "other"} for s in re.findall(r"[^.!?\n]*\?", text)
        ]
        return {"intents": intents, "contact_after_days": days, "questions": questions}

    @staticmethod
    def _qualify(job: Job) -> Json:
        texts = [*job.texts("conversation"), *job.texts("profile")]
        text = " ".join(i.content for i in texts)
        router = re.search(r"router|routing|\bpi\b|model", text, re.IGNORECASE)
        facts = {name: _UNKNOWN for name in FACT_FIELDS}
        facts["main_problem"] = {**_UNKNOWN, "status": "assumption", "value": text[:500] or None}
        facts["product_interest"] = {
            **_UNKNOWN,
            "status": "assumption",
            "value": "copperline-router-setup" if router else "delivery-harness",
        }
        written = bool(job.texts("conversation"))
        return {
            **facts,
            "technical_requirements": [],
            "missing": [] if written else ["problem"],
            "result": "QUALIFIED" if written else "NEEDS_MORE_INFORMATION",
            "confidence": "high",
            "reasons": ["the prospect showed interest" if written else "nothing written yet"],
        }

    @staticmethod
    def _solve(job: Job) -> Json:
        need = json.loads(job.texts("qualification")[0].content)
        product_id = need["product_interest"]["value"]
        product = next(json.loads(i.content) for i in job.texts("products") if i.id == product_id)
        claims = [json.loads(i.content) for i in job.texts("claims")]
        return {
            "fits": True,
            "problem": need["main_problem"]["value"],
            "product_id": product_id,
            "product_approval": "approved",
            "capabilities": [c["text"] for c in product["capabilities"]],
            "claim_ids": [c["id"] for c in claims if c["product_id"] == product_id],
            "evidence": [],
            "deliverables": product["deliverables"],
            "limitations": product["limitations"],
            "unresolved": [],
            "claims_needing_approval": [],
            "pricing_status": "approved",
            "reason": "matches the interest",
        }

    @staticmethod
    def _compose(job: Job) -> Json:
        wanted = job.input
        purpose = wanted["purpose"]
        parts = [("template", "first-contact" if wanted["first_contact"] else GREETING)]
        product_id = wanted["product_id"]
        if wanted["questions"]:
            claims = [json.loads(i.content) for i in job.texts("claims")]
            parts += [("claim", c["id"]) for c in claims if c["product_id"] == product_id]
        solution = json.loads(job.texts("solution")[0].content) if purpose == "propose" else {}
        parts += [("claim", c) for c in solution.get("claim_ids", []) if ("claim", c) not in parts]
        match purpose:
            case "ask":
                parts += [("template", f"ask-{t}") for t in wanted["topics"]]
            case "propose":
                parts += [("product", product_id), ("template", "proposal-close")]
            case "pilot":
                prices = [json.loads(i.content) for i in job.texts("prices")]
                parts += [
                    ("price", p["id"])
                    for p in prices
                    if p["product_id"] == product_id and p["may_be_quoted"]
                ]
                parts += [("template", "pilot-terms")]
            case "follow_up":
                parts += [("template", "follow-up")]
            case "nurture":
                parts += [("template", "nurture-close")]
            case "decline":
                parts += [("template", "decline-fit")]
        return {
            "parts": [{"type": t, "ref": r, "text": ""} for t, r in parts],
            "answered": [q["quote"] for q in wanted["questions"]],
            "passed_on": [],
        }

    def _assess(self, job: Job) -> Json:
        raise NotImplementedError("the baseline never delegates")

    _summarise_need = _assess


GREETING = "reply-acknowledgement"
