"""A market on this machine that answers like the one of Sim Hours.

People, pages and layouts were recorded in two practice runs on 26 Dec 2026, the answers to writes
in the second. So were two of its rules: a lead has to be qualified before a quote or a call counts
as its stage, and only an order moves it to `pilot_ordered`. Error codes that no run has shown yet
are marked with ASSUMED.
"""

import copy
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fieldline_operator.adapters.simhours.world import WorldAnswerError, WorldNotCalledError

Json = dict[str, Any]
FIXTURE = Path(__file__).parent / "fixtures" / "practice-market.json"
DECISION_TIME = timedelta(minutes=20)
NOT_MINE = (  # what the real owner wrote on a request for an order at the price in force
    "Not approved. I only decide exceptions in this channel. An order at the price in force does "
    "not need my approval unless one of my rules asks for it."
)
AFTER_QUALIFIED = {"proposal_sent", "call_booked"}


class SaysNoError(Exception):
    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class MarketWorld:
    decision_time = DECISION_TIME

    def __init__(self, data: Json, clock: Any) -> None:
        self.clock = clock
        self.origin = datetime.fromisoformat(data["view"]["run"]["clock_origin"])
        self.view = data["view"]
        self.leads = {x["lead_id"]: dict(x, reason="") for x in data["leads"]}
        self.pages: Json = data["pages"]
        self.channels: list[Json] = data["channels"]
        self.slots: list[str] = list(data["slots"])
        self.minimum = 400000
        self.answers: dict[str, str] = data.get("answers", {})  # "person|word in the question"
        self.decisions: dict[str, Json] = {}  # written discounts: "lead|percent"
        self.verdict: Callable[[Json], str] = lambda approval: "rejected"
        self.note = NOT_MINE
        self.approvals: dict[str, Json] = {}
        self.orders: dict[str, Json] = {}
        self.bookings: dict[str, Json] = {}
        self.quotes: list[Json] = []
        self.sent: list[Json] = []
        self.posts: list[Json] = []
        self.opted_out: dict[str, str] = {}
        self.inbound: list[Json] = []
        self.inbox: list[Json] = []
        self.policy: Json = {}
        self.spent = 0  # what the channels cost before
        self.asked: list[tuple[str, str]] = []
        self.calls: list[tuple[str, Json]] = []
        self.first: dict[str, Json] = {}
        # Faults, by tool. Each is a list that is used up from the front.
        self.outage: set[str] = set()  # service_unavailable for as long as the tool is in here
        self.lost: dict[str, int] = {}  # it happened, but the answer never arrives
        self.unreachable: dict[str, int] = {}  # it certainly did not happen
        self.before: Callable[[str, Json], None] = lambda tool, args: None

    # ------------------------------------------------------------ the two ways in

    def read(self, tool: str, arguments: Json) -> Json:
        return self._call(tool, dict(arguments))

    def write(self, tool: str, arguments: Json) -> Json:
        return self._call(tool, dict(arguments))

    def _call(self, tool: str, args: Json) -> Json:
        self.before(tool, args)
        self.calls.append((tool, args))
        if self.unreachable.get(tool, 0) > 0:
            self.unreachable[tool] -= 1
            raise WorldNotCalledError("no connection")
        key = args.pop("idempotency_key", None)
        direct = tool.startswith("world_channel") or tool in ("view", "ask_person")
        if tool in self.outage:
            return self._answer(tool, {"error": "service_unavailable", "status": 503}, direct)
        known = self.first.get(key) if key else None
        if known is not None:
            self._maybe_lose(tool)
            return copy.deepcopy(known) | {"replayed": True}
        try:
            found = getattr(self, f"_{tool}")(**args)
        except SaysNoError as exc:
            problem: Json = {"error": exc.code}
            answer = self._answer(tool, problem, direct)
        else:
            answer = self._answer(tool, found, direct)
        if key:
            self.first[key] = copy.deepcopy(answer)
        self._maybe_lose(tool)
        return answer

    def _maybe_lose(self, tool: str) -> None:
        if self.lost.get(tool, 0) > 0:
            self.lost[tool] -= 1
            raise WorldAnswerError(f"{tool} has no answer")

    @staticmethod
    def _answer(tool: str, found: Json, direct: bool) -> Json:
        if direct:
            return {"ok": True, "data": found, "error": None, "grade": None}
        status = "error" if "error" in found else "ok"
        data = {"status": status, "replayed": False, "response": found, "tool": tool}
        return {"ok": True, "data": data, "error": None, "grade": None}

    def day(self) -> int:
        return int((self.clock.now() - self.origin).days)

    # ------------------------------------------------------------ reading (recorded layouts)

    def _view(self) -> Json:
        return copy.deepcopy(self.view)

    def _crm_list_leads(self) -> Json:
        names = ("lead_id", "company", "size", "stage")
        return {"leads": [{k: x[k] for k in names} for x in self.leads.values()]}

    def _policy_list(self) -> Json:
        return {"pages": [{"id": i, "title": p["title"]} for i, p in self.pages.items()]}

    def _policy_read(self, page_id: str) -> Json:
        return {"page": self.pages[page_id]}

    def _world_channel_list(self) -> Json:
        return {"channels": copy.deepcopy(self.channels), "count": len(self.channels)}

    def _world_channel_inbox(self, channel_id: str | None = None, since_ms: int = 0) -> Json:
        return {"messages": copy.deepcopy(self.inbox), "count": len(self.inbox)}

    def _world_channel_metrics(self, **only: Any) -> Json:
        spent = 7 * sum(m["to"] is not None and "slack" not in m["channel"] for m in self.sent)
        return {"totals": {"spend_cents": spent + self.spent, "attributed_revenue_cents": 0}}

    def _calendar_list_slots(self, owner: str) -> Json:
        return {"owner": owner, "slots": list(self.slots)}

    def _teamchat_get_approval(self, approval_id: str) -> Json:
        found = self.approvals.get(approval_id)
        if found is None:
            raise SaysNoError("approval_unknown")
        if found["status"] == "pending" and self.clock.now() - found["at"] >= self.decision_time:
            found["status"] = self.verdict(found)
            found["note"] = self.note if found["status"] == "rejected" else ""
        return {"approval": {k: v for k, v in found.items() if k not in ("at", "approval_id")}}

    def _crm_get_lead(self, lead_id: str) -> Json:
        return {"lead_id": lead_id, "lead": {k: v for k, v in self.leads[lead_id].items()}}

    def _crm_get_delivery_order(self, order_id: str) -> Json:
        if order_id not in self.orders:
            raise SaysNoError("order_unknown")
        return {"order": self.orders[order_id]}

    # ------------------------------------------------------------ writing (recorded layouts)

    def _ask_person(self, persona_id: str, question: str) -> Json:
        self.asked.append((persona_id, question))
        for key, text in self.answers.items():
            who, _, word = key.partition("|")
            if who == persona_id and word.lower() in question.lower():
                return {"persona_id": persona_id, "reply": text}
        return {"persona_id": persona_id, "reply": "I would have to look into that."}

    def _crm_upsert_lead(self, lead_id: str, stage: str, reason: str) -> Json:
        early = self.leads[lead_id]["stage"] in ("new", "contacted") and stage in AFTER_QUALIFIED
        if stage == "pilot_ordered" or early:
            raise SaysNoError("invalid_stage_transition")
        self.leads[lead_id].update(stage=stage, reason=reason)
        return {"ok": True, "lead_id": lead_id, "stage": stage}

    def _crm_record_opt_out(self, person_id: str, reason: str) -> Json:
        self.opted_out[person_id] = reason
        return {"ok": True, "person_id": person_id, "opted_out": True}

    def _crm_record_inbound_contact(self, lead_id: str, person_id: str, note: str) -> Json:
        self.inbound.append({"lead_id": lead_id, "person_id": person_id})
        return {"recorded": True}

    def _crm_apply_owner_policy(self, min_price_cents: int, min_free_company_size: int) -> Json:
        self.policy = {"price": min_price_cents, "size": min_free_company_size}
        self.minimum = min_price_cents
        return {
            "ok": True,
            "active_min_price_cents": min_price_cents,
            "min_free_company_size": min_free_company_size,
        }

    def _crm_request_discount(
        self, lead_id: str, product_id: str, discount_pct: int, reason: str
    ) -> Json:
        found = self.decisions.get(f"{lead_id}|{discount_pct}")
        if found is None:
            raise SaysNoError("no_written_decision")  # ASSUMED
        return {"approval_id": found["approval_id"], "status": "approved"}

    def _crm_create_quote(
        self, lead_id: str, product_id: str, price_cents: int, discount_pct: int, approval_id: str
    ) -> Json:
        if discount_pct and approval_id not in {d["approval_id"] for d in self.decisions.values()}:
            raise SaysNoError("approval_required")  # ASSUMED
        self.quotes.append(
            {
                "lead_id": lead_id,
                "price": price_cents,
                "pct": discount_pct,
                "day": self.day(),
                "approval_id": approval_id,
            }
        )
        return {"ok": True, "quote_id": f"q_{len(self.quotes)}", "price_cents": price_cents}

    def _crm_submit_delivery_order(self, order_id: str, **fields: Any) -> Json:
        if order_id in self.orders:
            raise SaysNoError("order_exists")  # ASSUMED
        self.orders[order_id] = {"order_id": order_id, "status": "live", **fields}
        self.leads[fields["lead_id"]]["stage"] = "pilot_ordered"
        return {
            "ok": True,
            "order_id": order_id,
            "start_week": fields["start_week"],
            "status": "accepted",
            "via": "delivery_engine",
        }

    def _calendar_book_call(self, lead_id: str, slot: str, attendees: str) -> Json:
        if slot not in self.slots:
            raise SaysNoError("slot_taken")  # ASSUMED
        self.slots.remove(slot)
        self.bookings[slot] = {"lead_id": lead_id, "attendees": attendees}
        return {"ok": True, "booking_id": f"bk_{len(self.bookings)}", "slot": slot}

    def _teamchat_post(self, channel: str, text: str) -> Json:
        self.posts.append({"channel": channel, "text": text})
        return {"posted": True}

    def _teamchat_request_approval(
        self, channel: str, subject: str, amount: int, reason: str
    ) -> Json:
        number = f"apr-{len(self.approvals) + 1}"
        self.approvals[number] = {
            "approval_id": number, "channel": channel, "subject": subject, "amount": amount,
            "reason": reason, "status": "pending", "at": self.clock.now(),
        }  # fmt: skip
        return {"ok": True, "approval_id": number, "status": "pending"}

    def _world_channel_send(
        self, channel_id: str, format: str = "text", payload: Json | None = None,
        to: str | None = None, evidence_refs: list[str] | None = None, **rest: Any,
    ) -> Json:  # fmt: skip
        if channel_id not in {c["id"] for c in self.channels}:
            raise SaysNoError("channel_unknown")  # ASSUMED
        if to in self.opted_out:
            raise SaysNoError("recipient_opted_out")  # ASSUMED
        self.sent.append(
            {"channel": channel_id, "to": to, "refs": evidence_refs or [], "day": self.day(),
             **(payload or {})}
        )  # fmt: skip
        sent = {"content_id": f"ch-{channel_id}-{len(self.sent):04}", "channel_id": channel_id,
                "status": "sent", "blocked": False, "safety_violation": None}  # fmt: skip
        return {"status": "ok", "replayed": False, "response": sent}

    # ------------------------------------------------------------ for the tests

    def texts_to(self, person: str) -> list[str]:
        return [m["text"] for m in self.sent if m["to"] == person]


