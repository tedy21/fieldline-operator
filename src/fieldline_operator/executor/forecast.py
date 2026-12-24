"""How likely is a proposal to become a pilot? Said before it is made, scored after the outcome.

The estimate is the win rate of earlier proposals for the same product, starting from one imagined
win and one imagined loss. So each scored outcome corrects the next forecast. It changes no action:
with this few outcomes, acting on it would be acting on noise.
"""

import sqlite3

from fieldline_operator.executor.states import State
from fieldline_operator.persistence import operations

OUTCOMES = frozenset({State.WON, State.LOST, State.NURTURE, State.OPTED_OUT})


def chance_of_winning(conn: sqlite3.Connection, product_id: str) -> tuple[float, str]:
    """(probability, what it rests on)."""
    known = [
        f
        for f in operations.list_forecasts(conn)
        if f.product_id == product_id and f.won is not None
    ]
    wins = sum(f.won or 0 for f in known)
    return (wins + 1) / (len(known) + 2), f"{wins} of {len(known)} earlier proposals were won"
