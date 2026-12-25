"""What the next attempt at a task does differently. The context has to be planned with it, so this
module knows nothing about contexts or agents."""

from fieldline_operator.context.tokens import ModelLimits
from fieldline_operator.persistence.workflow import Task

CUT_OFF = "the answer was cut off"  # the last answer reached its output limit
INTERRUPTED = "interrupted"
MORE_ROOM = 2  # times the usual output limit, after an answer that was cut off
MAX_PROBLEM_CHARS = 500


def problem_before(task: Task) -> str | None:
    """What the next attempt has to do better. An interruption was not the agent's mistake, and a
    new round of help starts counting anew."""
    if task.attempts <= 1 or not task.last_error or task.last_error == INTERRUPTED:
        return None
    return task.last_error[:MAX_PROBLEM_CHARS]


def output_limit(task: Task, usual: int, limits: ModelLimits, agent_input: int) -> int:
    """More after a cut-off answer, but never by taking room from what the agent has to read. The
    price of the larger answer is still up to the gateway and the provider's own limits."""
    more = usual * MORE_ROOM
    if problem_before(task) != CUT_OFF:
        return usual
    return more if limits.room(more, agent_input) == limits.room(usual, agent_input) else usual
