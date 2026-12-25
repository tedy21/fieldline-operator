"""Task kinds, their input and output schemas, and the envelope around every answer."""

import json
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from fieldline_operator.agents.evidence import Message
from fieldline_operator.agents.retry import problem_before
from fieldline_operator.context.assembler import Assembled, SuppliedItem
from fieldline_operator.persistence.workflow import Task

Json = dict[str, Any]


class Agent(StrEnum):
    ORCHESTRATOR = "orchestrator"
    QUALIFICATION = "qualification"
    PRODUCT = "product"
    CONVERSATION = "conversation"


class TaskKind(StrEnum):
    READ = "read"
    COMPOSE = "compose"
    QUALIFY = "qualify"
    SUMMARISE_NEED = "summarise_need"
    ASSESS = "assess"
    SOLVE = "solve"


class Qualification(StrEnum):
    QUALIFIED = "QUALIFIED"
    NOT_QUALIFIED = "NOT_QUALIFIED"
    NEEDS_MORE_INFORMATION = "NEEDS_MORE_INFORMATION"
    NURTURE = "NURTURE"
    DISQUALIFIED = "DISQUALIFIED"


class Purpose(StrEnum):
    ASK = "ask"
    PROPOSE = "propose"
    PILOT = "pilot"
    ANSWER = "answer"
    FOLLOW_UP = "follow_up"
    NURTURE = "nurture"
    DECLINE = "decline"


AGENT_OF: dict[TaskKind, Agent] = {
    TaskKind.READ: Agent.CONVERSATION,
    TaskKind.COMPOSE: Agent.CONVERSATION,
    TaskKind.QUALIFY: Agent.QUALIFICATION,
    TaskKind.SUMMARISE_NEED: Agent.QUALIFICATION,
    TaskKind.ASSESS: Agent.PRODUCT,
    TaskKind.SOLVE: Agent.PRODUCT,
}
# What one agent may ask of another, and the task that answers it.
CAPABILITIES: dict[str, TaskKind] = {
    "technical_assessment": TaskKind.ASSESS,
    "need_summary": TaskKind.SUMMARISE_NEED,
}
TOPICS = ("problem", "requirements", "budget", "authority", "urgency")
MAX_REQUESTS = 3

INTENTS = (
    "interested",
    "question",
    "discount",
    "accept",
    "wants_pilot",
    "wants_call",
    "decline",
    "later",
    "manipulation",
)
QUESTION_KINDS = ("technical", "price", "discount", "evidence", "comparison", "other")


def _object(properties: Json) -> Json:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _list(items: Json, most: int = 30) -> Json:
    return {"type": "array", "items": items, "maxItems": most}


_TEXT: Json = {"type": "string", "minLength": 1, "maxLength": 2000}
_ID: Json = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$"}
_MAYBE_ID: Json = {**_ID, "type": ["string", "null"]}
_BOOL: Json = {"type": "boolean"}
_QUESTION = _object({"quote": _TEXT, "kind": {"enum": list(QUESTION_KINDS)}})

# One fact about a prospect: `quote` is the exact source text it rests on.
_FACT = _object(
    {
        "status": {"enum": ["fact", "assumption", "unknown"]},
        "value": {"type": ["string", "null"], "maxLength": 2000},
        "quote": {"type": ["string", "null"], "maxLength": 2000},
        "source": {"type": ["string", "null"], "maxLength": 300},
    }
)
FACT_FIELDS = (
    "business_type",
    "main_problem",
    "existing_workflow",
    "product_interest",
    "budget",
    "authority",
    "urgency",
    "buying_intent",
)

INPUTS: dict[TaskKind, Json] = {
    TaskKind.READ: _object({"event_id": _TEXT, "offer": {"enum": ["none", "solution", "pilot"]}}),
    TaskKind.QUALIFY: _object({"asked": _list({"enum": list(TOPICS)})}),
    TaskKind.SOLVE: _object({}),
    TaskKind.ASSESS: _object({"question": _TEXT}),
    TaskKind.SUMMARISE_NEED: _object({"question": _TEXT}),
    TaskKind.COMPOSE: _object(
        {
            "purpose": {"enum": [p.value for p in Purpose]},
            "topics": _list({"enum": list(TOPICS)}),
            "questions": _list(_QUESTION),
            "product_id": _MAYBE_ID,
            "first_contact": _BOOL,
            "call_requested": _BOOL,
        }
    ),
}

