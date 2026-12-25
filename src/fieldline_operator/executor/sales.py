"""The sales workflow: what each event, agent answer and delivery result changes.

Runs inside the caller's transaction and never calls an agent or a service. State follows what
was really delivered: a proposal counts once the outbox says it was sent, not when it was written.
"""

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, time
from typing import Any

from fieldline_operator.agents import evidence
from fieldline_operator.agents import language as say
from fieldline_operator.agents.checks import usable_price
from fieldline_operator.agents.model import Json, Purpose, Qualification, TaskKind
from fieldline_operator.common import Clock, canonical_json, iso, new_id, sha256_json, sha256_text
from fieldline_operator.executor import forecast
from fieldline_operator.executor.states import (
    State,
    TransitionError,
    qualification_result,
    refusal,
)
from fieldline_operator.executor.tasks import TaskBoard, TaskLimitError
from fieldline_operator.memory import worklog
from fieldline_operator.memory.service import Memory
from fieldline_operator.messaging.outbox import CORRECTED, OVERTAKEN, RUN_OVER, Outbox, Submission
from fieldline_operator.messaging.scheduler import CALL, MESSAGES, Scheduler
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import operations, runs, workflow
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.persistence.records import Contact, OutboxItem
from fieldline_operator.persistence.workflow import Prospect, ProspectAction, Scheduled, Task
from fieldline_operator.policy.model import ActionKind, OutboundRequest, Part, PartType
from fieldline_operator.registry.catalog import Catalog
from fieldline_operator.registry.service import RegistryService

SILENCE_DAYS = 3
MAX_FOLLOW_UPS = 2
MAX_TIMES_ASKED = 2
ORDER = "order"
REOPENED = ":reopened"  # ends the key of a second reading, so that there is no third
SUPERSEDED = "superseded by a newer message"
TAKEN_BACK = "the prospect took back what it rested on"
# Intents that answer our last message. Out of a late one, they may answer an older message.
_DECISIONS = {"accept", "decline", "later", "wants_pilot"}
# Cancellations the workflow already knows about. Any other one is news for the owner.
_EXPECTED_CANCELS = {
    SUPERSEDED, TAKEN_BACK, RUN_OVER, OVERTAKEN, "opted out", "contact on hold",
}  # fmt: skip
_WAITING_FOR_REPLY = {
    State.CONTACTED,
    State.QUALIFICATION_PENDING,
    State.SOLUTION_PROPOSED,
    State.PILOT_PROPOSED,
}
_NOT_REOPENED_BY_OLD_NEWS = {State.LOST, State.FOLLOW_UP_PENDING}


_Handler = Callable[[sqlite3.Connection, TraceContext, Task, Prospect, Json], Submission | None]


