"""Web UI dashboard: page, JSON snapshot, and SSE stream during a live run."""

import json
import socket
import subprocess
import sys
import time

import httpx
import pytest
import yaml

pytestmark = pytest.mark.functional


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_dashboard_serves_live_data(agent_server, tmp_path):
    port = _free_port()
    config = tmp_path / "ui.yaml"
    config.write_text(yaml.safe_dump({
        "run": {"name": "ui-run", "workers": 1, "ui": {"port": port}},
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{"name": "steady", "target": "api", "transaction": "invoke",
                       "load": {"mode": "open",
                                "stages": [{"rate": "10/s", "duration": "4s"}]}}],
    }))
    proc = subprocess.Popen([sys.executable, "-m", "atg.cli", "run", str(config)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. The page is served and self-contained (no external assets).
        deadline = time.monotonic() + 10
        page = None
        while time.monotonic() < deadline:
            try:
                page = httpx.get(f"{base}/", timeout=2)
                break
            except httpx.HTTPError:
                time.sleep(0.2)
        assert page is not None and page.status_code == 200
        assert "ATG" in page.text and "EventSource" in page.text
        assert "http://" not in page.text.replace("http://127.0.0.1", "")  # no CDNs

        # 2. The snapshot fills with live data while the run is in flight.
        snapshot = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            data = httpx.get(f"{base}/api/snapshot", timeout=2).json()
            steady = data["scenarios"].get("steady")
            if steady and steady["outcomes"].get("success", 0) >= 5:
                snapshot = data
                break
            time.sleep(0.4)
        assert snapshot is not None, "snapshot never showed live transactions"
        assert snapshot["state"] == "running"
        steady = snapshot["scenarios"]["steady"]
        assert steady["latency_ms"]["p95"] is not None
        assert any(point["ok"] > 0 for point in steady["series"])

        # 3. The SSE stream pushes snapshots.
        with httpx.stream("GET", f"{base}/events", timeout=10) as stream:
            for line in stream.iter_lines():
                if line.startswith("data:"):
                    event = json.loads(line[5:])
                    assert event["run"] == "ui-run"
                    break
    finally:
        assert proc.wait(timeout=30) == 0
