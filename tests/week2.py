"""The real front door of the Week 2 harness, as a process on this machine.

    FIELDLINE_WEEK2="/path/to/week-2-tech" uv run pytest <a file that uses this>

Without that variable the tests are skipped: the harness is another project and may not be here.
"""

import contextlib
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from fieldline_operator.adapters.vdh_factory_v1.client import FactoryHttpClient
from simhours import SECRET, free_port

WEEK2 = Path(os.environ.get("FIELDLINE_WEEK2") or "/nowhere")
PYTHON = WEEK2 / ".venv" / "bin" / "python"
needs_week2 = pytest.mark.skipif(not PYTHON.exists(), reason="FIELDLINE_WEEK2 names no harness")
# Fake. `.invalid` never resolves, and no pipeline runs that would call it.
WORLD = {
    "mcp_url": "https://client-world.invalid/mcp",
    "factory_token": "fake-factory-token-55aa",
    "app_token": "fake-app-token-66bb",
}

Json = dict[str, Any]


class Harness:
    def __init__(self, folder: Path) -> None:
        self.home, self.empty, self.port = folder / "vdh", folder / "empty", free_port()
        self.empty.mkdir()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self.process: subprocess.Popen[bytes] | None = None
        self.start()

    def start(self) -> None:
        # An empty folder and environment: the harness must not find its own `.env` or any key.
        self.process = subprocess.Popen(  # noqa: S603 - fixed arguments
            [PYTHON, Path(__file__).with_name("harness_child.py"), self.home, str(self.port)],
            cwd=self.empty,
            env={
                "PATH": "/usr/bin:/bin",
                "PYTHONPATH": str(WEEK2 / "src"),
                "PYTHONDONTWRITEBYTECODE": "1",
                "VDH_REGISTRATION_SECRET": SECRET,
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        end = time.monotonic() + 30
        while time.monotonic() < end:
            assert self.process.poll() is None, (self.process.stderr or b"").read()[-2000:]  # type: ignore[union-attr]
            with contextlib.suppress(httpx.TransportError):
                if httpx.get(f"http://127.0.0.1:{self.port}/health").status_code == 200:
                    return
            time.sleep(0.05)
        raise AssertionError("the harness did not start")

    def stop(self) -> None:
        if self.process:
            self.process.kill()
            self.process.communicate()
            self.process = None

    def stored(self) -> list[Json]:
        """Its own records, read from its own database."""
        with contextlib.closing(sqlite3.connect(self.home / "harness.db")) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute("SELECT * FROM orders")]

    def settings(self, folder: Path) -> dict[str, str]:
        """What the owner sets to send approved orders here."""
        world = folder / "client-world.yaml"
        world.touch(mode=0o600)
        world.write_text(yaml.safe_dump(WORLD))
        return {
            "FIELDLINE_FACTORY": "vdh",
            "VDH_FRONTDOOR_URL": self.url,
            "VDH_WEBHOOK_SECRET": SECRET,
            "VDH_WORLD_FILE": str(world),
        }


class Recorded(FactoryHttpClient):
    """The operator's own client. It also notes its calls, and can lose an answer."""

    def __init__(self, url: str) -> None:
        super().__init__(url, SECRET, lambda: False)
        self.calls: list[str] = []
        self.lose_answers = 0

    def submit_order(self, arguments: Json) -> Json:
        self.calls.append("submit_order")
        answer = super().submit_order(arguments)
        if self.lose_answers:
            self.lose_answers -= 1
            raise TimeoutError("the harness has the order, but its answer was lost")
        return answer

    def order_status(self, order_id: str) -> Json:
        self.calls.append("order_status")
        return super().order_status(order_id)
