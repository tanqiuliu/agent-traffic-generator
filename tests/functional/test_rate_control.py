"""F1/F2: rate precision and staircase stages, verified from server-side arrivals."""

import statistics

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_open_rate_precision(agent_server, tmp_path):
    """10 tps for 3s: the server should see ~30 arrivals, evenly spaced."""
    result, _ = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{
            "name": "steady", "target": "api", "transaction": "invoke",
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "3s"}]},
        }],
    })
    times = agent_server.arrival_times("/api/answer")
    assert 24 <= len(times) <= 36, len(times)
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    median_gap = statistics.median(gaps)
    assert 0.06 <= median_gap <= 0.15, median_gap  # target spacing 0.1s
    assert scenario_summary(result, "steady")["outcomes"]["success"] == len(times)


def test_staircase_stage_counts(agent_server, tmp_path):
    """Per-stage transaction counts must track the configured staircase."""
    result, _ = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{
            "name": "stairs", "target": "api", "transaction": "invoke",
            "load": {"mode": "open", "stages": [
                {"rate": "4/s", "duration": "1s"},
                {"rate": "12/s", "duration": "1s"},
                {"rate": "2/s", "duration": "1s"},
            ]},
        }],
    })
    stages = scenario_summary(result, "stairs")["stages"]
    counts = [stages[str(i)]["outcomes"].get("success", 0) for i in range(3)]
    assert 2 <= counts[0] <= 7, counts
    assert 8 <= counts[1] <= 16, counts
    assert 1 <= counts[2] <= 4, counts
    assert counts[1] > counts[0] * 1.5
    assert counts[1] > counts[2] * 2
