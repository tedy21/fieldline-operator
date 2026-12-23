import copy
import json
from pathlib import Path
from typing import Any

import pytest

from fieldline_operator.adapters.cli import main
from fieldline_operator.persistence import repositories as repo
from fieldline_operator.registry.catalog import (
    Catalog,
    Check,
    RegistryError,
    load_catalog,
    load_entries,
    validate_entry,
)
from fieldline_operator.registry.evidence import check_evidence
from fieldline_operator.registry.render import GENERATED

APPROVED = {
    "approval_status": "approved",
    "approved_by": "owner-dev",
    "approved_on": "2026-12-01",
}


@pytest.fixture
def seeds(repo_root: Path) -> dict[str, dict[str, Any]]:
    return copy.deepcopy(load_entries(repo_root / "registry"))


def test_committed_registry_invents_no_price_and_no_approval(repo_root: Path) -> None:
    """Fails when the owner approves something. Then update it to list what they approved."""
    catalog = load_catalog(repo_root / "registry")
    for price in catalog.all("price"):
        assert (price["approval_status"], price["amount"]) == ("unknown", None)
    for kind in ("claim", "product", "template"):
        assert {e["approval_status"] for e in catalog.all(kind)} == {"pending"}


def test_every_policy_check_has_a_rule(repo_root: Path) -> None:
    catalog = load_catalog(repo_root / "registry")
    assert {rule.check for rule in catalog.rules} == set(Check)


@pytest.mark.parametrize(
    ("kind", "entry_id", "change"),
    [
        ("price", "dh-pilot", {"amount": "100.00"}),  # an amount without an approval status
        ("price", "dh-pilot", APPROVED),  # approved but unknown
        ("claim", "dh-c1", {"approval_status": "approved"}),  # by nobody
        ("claim", "dh-c1", {"evidence": []}),  # verified without evidence
        ("claim", "dh-c1", {"evidence_status": "probably"}),
        ("product", "delivery-harness", {"limitations": []}),
        ("product", "delivery-harness", {"surprise": 1}),
        ("rule", "R01", {"params": {"allowed_recipient_suffixes": [".com"]}}),
    ],
)
def test_invalid_entries_are_refused(
    repo_root: Path, seeds: Any, kind: str, entry_id: str, change: dict[str, Any]
) -> None:
    with pytest.raises(RegistryError):
        validate_entry(repo_root / "registry/schemas", kind, {**seeds[kind][entry_id], **change})


@pytest.mark.parametrize(
    ("kind", "entry_id", "change", "message"),
    [
        ("claim", "dh-c1", {"product_id": "nope"}, "unknown product"),
        ("claim", "dh-c4", {"evidence_status": "partial"}, "unverified"),
        ("rule", "R00", {"decision": "ALLOW"}, "looser"),
        ("rule", "R06", {"decision": "ALLOW_AND_NOTIFY"}, "looser"),
        ("rule", "R19", {"decision": "REQUIRE_APPROVAL"}, "never have to wait"),
        ("claim", "dh-c1", {**APPROVED, "approved_by": "someone"}, "not approved by the owner"),
        ("rule", "R00", {"owner": "someone"}, "unknown owner"),
    ],
)
def test_contradicting_entries_are_refused(
    seeds: Any, kind: str, entry_id: str, change: dict[str, Any], message: str
) -> None:
    seeds[kind][entry_id].update(change)
    with pytest.raises(RegistryError, match=message):
        Catalog(seeds)


def test_generated_documents_are_up_to_date(repo_root: Path) -> None:
    catalog = load_catalog(repo_root / "registry")
    for name, render in GENERATED.items():
        committed = (repo_root / name).read_text(encoding="utf-8")
        assert committed == render(catalog), f"{name} is stale: run `uv run fieldline render-docs`"


def test_render_docs_detects_and_repairs_a_stale_file(
    tmp_path: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIELDLINE_REGISTRY", str(repo_root / "registry"))
    out = ["--out", str(tmp_path)]
    assert main(["render-docs", *out]) == 0
    assert main(["render-docs", "--check", *out]) == 0
    (tmp_path / "RULES.md").write_text("edited by hand")
    assert main(["render-docs", "--check", *out]) == 1


def test_offer_shows_unknown_prices_and_unapproved_claims_as_such(repo_root: Path) -> None:
    offer = (repo_root / "OFFER.md").read_text(encoding="utf-8")
    assert offer.count("**not set by the owner**") == 3
    assert offer.count("None yet. Nothing may be claimed") == 2
    assert "Not shown to save money." in offer


def test_evidence_check_finds_missing_and_changed_files(repo_root: Path, tmp_path: Path) -> None:
    catalog = load_catalog(repo_root / "registry")
    path = tmp_path / "evidence/halden-run5-grade.json"
    path.parent.mkdir()
    path.write_text("not the recorded content")
    problems = check_evidence(catalog, {"week2-vdh": tmp_path})
    assert "dh-c2: week2-vdh/evidence/halden-run5-grade.json: content changed" in "\n".join(
        problems
    )
    assert any("file not found" in p for p in problems)
    assert any("no location given" in p for p in problems)


def _price(h: Any) -> str:
    with h.op.db.read() as conn:
        return str(h.op.registry.catalog(conn).get("price", "dh-pilot")["amount"])


def test_a_registry_change_waits_for_the_owner(h) -> None:
    with h.op.db.read() as conn:
        entry = {**h.op.registry.catalog(conn).get("price", "dh-pilot"), "amount": "120.00"}
    approval = h.op.propose_registry_change("price", entry)
    assert _price(h) == "100.00"
    assert h.op.propose_registry_change("price", entry) is None
    h.op.decide(approval.approval_id, grant=True, by="owner-dev")
    assert _price(h) == "120.00"
    with h.op.db.read() as conn:
        history = repo.entry_history(conn, "price", "dh-pilot")
    assert [(e.version, json.loads(e.content_json)["amount"]) for e in history] == [
        (1, "100.00"),
        (2, "120.00"),
    ]


def test_a_denied_registry_change_never_applies(h) -> None:
    with h.op.db.read() as conn:
        entry = {**h.op.registry.catalog(conn).get("price", "dh-pilot"), "amount": "1.00"}
    approval = h.op.propose_registry_change("price", entry)
    h.op.decide(approval.approval_id, grant=False, by="owner-dev")
    assert _price(h) == "100.00"


def test_an_edited_seed_file_does_not_bypass_approval(h, registry_dir: Path) -> None:
    path = registry_dir / "pricing/all.yaml"
    path.write_text(path.read_text().replace("100.00", "5.00"))
    h.restart()
    assert _price(h) == "100.00"
    assert h.op.status()["approvals"] == {"pending": 1}
    h.restart()
    assert h.op.status()["approvals"] == {"pending": 1}
