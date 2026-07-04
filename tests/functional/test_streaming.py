"""F7: TTFT measurement validated against server-controlled first-chunk delay."""

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_ttft_matches_server_delay(agent_server, tmp_path):
    """The server delays its first SSE chunk by 250ms and trickles the rest: reported
    TTFT must sit just above 250ms and clearly below full turn latency."""
    agent_server.ttft_delay = 0.25
    agent_server.chunk_delay = 0.04  # reply "reply-1" streams as 2 pieces -> 1 delay
    result, records = run_config(tmp_path, {
        "run": {"goodput": {"ttft": "600ms", "tx_latency": "5s"}},
        "targets": {"chat": {"type": "openai_chat",
                             "base_url": f"{agent_server.url}/v1",
                             "model": "mock-model"}},
        "scenarios": [{
            "name": "stream", "target": "chat", "transaction": "conversation",
            "simulated_user": {"fixed_turns": ["hello there"]},
            "load": {"mode": "open", "stages": [{"rate": "3/s", "duration": "1s"}]},
        }],
    })
    sc = scenario_summary(result, "stream")
    assert sc["outcomes"]["success"] >= 2
    ttft_p50 = sc["ttft_ms"]["p50"]
    latency_p50 = sc["latency_ms"]["p50"]
    assert 250 <= ttft_p50 <= 450, ttft_p50          # server ground truth: 250ms
    assert latency_p50 >= ttft_p50 + 25, (ttft_p50, latency_p50)  # chunk trickles after
    assert sc["goodput"] == 1.0                       # all under the 600ms TTFT SLO
    assert all(r["ttft_ms"] is not None for r in records if r["outcome"] == "success")
