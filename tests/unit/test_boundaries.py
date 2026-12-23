"""Architecture boundaries, enforced by scanning imports (no runtime needed)."""

import ast
from collections.abc import Iterator
from pathlib import Path

PACKAGE = "fieldline_operator"


def _imports(root: Path) -> Iterator[tuple[Path, str]]:
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    yield path, alias.name
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                yield path, node.module


def test_core_never_imports_adapters(repo_root: Path) -> None:
    src = repo_root / "src" / PACKAGE
    adapters = src / "adapters"
    offenders = [
        (str(p.relative_to(src)), mod)
        for p, mod in _imports(src)
        if not p.is_relative_to(adapters) and mod.startswith(f"{PACKAGE}.adapters")
    ]
    assert offenders == [], "core code must depend on ports, not adapters"


def test_week2_vdh_package_is_never_imported(repo_root: Path) -> None:
    src = repo_root / "src" / PACKAGE
    offenders = [
        (str(p.relative_to(src)), mod)
        for p, mod in _imports(src)
        if mod == "vdh" or mod.startswith("vdh.")
    ]
    assert offenders == [], "VDH is reached over the network via adapters.vdh_factory_v1 only"


def test_only_the_persistence_package_issues_sql(repo_root: Path) -> None:
    src = repo_root / "src" / PACKAGE
    offenders = [
        str(path.relative_to(src))
        for path in sorted(src.rglob("*.py"))
        if not path.is_relative_to(src / "persistence")
        and any(call in path.read_text(encoding="utf-8") for call in (".execute(", ".executemany("))
    ]
    assert offenders == []


def test_the_core_has_no_network_client(repo_root: Path) -> None:
    banned = {"socket", "http", "urllib", "httpx", "requests", "smtplib", "aiohttp"}
    offenders = [
        (path.name, module)
        for path, module in _imports(repo_root / "src" / PACKAGE)
        if module.split(".")[0] in banned
    ]
    assert offenders == [], "P1 has no code that can reach a network"