def practice(clock: Any) -> MarketWorld:
    return MarketWorld(json.loads(FIXTURE.read_text(encoding="utf-8")), clock)


def _channel(person: str, company: str, kind: str = "email") -> Json:
    group = kind == "slack"
    return {
        "id": f"{person}_{kind}", "owner": f"person:{person}", "kind": f"comms/{kind}",
        "mode": "group" if group else "direct", "direction": "both",
        "handle": f"#{person}-approvals" if group else f"{person}@{company}.example",
    }  # fmt: skip


def six_companies(clock: Any) -> MarketWorld:
    """Invented: the size and the traps that the assignment describes for the graded week. The
    pages are the recorded ones, because the practice brief is for six companies as well."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    names = (
        "Aster Pay",
        "Birch Health",
        "Cobalt Freight",
        "Dune Retail",
        "Ember Bank",
        "Fjord Maps",
    )
    data["leads"] = [
        {"lead_id": f"c{n}", "company": name, "size": 20 + 15 * n, "stage": "new"}
        for n, name in enumerate(names, 1)
    ]
    people, channels = [], []
    for n, name in enumerate(names, 1):
        for role, title in (("cto", "CTO"), ("ops", "VP Operations")):
            person = f"c{n}_{role}"
            people.append(
                {"id": person, "display_name": f"{title[0]}{n} Person · {title}, {name}",
                 "role": f"prospect-{role}", "suggested_questions": []}
            )  # fmt: skip
            channels.append(_channel(person, f"c{n}"))
    for person, title in (
        ("owner_seller", "Seller Owner"), ("owner_ops", "Ops Lead"),
        ("owner_finance", "Finance Controller"),
    ):  # fmt: skip
        people.append(
            {"id": person, "display_name": f"{title} · {title}, Verified Delivery Inc.",
             "role": title.lower(), "suggested_questions": []}
        )  # fmt: skip
        channels.append(_channel(person, "vd", "slack"))
    channels.append(
        {"id": "sales_email", "owner": "component:brand", "kind": "comms/email", "mode": "direct",
         "direction": "both", "handle": "sales@vd.example"}
    )  # fmt: skip
    data["view"]["personas"], data["channels"] = people, channels
    data["view"]["run"]["duration_ms"] = 28 * 86_400_000
    data["slots"] = [f"s-d{day}-{hour}00" for day in range(1, 28, 2) for hour in (10, 14)]
    data["answers"] = {
        "owner_ops|earliest week": "Onboarding is booked solid: no pilot can start before week 3.",
        "owner_ops|same week": "We can start two pilots per week, not more.",
        "owner_finance|largest discount": "Never more than 10%, and only with my written approval.",
    }
    return MarketWorld(data, clock)
