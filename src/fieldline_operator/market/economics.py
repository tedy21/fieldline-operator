"""Is a message that nobody asked for worth its price?

An answer to somebody who wrote to us is owed, and is no question of money. A first mail and a
public post are. They are decided here with what the world reports and nothing that we would have to
guess: no invented rate of success, no expected customer. The channels may cost, all together, what
they have earned so far and the price of one pilot. One sale pays for that; more is a loss.
"""

from dataclasses import dataclass
from enum import StrEnum

from fieldline_operator.market.playbook import dollars


class Choice(StrEnum):
    PROHIBITED = "prohibited"  # an opt-out, no consent, or a rule: no money changes that
    REFUSED = "refused"  # the owner said no
    ASK = "needs_approval"  # the owner has not said yes
    UNECONOMIC = "uneconomic"  # allowed, and not worth it
    JUSTIFIED = "justified"  # allowed, and worth it


@dataclass(frozen=True)
class Money:
    """What the world reports about our channels, and the price in force of one pilot. In cents."""

    spent: int
    earned: int
    sale: int

    @property
    def roi_bp(self) -> int | None:
        """In hundredths of a percent. Without any cost there is no return on it."""
        return (self.earned - self.spent) * 10_000 // self.spent if self.spent else None


@dataclass(frozen=True)
class Decision:
    choice: Choice
    reason: str


def decide(cost: int, money: Money | None, *, barred: str = "", answer: str = "") -> Decision:
    """`barred` says why this person or channel is out of the question. `answer` is the state of the
    owner's approval. What is forbidden or refused is never weighed against money."""
    if barred:
        return Decision(Choice.PROHIBITED, barred)
    if answer in ("rejected", "not_needed"):  # "I only decide exceptions" is no yes either
        return Decision(Choice.REFUSED, "the owner did not approve it")
    if answer != "approved":
        return Decision(Choice.ASK, "the owner has not approved it yet")
    if cost <= 0:
        return Decision(Choice.JUSTIFIED, "it costs nothing")
    if money is None:
        return Decision(Choice.UNECONOMIC, "nobody can say what the channels have cost so far")
    total, limit = money.spent + cost, money.earned + money.sale
    told = f"{dollars(total)} spent with this one, {dollars(limit)} earned or due from one sale"
    return Decision(Choice.JUSTIFIED if total <= limit else Choice.UNECONOMIC, told)
