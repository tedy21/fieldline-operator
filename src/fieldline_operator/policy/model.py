"""What can be asked of the policy engine, and what it answers."""

from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, Self

from fieldline_operator.registry.catalog import Decision

# Who has to read what a person wrote before an answer leaves. `every_reply`: the owner, always.
# `unclear_only`: the rules decide when to ask, so a refusal in unknown words gets another
# mail. It is there for simulations, and is refused for a world outside this machine.
EVERY_REPLY, UNCLEAR_ONLY = "every_reply", "unclear_only"


class ActionKind(StrEnum):
    SEND_MESSAGE = "message.send"
    PILOT_ORDER = "pilot.order"
    REGISTRY_CHANGE = "registry.change"
    PROCESS_OPT_OUT = "opt_out.process"
    MODEL_CALL = "model.call"


OUTBOUND = frozenset({ActionKind.SEND_MESSAGE, ActionKind.PILOT_ORDER})


class PartType(StrEnum):
    CLAIM = "claim"
    TEMPLATE = "template"
    PRICE = "price"
    DISCOUNT = "discount"
    TEXT = "text"
    PRODUCT = "product"


@dataclass(frozen=True)
class Part:
    """One piece of a message. Claims, templates, prices and products are cited by id and
    rendered from the registry at send time; only TEXT carries wording of its own. A product
    always brings its limitations with it."""

    type: PartType
    ref: str = ""
    text: str = ""
    percent: int = 0

    @classmethod
    def claim(cls, claim_id: str) -> Self:
        return cls(PartType.CLAIM, ref=claim_id)

    @classmethod
    def template(cls, template_id: str) -> Self:
        return cls(PartType.TEMPLATE, ref=template_id)

    @classmethod
    def price(cls, price_id: str) -> Self:
        return cls(PartType.PRICE, ref=price_id)

    @classmethod
    def product(cls, product_id: str) -> Self:
        return cls(PartType.PRODUCT, ref=product_id)

    @classmethod
    def discount(cls, price_id: str, percent: int) -> Self:
        return cls(PartType.DISCOUNT, ref=price_id, percent=percent)

    @classmethod
    def free_text(cls, text: str) -> Self:
        return cls(PartType.TEXT, text=text)


@dataclass(frozen=True)
class OutboundRequest:
    """A proposed outbound action. `intent` names the reason for it (for example
    `reply:evt-7`): the same intent can never produce two actions."""

    kind: ActionKind
    contact_id: str
    intent: str
    parts: tuple[Part, ...] = ()
    product_id: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Self:
        parts = tuple(Part(**{**p, "type": PartType(p["type"])}) for p in data["parts"])
        return cls(**{**data, "kind": ActionKind(data["kind"]), "parts": parts})


@dataclass(frozen=True)
class PolicyDecision:
    decision: Decision
    reason: str
    rule_id: str
    matched_rules: tuple[str, ...]
    required_approval: str | None
    trace_id: str
    policy_version: str

    @property
    def denied(self) -> bool:
        return self.decision is Decision.DENY

    @property
    def needs_approval(self) -> bool:
        return self.decision is Decision.REQUIRE_APPROVAL
