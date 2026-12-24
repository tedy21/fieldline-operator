"""The prospect workflow as data. A move that is not listed here cannot happen."""

import json
from enum import StrEnum

from fieldline_operator.agents.model import Qualification
from fieldline_operator.persistence.workflow import Prospect


class State(StrEnum):
    NEW = "NEW"
    CONTACTED = "CONTACTED"
    ENGAGED = "ENGAGED"
    QUALIFICATION_PENDING = "QUALIFICATION_PENDING"
    QUALIFIED = "QUALIFIED"
    SOLUTION_PROPOSED = "SOLUTION_PROPOSED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    FOLLOW_UP_PENDING = "FOLLOW_UP_PENDING"
    PILOT_PROPOSED = "PILOT_PROPOSED"
    WON = "WON"
    LOST = "LOST"
    NURTURE = "NURTURE"
    OPTED_OUT = "OPTED_OUT"


S = State
_FINAL = {S.WON, S.OPTED_OUT}
_TALKING = {
    S.ENGAGED,
    S.CONTACTED,
    S.QUALIFICATION_PENDING,
    S.SOLUTION_PROPOSED,
    S.PILOT_PROPOSED,
}
# Target -> the states it can be reached from.
SOURCES: dict[State, set[State]] = {
    S.NEW: set(),
    S.CONTACTED: {S.NEW, S.AWAITING_APPROVAL, S.FOLLOW_UP_PENDING},
    S.ENGAGED: set(S) - _FINAL,  # a prospect may write at any time
    S.QUALIFICATION_PENDING: {S.NEW, S.ENGAGED, S.AWAITING_APPROVAL, S.FOLLOW_UP_PENDING},
    S.QUALIFIED: {S.NEW, S.ENGAGED},
    S.SOLUTION_PROPOSED: {S.QUALIFIED, S.ENGAGED, S.AWAITING_APPROVAL, S.FOLLOW_UP_PENDING},
    S.AWAITING_APPROVAL: {S.NEW, S.QUALIFIED, S.FOLLOW_UP_PENDING, *_TALKING},
    S.FOLLOW_UP_PENDING: {S.AWAITING_APPROVAL, *_TALKING},
    S.PILOT_PROPOSED: {S.ENGAGED, S.SOLUTION_PROPOSED, S.AWAITING_APPROVAL, S.FOLLOW_UP_PENDING},
    S.WON: {S.ENGAGED, S.PILOT_PROPOSED, S.AWAITING_APPROVAL, S.FOLLOW_UP_PENDING},
    S.LOST: set(S) - _FINAL,
    S.NURTURE: set(S) - _FINAL,
    S.OPTED_OUT: set(S),
}


class TransitionError(ValueError):
    """The workflow does not allow this move."""


def qualification_result(prospect: Prospect) -> str | None:
    record = json.loads(prospect.qualification_json or "{}")
    result = record.get("result")
    return str(result) if result else None


def refusal(prospect: Prospect, target: State, *, order_placed: bool = False) -> str | None:
    """Why this move is not allowed, or None. The guards read stored facts, not opinions."""
    if State(prospect.state) not in SOURCES[target]:
        return f"{prospect.state} cannot become {target}"
    qualified = qualification_result(prospect) == Qualification.QUALIFIED
    if target in (S.QUALIFIED, S.SOLUTION_PROPOSED, S.PILOT_PROPOSED, S.WON) and not qualified:
        return f"{target} needs a stored QUALIFIED record"
    if target is S.SOLUTION_PROPOSED and prospect.offer == "none":
        return "no proposal was delivered"
    if target is S.PILOT_PROPOSED and prospect.offer != "pilot":
        return "no pilot terms were delivered"
    if target is S.WON and not (prospect.offer == "pilot" and order_placed):
        return "a win needs delivered pilot terms and a placed order"
    return None