class SalesWorkflow:
    def __init__(
        self,
        registry: RegistryService,
        outbox: Outbox,
        board: TaskBoard,
        scheduler: Scheduler,
        memory: Memory,
        tracer: Tracer,
        clock: Clock,
    ) -> None:
        self._registry = registry
        self._outbox = outbox
        self._board = board
        self._scheduler = scheduler
        self._memory = memory
        self._tracer = tracer
        self._clock = clock
        self._apply: dict[TaskKind, _Handler] = {
            TaskKind.READ: self._after_read,
            TaskKind.QUALIFY: self._after_qualify,
            TaskKind.SOLVE: self._after_solve,
            TaskKind.COMPOSE: self._after_compose,
        }

    # ------------------------------------------------------------ what messaging reports

    def _ensure(self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact) -> Prospect:
        found = workflow.find_prospect(conn, ctx.session_id, contact.contact_id)
        if found:
            return found
        prospect_id = new_id("pro")
        workflow.insert_prospect(
            conn,
            prospect_id=prospect_id,
            session_id=ctx.session_id,
            contact_id=contact.contact_id,
            profile_json=None,
            at=self._now(),
        )
        self._trace(conn, ctx, "prospect.created", State.NEW, "first contact", prospect_id)
        prospect = self._get(conn, prospect_id)
        if repo.is_opted_out(conn, contact.address_hash):
            self._move(conn, ctx, prospect, State.OPTED_OUT, "had opted out before")
        return self._get(conn, prospect_id)

    def prospect_arrived(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        contact: Contact,
        profile: dict[str, str],
        *,
        wrote: bool,
    ) -> None:
        prospect = self._ensure(conn, ctx, contact)
        if profile:
            self._update(
                conn,
                prospect,
                profile_json=canonical_json(profile),
                profile_event_id=ctx.event_id,
                profile_at=self._now(),
            )
        if not wrote and prospect.state == State.NEW:
            self._add(conn, ctx, prospect, TaskKind.QUALIFY, {"asked": []}, f"qualify:{_at(ctx)}")

    def message_received(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact
    ) -> None:
        prospect = self._ensure(conn, ctx, contact)
        if prospect.state == State.OPTED_OUT or repo.is_on_hold(conn, contact.address_hash):
            return
        self._scheduler.cancel_for(
            conn, ctx, prospect.prospect_id, "the prospect wrote", only=MESSAGES
        )
        self._update(conn, prospect, follow_ups=0)
        if prospect.state == State.WON:
            self._escalate(conn, ctx, prospect, "a won customer wrote")
            return
        self._reconsider(conn, ctx, prospect)
        self._read(conn, ctx, self._get(conn, prospect.prospect_id), f"read:{_at(ctx)}")

    def _said(self, conn: sqlite3.Connection, prospect: Prospect) -> list[evidence.Message]:
        return [
            evidence.Message(r.source_ref, r.content or "", r.said_at or r.created_at, r.said_in)
            for r in self._memory.conversation(conn, prospect.contact_id)
        ]

    def _reconsider(self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect) -> None:
        """Does the sale still rest on what the person says now? If not, it starts over.

        Runs in the transaction that stores the message, before any agent reads it. So nobody can
        approve or send, in between, what the person has just taken back.
        """
        if qualification_result(prospect) != Qualification.QUALIFIED:
            return
        record = json.loads(prospect.qualification_json or "{}")
        changed = evidence.taken_back(record, self._said(conn, prospect))
        if not changed:
            return
        topics = ", ".join(changed)
        self._drop_unfinished(conn, prospect)
        for item in workflow.waiting_messages(conn, prospect.prospect_id):
            self._outbox.withdraw(conn, item.outbox_id, TAKEN_BACK)
        self._withdraw_orders(conn, prospect, TAKEN_BACK)
        self._trace(
            conn, ctx, "evidence.superseded", topics, "a newer statement replaced an older one",
            prospect.prospect_id,
        )  # fmt: skip
        if self._order_under_way(conn, prospect):
            reason = f"took back or changed: {topics}, but an order is already under way"
            self._escalate(conn, ctx, prospect, reason)
            return  # its result still belongs to this offer
        self._update(conn, prospect, qualification_json=None, solution_json=None, offer="none")
        self._escalate(conn, ctx, prospect, f"took back or changed: {topics}; asking again")

    @staticmethod
    def _order_under_way(conn: sqlite3.Connection, prospect: Prospect) -> bool:
        items = [
            repo.get_outbox(conn, a.outbox_id)
            for a in workflow.actions_of(conn, prospect.prospect_id)
            if a.purpose == ORDER and not a.settled
        ]
        return any(i is not None and i.state not in ("cancelled", "failed") for i in items)

    def _drop_unfinished(self, conn: sqlite3.Connection, prospect: Prospect) -> None:
        for old in workflow.list_tasks(conn, prospect.prospect_id):
            unfinished = old.state in ("pending", "waiting", "answered")
            if unfinished and old.kind != TaskKind.READ:
                workflow.set_task_state(
                    conn, old.task_id, "cancelled", self._now(), error=SUPERSEDED
                )

    def _read(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect, key: str
    ) -> None:
        offer = self._offer_that_left(conn, prospect) or prospect.offer
        self._add(
            conn, ctx, prospect, TaskKind.READ, {"event_id": ctx.event_id, "offer": offer}, key
        )

    @staticmethod
    def _offer_that_left(conn: sqlite3.Connection, prospect: Prospect) -> str | None:
        """An offer that the person may have seen, although the sale has not moved on yet.

        Events are stored while another thread sends, so an answer can overtake our own record.
        """
        left = {
            action.purpose
            for action in workflow.actions_of(conn, prospect.prospect_id)
            if not action.settled
            and (item := repo.get_outbox(conn, action.outbox_id)) is not None
            and item.state in ("executing", "uncertain", "sent")
        }
        if Purpose.PILOT in left:
            return "pilot"
        if Purpose.PROPOSE in left and prospect.offer == "none":
            return "solution"
        return None

    def contact_held(self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact) -> None:
        self._ensure(conn, ctx, contact)
        self._halt(conn, ctx, contact, "contact on hold", only=MESSAGES)  # the owner may still call

    def contact_cleared(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact
    ) -> None:
        """Read what arrived, or was interrupted, while the contact was on hold."""
        prospect = workflow.find_prospect(conn, ctx.session_id, contact.contact_id)
        if prospect is None:
            return
        read = {
            t.event_id
            for t in workflow.list_tasks(conn, prospect.prospect_id)
            if t.kind == TaskKind.READ and t.state == "done"
        }
        self._reconsider(conn, ctx, prospect)
        prospect = self._get(conn, prospect.prospect_id)
        for row in self._memory.conversation(conn, contact.contact_id):
            event = repo.get_event(conn, ctx.session_id, row.source_ref)
            if row.said_in == ctx.session_id and event and event.event_id not in read:
                source = TraceContext(event.trace_id, ctx.session_id, event.event_id)
                self._read(conn, source, prospect, f"read:{_at(source)}:cleared:{ctx.trace_id}")

    def contact_opted_out(
        self, conn: sqlite3.Connection, ctx: TraceContext, contact: Contact
    ) -> None:
        self._halt(conn, ctx, contact, "opted out")
        for prospect in workflow.prospects_of_contact(conn, contact.contact_id):
            if prospect.state != State.OPTED_OUT:
                self._move(conn, ctx, prospect, State.OPTED_OUT, "opted out")

    def _halt(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        contact: Contact,
        reason: str,
        *,
        only: tuple[str, ...] = (*MESSAGES, CALL),
    ) -> None:
        for prospect in workflow.prospects_of_contact(conn, contact.contact_id):
            workflow.cancel_tasks(conn, prospect.prospect_id, reason, self._now())
            self._scheduler.cancel_for(conn, ctx, prospect.prospect_id, reason, only=only)

    # ------------------------------------------------------------ what agents answered

    def apply(self, conn: sqlite3.Connection, task: Task, result: Json) -> Submission | None:
        """Carry out an accepted answer. Helper tasks have no effect of their own.

        Returns the action it proposed, if any, with the decision of the policy engine."""
        handler = self._apply.get(TaskKind(task.kind))
        if handler is None or task.parent_task_id is not None:
            return None
        ctx, prospect = self._board.ctx(task), self._get(conn, task.prospect_id)
        return handler(conn, ctx, task, prospect, result)

    def proposes_action(self, conn: sqlite3.Connection, task: Task) -> bool:
        """Will this stored answer ask for something that reaches a person or places an order?"""
        if task.parent_task_id is not None:
            return False
        if task.kind == TaskKind.READ:
            intents = set(json.loads(task.output_json or "{}").get("intents", ()))
            return _agrees(intents) and self._get(conn, task.prospect_id).offer == "pilot"
        return task.kind == TaskKind.COMPOSE

    def _after_read(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        task: Task,
        prospect: Prospect,
        result: Json,
    ) -> Submission | None:
        intents = set(result["intents"])
        late = self._is_late(conn, task, prospect)
        if "decline" in intents and not late:
            self._withdraw_orders(conn, prospect, SUPERSEDED)  # for good, not to be asked again
        # Since this message came, nobody could approve these any more. Now they are taken back.
        self._outbox.withdraw_overtaken(conn, prospect.contact_id)
        # Code has looked at every message already, so this only adds what an agent noticed itself.
        if "manipulation" in intents and not operations.message_was_flagged(
            conn, task.session_id, task.event_id
        ):
            self._escalate(conn, ctx, prospect, "a message tried to instruct the operator")
        if "wants_call" in intents and "decline" not in intents:
            self._note_call_day(conn, ctx, task, prospect, late=late)
        if late:
            if decisions := sorted(intents & _DECISIONS):
                reason = f"a message arrived late, after newer ones: {', '.join(decisions)}"
                self._escalate(conn, ctx, prospect, reason)
            if prospect.offer != "none" or prospect.state in _NOT_REOPENED_BY_OLD_NEWS:
                self._keep_going(conn, ctx, prospect, result)
                return None
            intents -= _DECISIONS
        # Work that was based on the older conversation is out of date now.
        self._drop_unfinished(conn, prospect)
        for item in workflow.waiting_messages(conn, prospect.prospect_id):
            self._outbox.withdraw(conn, item.outbox_id, SUPERSEDED)
        if "discount" in intents:
            self._escalate(conn, ctx, prospect, "asked for a discount: only you can offer one")
        known = json.loads(prospect.open_questions_json)
        questions = known + [q for q in result["questions"] if q not in known]
        self._update(
            conn,
            prospect,
            open_questions_json=canonical_json(questions),
            wants_call=int(prospect.wants_call or "wants_call" in intents),
        )
        prospect = self._move(conn, ctx, prospect, State.ENGAGED, "the prospect wrote")
        if "wants_call" in intents and prospect.offer != "none":
            self._hand_over_call(conn, prospect)

        agrees = _agrees(intents)
        if "decline" in intents:
            self._withdraw_orders(conn, prospect, SUPERSEDED)
            self._scheduler.cancel_for(conn, ctx, prospect.prospect_id, "declined")
            self._move(conn, ctx, prospect, State.LOST, "the prospect declined")
        elif "later" in intents:
            days = result["contact_after_days"]
            self._scheduler.add(
                conn,
                ctx,
                prospect.prospect_id,
                kind="requested",
                after_days=days,
                dedup_key=f"requested:{_at(ctx)}",
                reason=f"asked to be contacted after {days} days",
            )
            self._move(conn, ctx, prospect, State.FOLLOW_UP_PENDING, "asked for a later contact")
        elif agrees and prospect.offer == "pilot":
            return self._submit_order(conn, ctx, prospect)
        elif agrees and self._offer_that_left(conn, prospect) == "pilot":
            # Do not offer it again. Once the owner has settled the delivery, the sale goes on.
            reason = "accepted an offer whose delivery is not confirmed"
            self._escalate(conn, ctx, prospect, reason)
        elif prospect.offer == "solution" and (agrees or "wants_pilot" in intents):
            self._propose_pilot(conn, ctx, prospect)
        elif prospect.offer == "none":
            self._qualify(conn, ctx, prospect)
        elif qualification_result(prospect) != Qualification.QUALIFIED:
            # An offer was on its way when the person took back what it rests on.
            self._update(conn, prospect, offer="none")
            self._qualify(conn, ctx, prospect)
        elif questions or intents & {"discount", "wants_call"}:
            self._compose(conn, ctx, prospect, Purpose.ANSWER)
            if "discount" not in intents:
                return self._order_again(conn, ctx, prospect)
        elif again := self._order_again(conn, ctx, prospect):
            return again
        else:
            self._rest(conn, ctx, prospect, f"rest:{_at(ctx)}")
        return None

    @staticmethod
    def _overtaken(
        conn: sqlite3.Connection, prospect: Prospect, *, orders: bool
    ) -> list[ProspectAction]:
        """What was taken back only because they wrote again, and have not declined since."""
        declined = {
            task.event_id
            for task in workflow.list_tasks(conn, prospect.prospect_id)
            if task.kind == TaskKind.READ
            and "decline" in json.loads(task.output_json or "{}").get("intents", [])
        }
        contact = repo.get_contact(conn, prospect.contact_id)
        messages = repo.contact_messages(conn, contact.address_hash) if contact else []
        last_no = max((m.seq for m in messages if m.event_id in declined), default=0)
        return [
            action
            for action in workflow.actions_of(conn, prospect.prospect_id)
            if (action.purpose == ORDER) is orders
            and (item := repo.get_outbox(conn, action.outbox_id)) is not None
            and item.state == "cancelled"
            and item.last_reason == OVERTAKEN
            and (approval := repo.approval_for(conn, "outbox", item.outbox_id)) is not None
            and approval.through_seq >= last_no
        ]

    def _order_again(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect
    ) -> Submission | None:
        """They had accepted, and wrote something else before the owner decided. The acceptance
        stands, so the owner is asked again, now with the new message."""
        if prospect.offer != "pilot" or not self._overtaken(conn, prospect, orders=True):
            return None
        if self._order_under_way(conn, prospect):
            return None
        return self._submit_order(conn, ctx, prospect)

    def _is_late(self, conn: sqlite3.Connection, task: Task, prospect: Prospect) -> bool:
        """Did we already read something that this person said after this message?"""
        said = [m for m in self._said(conn, prospect) if m.said_in == task.session_id]
        read = {
            t.event_id
            for t in workflow.list_tasks(conn, prospect.prospect_id)
            if t.kind == TaskKind.READ and t.state == "done" and t.task_id != task.task_id
        }
        return evidence.is_late(said, task.event_id or "", {e for e in read if e})

    def _keep_going(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect, result: Json
    ) -> None:
        """Old news changes nothing about newer agreements. Its questions still get an answer."""
        known = json.loads(prospect.open_questions_json)
        new = [q for q in result["questions"] if q not in known]
        self._update(conn, prospect, open_questions_json=canonical_json(known + new))
        if self._order_again(conn, ctx, prospect):
            return
        actions = workflow.actions_of(conn, prospect.prospect_id)
        lost = self._overtaken(conn, prospect, orders=False)
        if lost and lost[-1].outbox_id == actions[-1].outbox_id:
            # The owner has to see this message too, so the same mail is written and shown again.
            purpose, details = Purpose(lost[-1].purpose), json.loads(lost[-1].details_json)
            key = f"rewrite:{lost[-1].outbox_id}"
            self._compose(conn, ctx, prospect, purpose, topics=details["topics"], key=key)
            return
        if prospect.state in _WAITING_FOR_REPLY:
            if new:
                self._compose(conn, ctx, prospect, Purpose.ANSWER)
            else:
                self._rest(conn, ctx, prospect, f"rest:{_at(ctx)}")
        elif new:
            # No reply is planned that could still take them up.
            reason = f"a late message asks {len(new)} question(s), and the sale is {prospect.state}"
            self._escalate(conn, ctx, prospect, reason)
        else:
            reason = "a late message without a question changes nothing"
            self._trace(
                conn, ctx, "message.no_reply_needed", prospect.state, reason, prospect.prospect_id
            )

    def reopen(self, conn: sqlite3.Connection, task: Task) -> bool:
        """A message was read and led to nothing. Read it once more, then ask the owner."""
        ctx, prospect = self._board.ctx(task), self._get(conn, task.prospect_id)
        if task.dedup_key.endswith(REOPENED):
            reason = "a message was read twice and led to nothing: please answer it yourself"
            self._escalate(conn, ctx, prospect, reason)
            return False
        reason = "read, but no reply, open work or reason followed"
        self._trace(conn, ctx, "message.reopened", "pending", reason, prospect.prospect_id)
        self._read(conn, ctx, prospect, f"read:{_at(ctx)}{REOPENED}")
        return True

    def _qualify(self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect) -> None:
        asked = json.loads(prospect.asked_json)
        self._add(
            conn, ctx, prospect, TaskKind.QUALIFY, {"asked": sorted(set(asked))},
            f"qualify:{_at(ctx)}",
        )  # fmt: skip

    def _after_qualify(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        task: Task,
        prospect: Prospect,
        result: Json,
    ) -> None:
        self._update(conn, prospect, qualification_json=canonical_json(result))
        prospect = self._get(conn, prospect.prospect_id)
        # The agent's own reasons stay in the record: they can quote the prospect, and traces
        # and transitions cannot be erased.
        reason = f"the qualification record says {result['result']}"
        self._trace(conn, ctx, "prospect.assessed", result["result"], reason, prospect.prospect_id)
        unclear = evidence.unclear(self._said(conn, prospect))
        if unclear:
            what = ", ".join(unclear)
            why = "the newest statements contradict each other or are in doubt"
            self._trace(conn, ctx, "evidence.unclear", what, why, prospect.prospect_id)
            if not self._will_ask(prospect, result, unclear):
                self._escalate(conn, ctx, prospect, f"still unclear: {what}")
        match Qualification(result["result"]):
            case Qualification.QUALIFIED:
                self._move(conn, ctx, prospect, State.QUALIFIED, reason)
                self._add(conn, ctx, prospect, TaskKind.SOLVE, {}, f"solve:{task.task_id}")
            case Qualification.NEEDS_MORE_INFORMATION:
                asked = json.loads(prospect.asked_json)
                topics = [t for t in result["missing"] if asked.count(t) < MAX_TIMES_ASKED]
                if topics:
                    self._compose(conn, ctx, prospect, Purpose.ASK, topics=topics)
                else:
                    self._compose(conn, ctx, prospect, Purpose.NURTURE)
            case Qualification.NURTURE:
                self._compose(conn, ctx, prospect, Purpose.NURTURE)
            case Qualification.NOT_QUALIFIED | Qualification.DISQUALIFIED:
                self._compose(conn, ctx, prospect, Purpose.DECLINE)

    @staticmethod
    def _will_ask(prospect: Prospect, result: Json, unclear: list[str]) -> bool:
        if result["result"] != Qualification.NEEDS_MORE_INFORMATION:
            return False
        asked = json.loads(prospect.asked_json)
        topics = {"urgency" if t == "buying_intent" else t for t in unclear}
        return all(t in result["missing"] and asked.count(t) < MAX_TIMES_ASKED for t in topics)

    def _after_solve(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        task: Task,
        prospect: Prospect,
        result: Json,
    ) -> None:
        self._update(
            conn,
            prospect,
            solution_json=canonical_json(result),
            product_id=result["product_id"],
        )
        prospect = self._get(conn, prospect.prospect_id)
        self._trace(
            conn,
            ctx,
            "solution.recommended",
            result["product_id"] or "none",
            "fits" if result["fits"] else "does not fit",
            prospect.prospect_id,
        )
        if not result["fits"]:
            self._compose(conn, ctx, prospect, Purpose.DECLINE)
            return
        if self._ever_asked_for_a_call(conn, prospect):
            self._hand_over_call(conn, prospect)
        chance, basis = forecast.chance_of_winning(conn, result["product_id"])
        if operations.insert_forecast(
            conn, prospect.prospect_id, result["product_id"], chance, basis, self._now()
        ):
            self._trace(conn, ctx, "forecast.made", f"{chance:.2f}", basis, prospect.prospect_id)
        self._compose(conn, ctx, prospect, Purpose.PROPOSE)

    def _compose(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect: Prospect,
        purpose: Purpose,
        *,
        topics: list[str] | None = None,
        key: str | None = None,
    ) -> None:
        prospect = self._get(conn, prospect.prospect_id)
        task_input = {
            "purpose": purpose.value,
            "topics": topics or [],
            "questions": json.loads(prospect.open_questions_json),
            "product_id": prospect.product_id,
            "first_contact": not self._has_written(conn, prospect),
            "call_requested": bool(prospect.wants_call),
        }
        name = key or f"compose:{purpose}:{_at(ctx)}"
        self._add(conn, ctx, prospect, TaskKind.COMPOSE, task_input, name)

    def _after_compose(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        task: Task,
        prospect: Prospect,
        result: Json,
    ) -> Submission | None:
        wanted = json.loads(task.input_json or "{}")
        parts = tuple(Part(PartType(p["type"]), p["ref"], p["text"]) for p in result["parts"])
        request = OutboundRequest(
            ActionKind.SEND_MESSAGE, prospect.contact_id, f"task:{task.task_id}", parts
        )
        details = {
            "topics": wanted["topics"],
            "questions": wanted["questions"],
            "passed_on": result["passed_on"],
            "call_noted": wanted["call_requested"],
        }
        if wanted["purpose"] == Purpose.PILOT:
            details["terms"] = self._terms(conn, prospect)
        return self._submit(conn, ctx, prospect, request, wanted["purpose"], details, task.agent)

    def _submit(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect: Prospect,
        request: OutboundRequest,
        purpose: str,
        details: Json,
        requested_by: str,
    ) -> Submission:
        submission = self._outbox.submit(conn, ctx, request, requested_by)
        workflow.insert_action(
            conn,
            outbox_id=submission.outbox_id,
            prospect_id=prospect.prospect_id,
            purpose=purpose,
            details_json=canonical_json(details),
        )
        if submission.state == "pending":
            self._move(conn, ctx, prospect, State.AWAITING_APPROVAL, f"{purpose} needs the owner")
        return submission

    @staticmethod
    def _ever_asked_for_a_call(conn: sqlite3.Connection, prospect: Prospect) -> bool:
        """`wants_call` only says that a reply still has to mention it."""
        return any(
            "wants_call" in json.loads(t.output_json)["intents"]
            for t in workflow.list_tasks(conn, prospect.prospect_id)
            if t.kind == TaskKind.READ and t.state == "done" and t.output_json
        )

    def _note_call_day(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        task: Task,
        prospect: Prospect,
        *,
        late: bool,
    ) -> None:
        """Keep the day of a call that this message asks for, whatever else happens to the sale.

        Code reads the day, not the agent, so no agent can invent one. A newer day replaces an
        older one. Without a clear day the owner still hears of the wish, only without a date.
        """
        message = next(
            (m for m in reversed(self._said(conn, prospect))
             if m.id == task.event_id and m.said_in == task.session_id), None,
        )  # fmt: skip
        if message is None or message.at is None:
            return
        day = say.call_day(message.text, datetime.fromisoformat(message.at).date())
        if day is None or (late and self._call_day(conn, prospect)):
            return
        self._scheduler.cancel_for(
            conn, ctx, prospect.prospect_id, "a newer day was asked for", only=(CALL,)
        )
        self._scheduler.add_at(
            conn,
            ctx,
            prospect.prospect_id,
            kind=CALL,
            due=datetime.combine(day, time(), UTC),
            dedup_key=f"call:{prospect.prospect_id}:{_at(ctx)}",
            reason="asked for a call on this day",
        )

    @staticmethod
    def _call_day(conn: sqlite3.Connection, prospect: Prospect) -> str | None:
        return next(
            (
                s.due_at[:10]
                for s in workflow.list_schedule(conn, prospect.prospect_id)
                if s.kind == CALL and s.state == "scheduled"
            ),
            None,
        )

    def _call_is_due(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect, item: Scheduled
    ) -> None:
        """The day has come. Only the owner hears of it: nothing goes to the person."""
        missed = self._scheduler.is_missed(item)
        state, reason = ("missed", "far too late") if missed else ("done", "due")
        if not self._scheduler.finish(conn, ctx, item, state, reason):
            return
        when = "was missed: it was wanted on" if missed else "is due: it was wanted on"
        contact = repo.get_contact(conn, prospect.contact_id)
        held = contact is not None and repo.is_on_hold(conn, contact.address_hash)
        hold = ", read the held message first" if held else ""
        repo.insert_notification(
            conn,
            kind=f"call.{'missed' if missed else 'due'}",
            subject_id=prospect.prospect_id,
            message=(
                f"a call {when} {item.due_at[:10]} "
                f"(nothing is booked, sale: {prospect.state}{hold})"
            ),
            at=self._now(),
        )

    def _hand_over_call(self, conn: sqlite3.Connection, prospect: Prospect) -> None:
        day = self._call_day(conn, prospect)
        when = f" on {day}" if day else ""
        repo.insert_notification(
            conn,
            kind="call.requested",
            subject_id=prospect.prospect_id,
            message=f"a qualified prospect asked for a call{when} (simulated: nothing is booked)",
            at=self._now(),
        )

    # ------------------------------------------------------------ pilots and orders

    def _pilot_price(self, conn: sqlite3.Connection, prospect: Prospect) -> str | None:
        catalog: Catalog = self._registry.catalog(conn)
        return usable_price(catalog, prospect.product_id or "", self._now()[:10])

    def _terms(self, conn: sqlite3.Connection, prospect: Prospect) -> str:
        """What a pilot offer promises: the product as described, at this price."""
        catalog = self._registry.catalog(conn)
        product = catalog.get("product", prospect.product_id or "") or {}
        price = catalog.get("price", self._pilot_price(conn, prospect) or "") or {}
        return sha256_json(
            [
                [price.get(k) for k in ("amount", "currency", "unit")],
                [product.get(k) for k in ("name", "description", "deliverables", "limitations")],
            ]
        )

    def _propose_pilot(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect
    ) -> None:
        if self._pilot_price(conn, prospect):
            self._compose(conn, ctx, prospect, Purpose.PILOT)
            return
        self._escalate(conn, ctx, prospect, "wants a pilot, but no pilot price is approved")
        question = {"quote": "pilot price", "kind": "price"}
        self._update(conn, prospect, open_questions_json=canonical_json([question]))
        self._compose(conn, ctx, prospect, Purpose.ANSWER)

    def _submit_order(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect
    ) -> Submission | None:
        """An acceptance answers one delivered pilot proposal, so it can order it only once."""
        accepted = [
            a
            for a in workflow.actions_of(conn, prospect.prospect_id)
            if a.purpose == Purpose.PILOT and a.settled
        ]
        price = self._pilot_price(conn, prospect)
        if not accepted or price is None:
            self._escalate(conn, ctx, prospect, "accepted a pilot whose terms are not valid now")
            return None
        # The order cites the price by id. If the amount changed, it would order something else
        # than what was offered, and honouring the old price is not for us to decide.
        if json.loads(accepted[-1].details_json).get("terms") != self._terms(conn, prospect):
            reason = "accepted a pilot, but its terms changed after the offer was sent"
            self._escalate(conn, ctx, prospect, reason)
            return None
        # An order that was taken back unread is certainly not placed, so asking again is safe.
        tries = len(self._overtaken(conn, prospect, orders=True))
        intent = f"order:{accepted[-1].outbox_id}" + (f":{tries}" if tries else "")
        request = OutboundRequest(
            ActionKind.PILOT_ORDER,
            prospect.contact_id,
            intent,
            (Part.price(price),),
            prospect.product_id or "",
        )
        submission = self._submit(conn, ctx, prospect, request, ORDER, {}, "orchestrator")
        over = submission.state in ("cancelled", "failed")
        if submission.duplicate and (over or submission.other_content):
            # The first answer to this acceptance stands. Only the owner can offer it again.
            reason = "accepted a pilot again, but its first order is over or was different"
            self._escalate(conn, ctx, prospect, reason)
        return submission

    def _withdraw_orders(self, conn: sqlite3.Connection, prospect: Prospect, reason: str) -> None:
        for action in workflow.actions_of(conn, prospect.prospect_id):
            if action.purpose == ORDER and not action.settled:
                self._outbox.withdraw(conn, action.outbox_id, reason)

    # ------------------------------------------------------------ what the outbox did

    @staticmethod
    def can_settle(conn: sqlite3.Connection, action: ProspectAction) -> bool:
        item = repo.get_outbox(conn, action.outbox_id)
        return item is not None and item.state in ("sent", "failed", "cancelled")

    def settle(self, conn: sqlite3.Connection, action: ProspectAction) -> bool:
        """Follow the recorded outcome of an action. False while there is none yet."""
        item = repo.get_outbox(conn, action.outbox_id)
        if item is None or not self.can_settle(conn, action):
            return False
        if not workflow.settle_action(conn, action.outbox_id):
            return False
        ctx = TraceContext(item.trace_id, item.session_id, item.event_id)
        prospect = self._get(conn, action.prospect_id)
        if item.state == "sent":
            self._after_delivery(conn, ctx, prospect, action, item)
        elif item.last_reason == CORRECTED and action.purpose != ORDER:
            topics = json.loads(action.details_json)["topics"]
            key = f"rewrite:{action.outbox_id}"
            self._compose(conn, ctx, prospect, Purpose(action.purpose), topics=topics, key=key)
        elif item.last_reason not in _EXPECTED_CANCELS:
            reason = f"{action.purpose} did not go out: {item.last_reason}"
            self._escalate(conn, ctx, prospect, reason)
            self._try_move(conn, ctx, prospect, State.ENGAGED, reason)
        return True

    def _after_delivery(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect: Prospect,
        action: ProspectAction,
        item: OutboxItem,
    ) -> None:
        if action.purpose == ORDER:
            self._try_move(
                conn, ctx, prospect, State.WON, "the simulated order was placed", order_placed=True
            )
            self._scheduler.cancel_for(conn, ctx, prospect.prospect_id, "won", only=MESSAGES)
            return
        details = json.loads(action.details_json)
        changes: dict[str, Any] = {
            "asked_json": canonical_json(json.loads(prospect.asked_json) + details["topics"]),
            "open_questions_json": canonical_json(
                [
                    q
                    for q in json.loads(prospect.open_questions_json)
                    if q not in details["questions"]
                ]
            ),
        }
        if details["call_noted"]:
            changes["wants_call"] = 0
        if action.purpose == Purpose.PROPOSE:
            changes["offer"] = "solution"
        elif action.purpose == Purpose.PILOT:
            changes["offer"] = "pilot"
        elif action.purpose == Purpose.FOLLOW_UP:
            changes["follow_ups"] = prospect.follow_ups + 1
        self._update(conn, prospect, **changes)
        prospect = self._get(conn, prospect.prospect_id)
        if details["passed_on"]:
            count = len(details["passed_on"])
            self._escalate(conn, ctx, prospect, f"{count} question(s) have no approved answer")
        if action.purpose == Purpose.DECLINE:
            self._try_move(conn, ctx, prospect, State.LOST, "no fit")
        elif action.purpose == Purpose.NURTURE:
            self._try_move(conn, ctx, prospect, State.NURTURE, "too early")
        else:
            self._rest(conn, ctx, prospect, f"silence:{item.outbox_id}")

    def _rest(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect, key: str
    ) -> None:
        """Nothing to do until the prospect answers, or stays silent too long."""
        if prospect.offer == "pilot":
            target = State.PILOT_PROPOSED
        elif prospect.offer == "solution":
            target = State.SOLUTION_PROPOSED
        elif self._has_written(conn, prospect):
            target = State.QUALIFICATION_PENDING
        else:
            target = State.CONTACTED
        if self._try_move(conn, ctx, prospect, target, "waiting for an answer"):
            self._scheduler.add(
                conn,
                ctx,
                prospect.prospect_id,
                kind="silence",
                after_days=SILENCE_DAYS,
                dedup_key=key,
                reason="no answer yet",
            )

    # ------------------------------------------------------------ what the schedule brings

    def follow_up(self, conn: sqlite3.Connection, item: Scheduled) -> None:
        """Take one due entry. The entry and the work it causes are stored together."""
        prospect = self._get(conn, item.prospect_id)
        ctx = TraceContext(follow_up_trace(item.schedule_id), prospect.session_id)
        contact = repo.get_contact(conn, prospect.contact_id)
        if contact is None or repo.is_opted_out(conn, contact.address_hash):
            self._scheduler.finish(conn, ctx, item, "cancelled", "opted out")
            return
        if item.kind == CALL:
            self._call_is_due(conn, ctx, prospect, item)
            return
        if repo.is_on_hold(conn, contact.address_hash):
            self._scheduler.finish(conn, ctx, item, "cancelled", "contact on hold")
            return
        if self._scheduler.is_missed(item):
            self._scheduler.finish(conn, ctx, item, "missed", "far too late to send")
            self._escalate(conn, ctx, prospect, "a follow-up was missed while the operator was off")
            return
        waiting = _WAITING_FOR_REPLY if item.kind == "silence" else {State.FOLLOW_UP_PENDING}
        if prospect.state not in waiting:
            self._scheduler.finish(conn, ctx, item, "cancelled", f"now {prospect.state}")
            return
        if not self._scheduler.finish(conn, ctx, item, "done", "due"):
            return
        if item.kind == "silence" and prospect.follow_ups >= MAX_FOLLOW_UPS:
            self._move(conn, ctx, prospect, State.NURTURE, "no response")
            return
        self._compose(conn, ctx, prospect, Purpose.FOLLOW_UP, key=f"follow-up:{item.schedule_id}")

    # ------------------------------------------------------------ helpers

    def task_failed(self, conn: sqlite3.Connection, task: Task, error: str) -> None:
        prospect = self._get(conn, task.prospect_id)
        reason = f"the {task.agent} agent could not {task.kind}: {error}"
        failed = worklog.note_failure(conn, self._memory, task.kind, error, task.task_id)
        if failed >= worklog.TELL_OWNER_AT:
            operations.notify_once(
                conn,
                kind="attention.repeated_failure",
                subject_id=f"{task.kind}:{failed // worklog.TELL_OWNER_AT}",
                message=f"{failed} {task.kind} tasks have failed for good",
                at=self._now(),
            )
        self._escalate(conn, self._board.ctx(task), prospect, reason)

    def _add(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect: Prospect,
        kind: TaskKind,
        task_input: Json,
        key: str,
    ) -> None:
        if runs.is_closed(conn, ctx.session_id):
            return  # what a person wrote is kept, but nobody answers it any more
        try:
            self._board.add(
                conn,
                ctx,
                prospect.prospect_id,
                kind,
                task_input,
                dedup_key=f"{prospect.prospect_id}:{key}",
            )
        except TaskLimitError as exc:
            self._escalate(conn, ctx, prospect, str(exc))

    def _move(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect: Prospect,
        target: State,
        reason: str,
        *,
        order_placed: bool = False,
    ) -> Prospect:
        current = self._get(conn, prospect.prospect_id)
        if current.state == target:
            return current
        problem = refusal(current, target, order_placed=order_placed)
        if problem:
            raise TransitionError(problem)
        self._update(conn, current, state=target.value, outcome_reason=reason)
        workflow.insert_transition(
            conn,
            prospect_id=current.prospect_id,
            from_state=current.state,
            to_state=target,
            reason=reason,
            trace_id=ctx.trace_id,
            at=self._now(),
        )
        self._trace(conn, ctx, "prospect.moved", target, reason, current.prospect_id)
        if target in forecast.OUTCOMES:
            won = target == State.WON
            if operations.score_forecast(conn, current.prospect_id, won=won, at=self._now()):
                self._trace(
                    conn, ctx, "forecast.scored", "won" if won else "not won",
                    "compared with the forecast made before the proposal", current.prospect_id,
                )  # fmt: skip
        return self._get(conn, current.prospect_id)

    def _try_move(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        prospect: Prospect,
        target: State,
        reason: str,
        *,
        order_placed: bool = False,
    ) -> bool:
        """For late news: the prospect may have moved on while an action was under way."""
        try:
            self._move(conn, ctx, prospect, target, reason, order_placed=order_placed)
        except TransitionError as exc:
            self._trace(conn, ctx, "prospect.kept", "refused", str(exc), prospect.prospect_id)
            return False
        return True

    def _escalate(
        self, conn: sqlite3.Connection, ctx: TraceContext, prospect: Prospect, reason: str
    ) -> None:
        repo.insert_notification(
            conn,
            kind="escalation",
            subject_id=prospect.prospect_id,
            message=reason,
            at=self._now(),
        )
        self._trace(conn, ctx, "human.escalated", "waiting", reason, prospect.prospect_id)

    def _has_written(self, conn: sqlite3.Connection, prospect: Prospect) -> bool:
        tasks = workflow.list_tasks(conn, prospect.prospect_id)
        return any(t.kind == TaskKind.READ for t in tasks)

    def _update(
        self, conn: sqlite3.Connection, prospect: Prospect, **values: str | int | None
    ) -> None:
        workflow.update_prospect(conn, prospect.prospect_id, self._now(), **values)

    def _get(self, conn: sqlite3.Connection, prospect_id: str) -> Prospect:
        prospect = workflow.get_prospect(conn, prospect_id)
        if prospect is None:
            raise LookupError(f"unknown prospect {prospect_id}")
        return prospect

    def _trace(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        action: str,
        result: str,
        reason: str,
        prospect_id: str,
    ) -> None:
        self._tracer.record(conn, ctx, "workflow", action, result, reason, prospect_id=prospect_id)

    def _now(self) -> str:
        return iso(self._clock.now())


def _at(ctx: TraceContext) -> str:
    """Names the trigger, so that the same trigger can never cause the same work twice."""
    return ctx.event_id or ctx.trace_id


def follow_up_trace(schedule_id: str) -> str:
    """The same entry always gives the same trace, so a second try goes on with the same thread."""
    return f"trc_{sha256_text(schedule_id)[:32]}"


def _agrees(intents: set[str]) -> bool:
    """Agreement with a condition attached is not agreement."""
    return "accept" in intents and not intents & {"discount", "decline", "later"}
