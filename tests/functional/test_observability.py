"""Metrics export: Prometheus scrape endpoint (live, mid-run) and OTLP/HTTP push."""

import socket
import subprocess
import sys
import time

import httpx
import pytest
import yaml

from tests.functional.conftest import run_config

pytestmark = pytest.mark.functional


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_prometheus_scrape_during_run(agent_server, tmp_path):
    """Scrape /metrics while a CLI run is in flight: counters must be present and
    grow between scrapes; histograms must expose buckets, sum, and count."""
    port = _free_port()
    config = tmp_path / "prom.yaml"
    config.write_text(yaml.safe_dump({
        "run": {"name": "prom", "workers": 1, "prometheus": {"port": port}},
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{"name": "steady", "target": "api", "transaction": "invoke",
                       "load": {"mode": "open",
                                "stages": [{"rate": "10/s", "duration": "4s"}]}}],
    }))
    proc = subprocess.Popen([sys.executable, "-m", "atg.cli", "run", str(config)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        samples = []
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and len(samples) < 2:
            try:
                text = httpx.get(f"http://127.0.0.1:{port}/metrics", timeout=2).text
                if "atg_transactions_total" in text:
                    samples.append(text)
                    time.sleep(1.2)
            except httpx.HTTPError:
                time.sleep(0.3)
        assert len(samples) == 2, "could not scrape /metrics twice during the run"

        def success_count(text: str) -> int:
            for line in text.splitlines():
                if line.startswith('atg_transactions_total{scenario="steady",'
                                   'outcome="success"}'):
                    return int(line.rsplit(" ", 1)[1])
            return 0

        assert success_count(samples[1]) > success_count(samples[0])
        assert 'atg_transaction_duration_seconds_bucket{scenario="steady",le="+Inf"}' \
            in samples[1]
        assert 'atg_transaction_duration_seconds_count{scenario="steady"}' in samples[1]
    finally:
        assert proc.wait(timeout=30) == 0


def test_otlp_push_to_collector(agent_server, tmp_path):
    """OTLP/HTTP JSON lands at the collector with cumulative sums matching the run."""
    result, _ = run_config(tmp_path, {
        "run": {"otlp": {"endpoint": f"{agent_server.url}/otlp", "interval": "0.5s"}},
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{"name": "pushed", "target": "api", "transaction": "invoke",
                       "load": {"mode": "open",
                                "stages": [{"rate": "10/s", "duration": "1.5s"}]}}],
    })
    posts = agent_server.observed("/otlp/v1/metrics")
    assert posts, "no OTLP payload reached the collector"
    final = posts[-1]["body"]  # last push is the close-time flush
    scope_metrics = final["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]
    by_name = {m["name"]: m for m in scope_metrics}
    assert set(by_name) >= {"atg.transactions", "atg.transaction.duration"}

    resource_attrs = {a["key"]: a["value"]["stringValue"]
                      for a in final["resourceMetrics"][0]["resource"]["attributes"]}
    assert resource_attrs["service.name"] == "atg"

    points = by_name["atg.transactions"]["sum"]["dataPoints"]
    success_point = next(
        p for p in points
        if {"key": "outcome", "value": {"stringValue": "success"}} in p["attributes"]
    )
    expected = result["summary"]["scenarios"]["pushed"]["outcomes"]["success"]
    assert int(success_point["asInt"]) == expected

    duration = by_name["atg.transaction.duration"]["histogram"]["dataPoints"][0]
    assert int(duration["count"]) == expected
    assert len(duration["bucketCounts"]) == len(duration["explicitBounds"]) + 1
