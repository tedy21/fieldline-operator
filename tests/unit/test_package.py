"""Smoke tests: the package installs, imports and exposes the expected layout."""

import importlib
import pkgutil
import tomllib
from pathlib import Path

import fieldline_operator

EXPECTED_PACKAGES = {
    "adapters",
    "agents",
    "context",
    "delivery",
    "executor",
    "gateway",
    "memory",
    "messaging",
    "observability",
    "persistence",
    "policy",
    "ports",
    "registry",
}


def test_version_is_exposed() -> None:
    assert fieldline_operator.__version__ == "0.1.0"


def test_pyproject_is_valid_and_names_the_project(repo_root: Path) -> None:
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["name"] == "fieldline-operator"
    assert data["project"]["requires-python"] == ">=3.12"


def test_expected_subpackages_exist() -> None:
    found = {m.name for m in pkgutil.iter_modules(fieldline_operator.__path__) if m.ispkg}
    assert found == EXPECTED_PACKAGES


def test_every_module_imports() -> None:
    prefix = fieldline_operator.__name__ + "."
    for module in pkgutil.walk_packages(fieldline_operator.__path__, prefix):
        importlib.import_module(module.name)
