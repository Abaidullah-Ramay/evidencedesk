"""Clean-process end-to-end: start the real API server as a subprocess and drive it with the CLI smoke command."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from evidencedesk.config import PROJECT_ROOT

pytestmark = pytest.mark.e2e


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def api_server(data_dir: Path, tmp_path: Path) -> Iterator[str]:
    port = _free_port()  # not 8106: a developer's running server must not be disturbed
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("EVIDENCEDESK_")},
        "EVIDENCEDESK_MODE": "fixture",
        "EVIDENCEDESK_API_PORT": str(port),
        "EVIDENCEDESK_DATA_DIR": str(data_dir),
        "EVIDENCEDESK_RUNTIME_DIR": str(tmp_path / "runtime"),
        "EVIDENCEDESK_FIXTURE_LATENCY_MS": "0",
    }
    log = (tmp_path / "api.log").open("w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "evidencedesk.cli", "api"], cwd=tmp_path, env=env, stdout=log, stderr=subprocess.STDOUT
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{base}/readyz", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if proc.poll() is not None:
                raise AssertionError((tmp_path / "api.log").read_text())
            time.sleep(0.2)
        else:
            raise AssertionError("API did not become ready")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        log.close()


def test_cli_smoke_against_real_server(api_server: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "evidencedesk.cli",
            "smoke",
            "--base-url",
            api_server,
            "--task",
            "T03",
            "--timeout",
            "60",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=PROJECT_ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "status=completed" in result.stdout or "status=partial" in result.stdout
