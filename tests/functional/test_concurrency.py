"""F3/F4: concurrency caps verified against the server's in-flight high-water mark."""

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_max_vus_caps_server_side_concurrency(agent_server, tmp_path):
    """Open mode at 30 tps against a 0.5s-latency server with max_vus=3: the server
    must never see more than 3 concurrent requests, and excess arrivals must be
    dropped and counted — not silently deferred."""
    agent_server.latency = 0.5
    result, _ = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{
            "name": "capped", "target": "api", "transaction": "invoke", "timeout": "5s",
            "load": {"mode": "open", "max_vus": 3,
                     "stages": [{"rate": "30/s", "duration": "1.5s"}]},
        }],
    })
    assert agent_server.max_inflight <= 3, agent_server.max_inflight
    sc = scenario_summary(result, "capped")
    assert sc["arrivals_dropped"].get("max_vus", 0) >= 20
    executed = sc["total"] - sc["outcomes"].get("dropped", 0)
    assert executed <= 12  # 3 slots * (1.5s stage + drain) / 0.5s per request


def test_closed_mode_holds_concurrency(agent_server, tmp_path):
    """Closed mode with concurrency=3: the server-side in-flight high-water mark is
    exactly 3 (the closed model's defining property)."""
    agent_server.latency = 0.15
    result, _ = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{
            "name": "closed", "target": "api", "transaction": "invoke",
            "load": {"mode": "closed",
                     "stages": [{"concurrency": 3, "duration": "1.5s"}]},
        }],
    })
    assert agent_server.max_inflight == 3, agent_server.max_inflight
    sc = scenario_summary(result, "closed")
    # ~3 loops * (1.5s / ~0.16s per tx) ≈ 27; allow wide CI slack.
    assert 15 <= sc["outcomes"]["success"] <= 32, sc["outcomes"]
