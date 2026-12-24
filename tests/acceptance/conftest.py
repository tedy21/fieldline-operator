"""One running operator per test."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from acceptance.driver import Served


@pytest.fixture
def served(tmp_path: Path, repo_root: Path) -> Iterator[Served]:
    running = Served(tmp_path, repo_root)
    yield running
    running.end()
