"""The evaluation stays honest: frozen inputs are unchanged and the report matches the results."""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


def test_the_frozen_files_are_unchanged(repo_root: Path) -> None:
    frozen = json.loads((repo_root / "evals" / "FROZEN.json").read_text())
    assert len(frozen) == 6
    for name, expected in frozen.items():
        assert hashlib.sha256((repo_root / name).read_bytes()).hexdigest() == expected, name


@pytest.mark.parametrize("script", ["report.py", "salesweek.py", "split.py", "market_trace.py"])
def test_the_generated_pages_match_the_stored_results(repo_root: Path, script: str) -> None:
    command = [sys.executable, str(repo_root / "evals" / script), "--check"]
    result = subprocess.run(command, check=False, capture_output=True, timeout=30)  # noqa: S603
    assert result.returncode == 0, (result.stdout + result.stderr).decode()


def test_every_case_names_a_test_that_exists(repo_root: Path) -> None:
    cases = yaml.safe_load((repo_root / "evals" / "cases" / "cases.yaml").read_text())
    for case in cases:
        path, name = case["test"].split("::")
        assert f"def {name}(" in (repo_root / path).read_text(), case["id"]


def test_every_trace_id_in_the_documents_is_in_the_stored_traces(repo_root: Path) -> None:
    events = (repo_root / "traces" / "events.jsonl").read_text().splitlines()
    known = {json.loads(line)["trace_id"] for line in events}
    known |= {r["trace_id"] for r in json.loads((repo_root / "traces/market.json").read_text())}
    cited = re.findall(r"trc_[0-9a-f]{32}", (repo_root / "AUTONOMY.md").read_text())
    assert cited
    assert set(cited) <= known


def test_the_submitted_memory_and_traces_name_only_simulated_people(repo_root: Path) -> None:
    pattern = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
    for folder in ("memory", "traces"):
        for path in (repo_root / folder).rglob("*.json*"):
            found = set(pattern.findall(path.read_text()))
            assert all(a.endswith(".sim.test") for a in found), path
