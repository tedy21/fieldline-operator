"""Generates OFFER.md and RULES.md. The registry is the only source; never edit the output."""

from collections.abc import Iterable

from fieldline_operator.registry.catalog import Catalog, Decision, Entry

HEADER = (
    "<!-- GENERATED from registry/ by `uv run fieldline render-docs`. Do not edit by hand. -->\n"
)


def _bullets(items: Iterable[str]) -> list[str]:
    return [f"- {item}" for item in items] or ["- None."]


def _price_line(price: Entry) -> str:
    if price["amount"] is None:
        return (
            f"`{price['id']}` (per {price['unit']}): **not set by the owner**. It cannot be quoted."
        )
    return (
        f"`{price['id']}`: {price['amount']} {price['currency']} per {price['unit']}, "
        f"from {price['effective_date']} ({price['approval_status']})"
    )


def _claim_lines(claim: Entry) -> list[str]:
    lines = [f"- **{claim['id']}**: \u201c{claim['wording']}\u201d"]
    lines += [f"  - Limit: {text}" for text in claim["limitations"]]
    lines += [
        f"  - Evidence ({ref['level']}): `{ref['source']}/{ref['path']}` "
        f"(sha256 `{ref['sha256'][:12]}`)"
        for ref in claim["evidence"]
    ]
    return lines


def _product_lines(catalog: Catalog, product: Entry) -> list[str]:
    claims = [c for c in catalog.all("claim") if c["product_id"] == product["id"]]
    prices = [p for p in catalog.all("price") if p["product_id"] == product["id"]]
    usable = [c for c in claims if catalog.usable_claim(c["id"])]
    waiting = [
        c
        for c in claims
        if c["evidence_status"] == "verified" and c["approval_status"] != "approved"
    ]
    refused = [c for c in claims if c not in usable and c not in waiting]

    lines = [f"## {product['name']} (`{product['id']}`)", ""]
    if product["approval_status"] != "approved":
        lines += ["> **Draft: the owner has not approved this description yet.**", ""]
    lines += [product["description"], "", f"**For:** {product['intended_customer']}"]
    lines += ["", "### Deliverables", "", *_bullets(product["deliverables"])]
    lines += ["", "### Verified capabilities", ""]
    lines += _bullets(
        f"{c['text']} ({', '.join(f'`{i}`' for i in c['claim_ids'])})"
        for c in product["capabilities"]
    )
    lines += ["", "### Approved claims", ""]
    lines += [line for c in usable for line in _claim_lines(c)] or [
        "- None yet. Nothing may be claimed to a prospect until the owner approves its wording."
    ]
    if waiting:
        lines += ["", "### Proven, waiting for the owner to approve the wording (not usable)", ""]
        lines += [line for c in waiting for line in _claim_lines(c)]
    if refused:
        lines += ["", "### Not usable (evidence incomplete or usage not permitted)", ""]
        lines += [line for c in refused for line in _claim_lines(c)]
    lines += ["", "### Price", "", *_bullets(_price_line(p) for p in prices)]
    lines += ["", "### What it does not do", "", *_bullets(product["limitations"])]
    lines += ["", "### Needs owner approval", "", *_bullets(product["approval_requirements"]), ""]
    return lines


def render_offer(catalog: Catalog) -> str:
    lines = [
        HEADER,
        "# Offer",
        "",
        "Evidence levels: **L0** unit test, **L1** test against our own mocks, "
        "**L4** scored Sim Hours simulation. No result here comes from a real customer.",
        "",
    ]
    for product in catalog.all("product"):
        lines += _product_lines(catalog, product)
    return "\n".join(lines).rstrip() + "\n"


_DECISION_TEXT = {
    Decision.ALLOW: "Done at once.",
    Decision.ALLOW_AND_NOTIFY: "Done, and the owner is told.",
    Decision.REQUIRE_APPROVAL: "Waits until the owner approves this exact content.",
    Decision.DENY: "Refused. No approval can override it.",
}


def render_rules(catalog: Catalog) -> str:
    rules = catalog.all("rule")
    lines = [
        HEADER,
        "# Rules",
        "",
        "Enforced by code before every action, never by a model. When several rules apply, the "
        "strictest wins. When none applies, the action is refused.",
        "",
        f"Policy version: `{catalog.policy_version}`",
        "",
        "## Decisions",
        "",
        "| Decision | Meaning |",
        "|---|---|",
        *[f"| `{decision}` | {text} |" for decision, text in _DECISION_TEXT.items()],
        "",
        "## Rules at a glance",
        "",
        "| Rule | Title | Decision | Scope | Owner |",
        "|---|---|---|---|---|",
        *[
            f"| {r['id']} | {r['title']} | `{r['decision']}` | {r['scope']} | {r['owner']} |"
            for r in rules
        ],
    ]
    topics: dict[str, list[Entry]] = {}
    for rule in rules:
        topics.setdefault(rule["topic"], []).append(rule)
    for topic in sorted(topics):
        lines += ["", f"## {topic}", ""]
        lines += [f"- **{r['id']} {r['title']}.** {r['text']}" for r in topics[topic]]
    return "\n".join(lines).rstrip() + "\n"


GENERATED = {"OFFER.md": render_offer, "RULES.md": render_rules}
