"""Smoke tests: the package installs, imports and exposes the expected layout."""

import importlib
import pkgutil
import tomllib
from pathlib import Path

import fieldline_operator
from fieldline_operator import build

EXPECTED_PACKAGES = {
    "adapters",
    "agents",
    "context",
    "delivery",
    "executor",
    "gateway",
    "market",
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


def test_the_fingerprint_changes_with_every_edit_and_with_nothing_else(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    first = build.fingerprint(tmp_path)
    (tmp_path / "notes.txt").write_text("nothing that runs", encoding="utf-8")
    assert build.fingerprint(tmp_path) == first
    (tmp_path / "a.py").write_text("x = 2\n", encoding="utf-8")
    second = build.fingerprint(tmp_path)
    (tmp_path / "a.py").rename(tmp_path / "b.py")
    assert len({first, second, build.fingerprint(tmp_path)}) == 3
    assert f"{fieldline_operator.__version__}+src.{build.fingerprint()}" == build.RUNNING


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
