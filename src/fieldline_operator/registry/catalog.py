"""The validated registry: what may be sold, claimed, priced and done."""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from fieldline_operator.common import canonical_json, sha256_json, sha256_text

# Raise this when the meaning of a check in policy/ changes.
ENGINE_VERSION = 1


class RegistryError(ValueError):
    """An entry is invalid, or entries contradict each other."""


class Decision(StrEnum):
    ALLOW = "ALLOW"
    ALLOW_AND_NOTIFY = "ALLOW_AND_NOTIFY"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    DENY = "DENY"

    @property
    def strictness(self) -> int:
        return list(Decision).index(self)


class Check(StrEnum):
    """The rule kinds the policy engine implements. A new rule of a known kind is data."""

    KILL_SWITCH = "kill_switch"
    OPT_OUT_BLOCK = "opt_out_block"
    OPT_OUT_PROCESS = "opt_out_process"
    CONTACT_ON_HOLD = "contact_on_hold"
    SANDBOX_ONLY = "sandbox_only"
    PRICE_QUOTE = "price_quote"
    UNAPPROVED_PRICE = "unapproved_price"
    DISCOUNT_OFFER = "discount_offer"
    UNSUPPORTED_CLAIM = "unsupported_claim"
    UNAPPROVED_WORDING = "unapproved_wording"
    APPROVED_REPLY = "approved_reply"
    PILOT_ORDER = "pilot_order"
    REGISTRY_CHANGE = "registry_change"
    MODEL_BUDGET = "model_budget"
    DEFAULT_DENY = "default_deny"


# The loosest decision the registry may give each check. Data can tighten a rule, never loosen it.
DECISION_FLOOR: Mapping[Check, Decision] = {
    Check.KILL_SWITCH: Decision.DENY,
    Check.OPT_OUT_BLOCK: Decision.DENY,
    Check.OPT_OUT_PROCESS: Decision.ALLOW,
    Check.CONTACT_ON_HOLD: Decision.DENY,
    Check.SANDBOX_ONLY: Decision.DENY,
    Check.PRICE_QUOTE: Decision.REQUIRE_APPROVAL,
    Check.UNAPPROVED_PRICE: Decision.DENY,
    Check.DISCOUNT_OFFER: Decision.REQUIRE_APPROVAL,
    Check.UNSUPPORTED_CLAIM: Decision.DENY,
    Check.UNAPPROVED_WORDING: Decision.REQUIRE_APPROVAL,
    Check.APPROVED_REPLY: Decision.ALLOW_AND_NOTIFY,
    Check.PILOT_ORDER: Decision.REQUIRE_APPROVAL,
    Check.REGISTRY_CHANGE: Decision.REQUIRE_APPROVAL,
    Check.MODEL_BUDGET: Decision.DENY,
    Check.DEFAULT_DENY: Decision.DENY,
}

# Entry kind -> folder under registry/. One YAML file holds one entry or a list of them.
KINDS: Mapping[str, str] = {
    "owner": "owners",
    "product": "products",
    "claim": "claims",
    "price": "pricing",
    "rule": "rules",
    "template": "templates",
    "agent": "agents",
}

Entry = dict[str, Any]


@dataclass(frozen=True)
class Rule:
    id: str
    check: Check
    decision: Decision
    title: str
    text: str


