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


def test_only_the_sim_hours_adapter_and_the_wire_can_reach_a_network(repo_root: Path) -> None:
    """The factory client calls through `wire.py` too, so there is one place to look at."""
    banned = {"socket", "http", "urllib", "httpx", "requests", "smtplib", "aiohttp", "uvicorn"}
    src = repo_root / "src" / PACKAGE
    offenders = [
        (path.name, module)
        for path, module in _imports(src)
        if module.split(".")[0] in banned
        and not path.is_relative_to(src / "adapters" / "simhours")
        and path != src / "adapters" / "wire.py"
    ]
    assert offenders == []


def test_only_two_modules_know_langgraph(repo_root: Path) -> None:
    """The graph calls our code, and our code does not depend on the graph. So agents, policy,
    context and the outbox work and can be tested without it."""
    src = repo_root / "src" / PACKAGE
    users = {
        str(path.relative_to(src))
        for path, module in _imports(src)
        if module.split(".")[0] in {"langgraph", "langchain_core", "langsmith"}
    }
    assert users == {"executor/flow.py", "persistence/checkpoints.py"}