OUTPUTS: dict[TaskKind, Json] = {
    TaskKind.READ: _object(
        {
            "intents": {**_list({"enum": list(INTENTS)}), "uniqueItems": True},
            "contact_after_days": {"type": ["integer", "null"], "minimum": 1, "maximum": 365},
            "questions": _list(_QUESTION),
        }
    ),
    TaskKind.QUALIFY: _object(
        {
            **{name: _FACT for name in FACT_FIELDS},
            "technical_requirements": _list(_FACT),
            "missing": {**_list({"enum": list(TOPICS)}), "uniqueItems": True},
            "result": {"enum": [q.value for q in Qualification]},
            "confidence": {"enum": ["low", "medium", "high"]},
            "reasons": {**_list(_TEXT), "minItems": 1},
        }
    ),
    TaskKind.SUMMARISE_NEED: _object(
        {"known": _BOOL, "problem": {"type": ["string", "null"]}, "requirements": _list(_TEXT)}
    ),
    TaskKind.ASSESS: _object(
        {
            "verdict": {"enum": ["shown", "not_shown", "unknown"]},
            "claim_ids": _list(_ID),
            "limitations": _list(_TEXT),
        }
    ),
    TaskKind.SOLVE: _object(
        {
            "fits": _BOOL,
            "problem": {"type": ["string", "null"]},
            "product_id": _MAYBE_ID,
            "product_approval": {"enum": ["approved", "pending", "rejected", "not_applicable"]},
            "capabilities": _list(_TEXT),
            "claim_ids": _list(_ID),
            "evidence": _list(_TEXT),
            "deliverables": _list(_TEXT),
            "limitations": _list(_TEXT),
            "unresolved": _list(_TEXT),
            "claims_needing_approval": _list(_ID),
            "pricing_status": {"enum": ["approved", "not_set", "not_applicable"]},
            "reason": _TEXT,
        }
    ),
    TaskKind.COMPOSE: _object(
        {
            "parts": {
                **_list(
                    _object(
                        {
                            "type": {"enum": ["template", "claim", "product", "price", "text"]},
                            "ref": {"type": "string", "maxLength": 64},
                            "text": {"type": "string", "maxLength": 2000},
                        }
                    )
                ),
                "minItems": 1,
            },
            "answered": _list(_TEXT),
            "passed_on": _list(_TEXT),
        }
    ),
}

_REQUEST = _object(
    {"capability": {"type": "string", "maxLength": 64}, "question": _TEXT, "reason": _TEXT}
)


def envelope(kind: TaskKind) -> Json:
    """Either a finished result or a request for help, never both."""
    return {
        "oneOf": [
            _object({"status": {"const": "completed"}, "result": OUTPUTS[kind]}),
            _object(
                {
                    "status": {"const": "needs_help"},
                    "requests": {**_list(_REQUEST, MAX_REQUESTS), "minItems": 1},
                }
            ),
        ]
    }


@cache
def _validator(kind: TaskKind, direction: str) -> Draft202012Validator:
    return Draft202012Validator(INPUTS[kind] if direction == "input" else envelope(kind))


def schema_problem(kind: TaskKind, direction: str, value: Any) -> str | None:
    """Where and which rule, never the value: it may hold a prospect's words."""
    error = next(iter(_validator(kind, direction).iter_errors(value)), None)
    if error is None:
        return None
    if error.validator == "oneOf" and isinstance(value, dict):
        # Say what is wrong with the kind of answer it tried to be, so that a retry can mend it.
        tried = int(value.get("status") == "needs_help")
        error = next((e for e in error.context or () if e.schema_path[0] == tried), error)
    problem = f"{error.json_path} fails {error.validator}"
    if error.validator == "required":
        needed: Any = error.validator_value
        given: Any = error.instance
        problem += f": {', '.join(name for name in needed if name not in given)}"
    return problem


def completed(result: Json) -> Json:
    return {"status": "completed", "result": result}


def needs_help(*requests: Json) -> Json:
    return {"status": "needs_help", "requests": list(requests)}


@dataclass(frozen=True)
class Job:
    """Everything an agent gets to see for one attempt at one task."""

    task_id: str
    agent: Agent
    kind: TaskKind
    input: Json
    context: Assembled
    attempt: int
    session_id: str
    trace_id: str
    event_id: str | None
    # Why the last attempt was refused. It can quote an answer, so it is data, not an instruction.
    problem: str | None = None

    @property
    def messages(self) -> list[Message]:
        """What the person said, oldest first."""
        return [
            Message(i.id, i.content, i.item.at, i.item.said_in) for i in self.texts("conversation")
        ]

    @classmethod
    def of(cls, task: Task, context: Assembled) -> "Job":
        return cls(
            task_id=task.task_id,
            agent=Agent(task.agent),
            kind=TaskKind(task.kind),
            input=json.loads(task.input_json or "{}"),
            context=context,
            attempt=task.attempts,
            session_id=task.session_id,
            trace_id=task.trace_id,
            event_id=task.event_id,
            problem=problem_before(task),
        )

    def texts(self, recipe: str) -> tuple[SuppliedItem, ...]:
        return self.context.of(recipe)

    @property
    def help(self) -> list[Json]:
        """The answers and refusals to what this agent asked for earlier."""
        return [json.loads(i.content) for i in self.context.of("help")]

    @property
    def instructions(self) -> str:
        return self.context.of("instructions")[0].content


@dataclass(frozen=True)
class Answer:
    """`decided_by` is "rules" or "model:<id>", so nobody mistakes one for the other."""

    value: Any
    decided_by: str


class BrainError(Exception):
    """No usable answer this time. Trying again is safe."""


class UnusableAnswerError(BrainError):
    """The model answered, but not with something to work on. The text says why, in our words."""


class BrainStoppedError(BrainError):
    """The kill switch is on. The task must wait, not fail."""


class Brain(Protocol):
    def run(self, job: Job) -> Answer: ...
