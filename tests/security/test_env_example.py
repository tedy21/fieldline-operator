"""`.env.example` must name variables only, never carry a credential."""

from pathlib import Path

import pytest

SENSITIVE_MARKERS = ("KEY", "SECRET", "TOKEN", "PASSWORD")


@pytest.mark.security
def test_env_example_has_no_secret_values(repo_root: Path) -> None:
    lines = (repo_root / ".env.example").read_text(encoding="utf-8").splitlines()
    filled = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, _, value = stripped.partition("=")
        if any(marker in name.upper() for marker in SENSITIVE_MARKERS) and value.strip():
            filled.append(name)
    assert filled == []


@pytest.mark.security
def test_real_env_files_are_gitignored(repo_root: Path) -> None:
    patterns = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in patterns
    assert "!.env.example" in patterns
