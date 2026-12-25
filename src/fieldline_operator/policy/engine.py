"""The deterministic policy engine. It reads its facts itself and never trusts the caller:
the action kind, the opt-out state, the claims and the prices are all looked up here."""

import sqlite3

from fieldline_operator.common import Clock, iso
from fieldline_operator.observability.redaction import redact
from fieldline_operator.observability.tracing import TraceContext, Tracer
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.policy import content, display
from fieldline_operator.policy.kill_switch import KillSwitch
from fieldline_operator.policy.model import (
    EVERY_REPLY,
    OUTBOUND,
    ActionKind,
    OutboundRequest,
    Part,
    PartType,
    PolicyDecision,
)
from fieldline_operator.registry.catalog import Catalog, Check, Decision
from fieldline_operator.registry.service import RegistryService

Finding = tuple[Check, str]
MAX_DISCOUNT_PERCENT = 100
FALLBACK_RULE = "built-in"
REVIEW_RULE = "reply-review"  # a setting, not an entry of the registry


class PolicyEngine:
    def __init__(
        self, registry: RegistryService, kill: KillSwitch, tracer: Tracer, clock: Clock
    ) -> None:
        self._registry = registry
        self._kill = kill
        self._tracer = tracer
        self._clock = clock

    def decide_outbound(
        self, conn: sqlite3.Connection, ctx: TraceContext, request: OutboundRequest
    ) -> PolicyDecision:
        catalog = self._registry.catalog(conn)
        findings: list[Finding] = []
        if request.kind not in OUTBOUND:
            findings.append((Check.DEFAULT_DENY, f"{request.kind} is not an outbound action"))
        if self._kill.is_stopped(conn):
            findings.append((Check.KILL_SWITCH, "the operator is stopped"))
        findings += self._recipient(conn, catalog, request.contact_id)
        if request.kind is ActionKind.SEND_MESSAGE:
            findings += self._message(catalog, request.parts)
        elif request.kind is ActionKind.PILOT_ORDER:
            if catalog.get("product", request.product_id) is None:
                findings.append((Check.DEFAULT_DENY, "the order names no registered product"))
            findings.append((Check.PILOT_ORDER, "a pilot order needs the owner"))
            if request.parts:
                findings += self._message(catalog, request.parts)
        unread = self._unread(conn, request.contact_id)
        return self._conclude(conn, ctx, request.kind, catalog, findings, unread=unread)

    @staticmethod
    def _unread(conn: sqlite3.Connection, contact_id: str) -> bool:
        """Has this person written, in a mode in which the owner reads every reply?"""
        contact = repo.get_contact(conn, contact_id)
        return (
            contact is not None
            and repo.get_system_state(conn).reply_review == EVERY_REPLY
            and repo.last_message_seq(conn, contact.address_hash) > 0
        )

    def decide_internal(
        self, conn: sqlite3.Connection, ctx: TraceContext, kind: str
    ) -> PolicyDecision:
        """Actions that reach nobody outside: opt-outs, registry changes and model calls."""
        catalog = self._registry.catalog(conn)
        findings: list[Finding] = []
        budget_rule = catalog.rule(Check.MODEL_BUDGET)
        if kind == ActionKind.PROCESS_OPT_OUT:
            findings.append((Check.OPT_OUT_PROCESS, "an opt-out takes effect at once"))
        elif kind == ActionKind.REGISTRY_CHANGE:
            findings.append((Check.REGISTRY_CHANGE, "a registry change needs the owner"))
        elif kind == ActionKind.MODEL_CALL and self._kill.is_stopped(conn):
            findings.append((Check.KILL_SWITCH, "the operator is stopped"))
        elif kind == ActionKind.MODEL_CALL and budget_rule:
            reason = "running; the gateway checks the budget next"
            allowed = PolicyDecision(
                Decision.ALLOW,
                reason,
                budget_rule.id,
                (budget_rule.id,),
                None,
                ctx.trace_id,
                catalog.policy_version,
            )
            return self._trace(conn, ctx, kind, allowed)
        return self._conclude(conn, ctx, kind, catalog, findings)

    @staticmethod
    def _recipient(conn: sqlite3.Connection, catalog: Catalog, contact_id: str) -> list[Finding]:
        contact = repo.get_contact(conn, contact_id)
        if contact is None:
            return [(Check.DEFAULT_DENY, "unknown contact")]
        findings: list[Finding] = []
        if repo.is_opted_out(conn, contact.address_hash):
            findings.append((Check.OPT_OUT_BLOCK, "this contact opted out"))
        if repo.is_on_hold(conn, contact.address_hash):
            findings.append((Check.CONTACT_ON_HOLD, "an unclear message waits for the owner"))
        suffixes = catalog.recipient_suffixes()
        if not suffixes or not contact.address.endswith(suffixes):
            findings.append((Check.SANDBOX_ONLY, "the recipient is outside the sandbox"))
        return findings

    def _message(self, catalog: Catalog, parts: tuple[Part, ...]) -> list[Finding]:
        if not parts:
            return [(Check.DEFAULT_DENY, "the message is empty")]
        findings = [finding for part in parts for finding in self._part(catalog, part)]
        return findings or [(Check.APPROVED_REPLY, "only approved wording")]

    def _part(self, catalog: Catalog, part: Part) -> list[Finding]:
        today = iso(self._clock.now())[:10]
        match part.type:
            case PartType.CLAIM:
                if catalog.usable_claim(part.ref) is None:
                    return [(Check.UNSUPPORTED_CLAIM, f"claim {part.ref!r} may not be used")]
                return []
            case PartType.TEMPLATE:
                template = catalog.get("template", part.ref)
                if template is None:
                    return [(Check.DEFAULT_DENY, f"unknown template {part.ref!r}")]
                if catalog.approved_template(part.ref):
                    return []
                return [
                    (Check.UNAPPROVED_WORDING, f"template {part.ref!r} is not approved"),
                    *self._wording(template["body"]),
                ]
            case PartType.PRODUCT:
                product = catalog.get("product", part.ref)
                if product is None:
                    return [(Check.DEFAULT_DENY, f"unknown product {part.ref!r}")]
                if product["approval_status"] == "approved":
                    return []
                return [
                    (Check.UNAPPROVED_WORDING, f"product {part.ref!r} is not approved"),
                    *self._wording(product["description"]),
                ]
            case PartType.PRICE | PartType.DISCOUNT:
                if catalog.approved_price(part.ref, today) is None:
                    return [(Check.UNAPPROVED_PRICE, f"price {part.ref!r} is not approved")]
                if part.type is PartType.PRICE:
                    return [(Check.PRICE_QUOTE, "the message quotes a price")]
                if not 0 < part.percent <= MAX_DISCOUNT_PERCENT:
                    return [(Check.DEFAULT_DENY, "the discount is not a valid percentage")]
                return [(Check.DISCOUNT_OFFER, "the message offers a discount")]
            case PartType.TEXT:
                return [
                    (Check.UNAPPROVED_WORDING, "the message contains free text"),
                    *self._wording(part.text),
                ]

    @staticmethod
    def _wording(text: str) -> list[Finding]:
        findings: list[Finding] = []
        if not text.strip():
            findings.append((Check.DEFAULT_DENY, "a text part is empty"))
        if display.hides_something(text) or display.mixes_alphabets(text):
            findings.append((Check.DEFAULT_DENY, "free text holds characters a reader cannot see"))
        if redact(text) != text:
            findings.append((Check.DEFAULT_DENY, "free text holds an address or a credential"))
        if content.mentions_money(text):
            findings.append((Check.UNAPPROVED_PRICE, "free text mentions an amount or a price"))
        if content.asserts_capability(text):
            findings.append((Check.UNSUPPORTED_CLAIM, "free text states a capability"))
        if content.mentions_discount(text):
            findings.append((Check.DISCOUNT_OFFER, "free text mentions a discount"))
        return findings

    def _conclude(
        self,
        conn: sqlite3.Connection,
        ctx: TraceContext,
        kind: str,
        catalog: Catalog,
        findings: list[Finding],
        *,
        unread: bool = False,
    ) -> PolicyDecision:
        """The strictest finding wins. A check without a rule is a refusal."""
        if not findings:
            findings = [(Check.DEFAULT_DENY, "no rule covers this action")]
        judged: list[tuple[Decision, str, str]] = []
        for check, reason in findings:
            rule = catalog.rule(check)
            if rule is None:
                judged.append((Decision.DENY, FALLBACK_RULE, f"{reason}; no rule for {check}"))
            else:
                judged.append((rule.decision, rule.id, reason))
        if unread:  # only ever stricter: it turns "allowed" into "ask the owner"
            reason = "the owner reads what they wrote before an answer leaves"
            judged.append((Decision.REQUIRE_APPROVAL, REVIEW_RULE, reason))
        decision, rule_id, reason = max(judged, key=lambda j: j[0].strictness)
        required = "owner" if decision is Decision.REQUIRE_APPROVAL else None
        matched = tuple(dict.fromkeys(j[1] for j in judged))
        return self._trace(
            conn,
            ctx,
            kind,
            PolicyDecision(
                decision, reason, rule_id, matched, required, ctx.trace_id, catalog.policy_version
            ),
        )

    def _trace(
        self, conn: sqlite3.Connection, ctx: TraceContext, kind: str, decision: PolicyDecision
    ) -> PolicyDecision:
        self._tracer.record(
            conn,
            ctx,
            "policy",
            "policy.evaluated",
            decision.decision,
            decision.reason,
            rule_id=decision.rule_id,
            action_kind=str(kind),
            policy_version=decision.policy_version,
            matched_rules=list(decision.matched_rules),
        )
        return decision