class Catalog:
    """An immutable, cross-checked set of current entries."""

    def __init__(
        self,
        entries: Mapping[str, Mapping[str, Entry]],
        avoided_claims: frozenset[str] = frozenset(),
    ) -> None:
        """`avoided_claims`: the owner told us not to use these any more. It can only restrict."""
        self._avoided = avoided_claims
        self._entries = {kind: dict(entries.get(kind, {})) for kind in KINDS}
        self._check_references()
        self._rules = self._build_rules()

    def all(self, kind: str) -> list[Entry]:
        return [self._entries[kind][key] for key in sorted(self._entries[kind])]

    def get(self, kind: str, entry_id: str) -> Entry | None:
        return self._entries[kind].get(entry_id)

    def with_entry(self, kind: str, entry: Entry) -> "Catalog":
        merged = {k: dict(v) for k, v in self._entries.items()}
        merged[kind][entry["id"]] = entry
        return Catalog(merged, self._avoided)

    @property
    def owner_id(self) -> str:
        return str(self.all("owner")[0]["id"])

    @property
    def rules(self) -> list[Rule]:
        return list(self._rules.values())

    @property
    def policy_version(self) -> str:
        """Changes whenever a rule or the engine changes."""
        return f"{ENGINE_VERSION}-{sha256_json(self.all('rule'))[:12]}"

    def rule(self, check: Check) -> Rule | None:
        return self._rules.get(check)

    def recipient_suffixes(self) -> tuple[str, ...]:
        for entry in self.all("rule"):
            if entry["check"] == Check.SANDBOX_ONLY:
                return tuple(entry["params"]["allowed_recipient_suffixes"])
        return ()

    def usable_claim(self, claim_id: str) -> Entry | None:
        """A claim that is both proven and approved for replies; anything else is None."""
        claim = self.get("claim", claim_id)
        if (
            claim
            and claim["evidence_status"] == "verified"
            and claim["approval_status"] == "approved"
            and "reply" in claim["permitted_usage"]
            and claim_id not in self._avoided
        ):
            return claim
        return None

    def approved_price(self, price_id: str, today: str) -> Entry | None:
        """A known, owner-approved price that is already in effect; anything else is None."""
        price = self.get("price", price_id)
        if price and price["approval_status"] == "approved" and price["effective_date"] <= today:
            return price
        return None

    def approved_template(self, template_id: str) -> bool:
        template = self.get("template", template_id)
        return bool(template and template["approval_status"] == "approved")

    def _build_rules(self) -> dict[Check, Rule]:
        rules: dict[Check, Rule] = {}
        for entry in self.all("rule"):
            check, decision = Check(entry["check"]), Decision(entry["decision"])
            if check in rules:
                raise RegistryError(f"rule {entry['id']}: check {check} already has a rule")
            if decision.strictness < DECISION_FLOOR[check].strictness:
                raise RegistryError(
                    f"rule {entry['id']}: {check} may not be looser than {DECISION_FLOOR[check]}"
                )
            if check is Check.OPT_OUT_PROCESS and decision is not Decision.ALLOW:
                raise RegistryError(f"rule {entry['id']}: an opt-out may never have to wait")
            rules[check] = Rule(entry["id"], check, decision, entry["title"], entry["text"])
        return rules

    def _check_references(self) -> None:
        if len(self._entries["owner"]) != 1:
            raise RegistryError("exactly one owner entry is required")
        owner = self.owner_id
        products, claims = self._entries["product"], self._entries["claim"]
        for kind in ("claim", "price"):
            for entry in self.all(kind):
                if entry["product_id"] not in products:
                    raise RegistryError(f"{kind} {entry['id']}: unknown product")
        for kind in ("claim", "price", "product", "template"):
            for entry in self.all(kind):
                if entry["approval_status"] == "approved" and entry["approved_by"] != owner:
                    raise RegistryError(f"{kind} {entry['id']}: not approved by the owner")
        for rule in self.all("rule"):
            if rule["owner"] != owner:
                raise RegistryError(f"rule {rule['id']}: unknown owner")
        for product in products.values():
            for capability in product["capabilities"]:
                for claim_id in capability["claim_ids"]:
                    claim = claims.get(claim_id)
                    if claim is None or claim["product_id"] != product["id"]:
                        raise RegistryError(f"product {product['id']}: bad claim {claim_id}")
                    if claim["evidence_status"] != "verified":
                        raise RegistryError(
                            f"product {product['id']}: capability rests on unverified {claim_id}"
                        )


@cache
def _validators(schema_dir: Path) -> dict[str, Draft202012Validator]:
    validators = {}
    for kind in KINDS:
        path = schema_dir / f"{kind}.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validators[kind] = Draft202012Validator(schema)
    return validators


def validate_entry(schema_dir: Path, kind: str, entry: Any) -> None:
    if kind not in KINDS:
        raise RegistryError(f"unknown entry kind {kind!r}")
    error = next(iter(_validators(schema_dir)[kind].iter_errors(entry)), None)
    if error is not None:
        name = entry.get("id", "?") if isinstance(entry, dict) else "?"
        raise RegistryError(f"{kind} {name}: {error.json_path}: {error.message}")


def load_entries(registry_dir: Path) -> dict[str, dict[str, Entry]]:
    """Read and validate every seed file."""
    schema_dir = registry_dir / "schemas"
    loaded: dict[str, dict[str, Entry]] = {kind: {} for kind in KINDS}
    for kind, folder in KINDS.items():
        for path in sorted((registry_dir / folder).glob("*.yaml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            entries: Iterable[Any] = data if isinstance(data, list) else [data]
            for entry in entries:
                validate_entry(schema_dir, kind, entry)
                if entry["id"] in loaded[kind]:
                    raise RegistryError(f"{path.name}: duplicate {kind} id {entry['id']}")
                loaded[kind][entry["id"]] = entry
    return loaded


def load_catalog(registry_dir: Path) -> Catalog:
    return Catalog(load_entries(registry_dir))


def entry_hash(entry: Entry) -> str:
    return sha256_text(canonical_json(entry))
