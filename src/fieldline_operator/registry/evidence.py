"""Checks that evidence files still exist and still match the hashes in the claims."""

import hashlib
from collections.abc import Mapping
from pathlib import Path

from fieldline_operator.registry.catalog import Catalog


def check_evidence(catalog: Catalog, roots: Mapping[str, Path]) -> list[str]:
    """Return one problem per evidence reference that cannot be confirmed. Empty is good."""
    problems = []
    for claim in catalog.all("claim"):
        for ref in claim["evidence"]:
            where = f"{claim['id']}: {ref['source']}/{ref['path']}"
            root = roots.get(ref["source"])
            if root is None:
                problems.append(f"{where}: no location given for this source")
                continue
            path = root / ref["path"]
            if not path.is_file():
                problems.append(f"{where}: file not found")
            elif hashlib.sha256(path.read_bytes()).hexdigest() != ref["sha256"]:
                problems.append(f"{where}: content changed since it was recorded")
    return problems
