"""F13: failure taxonomy — server errors vs hangs land in the right outcome buckets."""

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_error_and_timeout_outcomes(agent_server, tmp_path):
    agent_server.hang_seconds = 3.0
    result, records = run_config(tmp_path, {
        "targets": {
            "erroring": {"type": "http", "url": f"{agent_server.url}/api/error"},
            "hanging": {"type": "http", "url": f"{agent_server.url}/api/hang"},
        },
        "scenarios": [
            {"name": "errors", "target": "erroring", "transaction": "invoke",
             "load": {"mode": "open", "stages": [{"rate": "6/s", "duration": "1s"}]}},
            {"name": "hangs", "target": "hanging", "transaction": "invoke",
             "timeout": "300ms",
             "load": {"mode": "open", "stages": [{"rate": "6/s", "duration": "1s"}]}},
        ],
    })
    errors = scenario_summary(result, "errors")["outcomes"]
    hangs = scenario_summary(result, "hangs")["outcomes"]
    assert errors.get("error", 0) >= 4 and errors.get("success", 0) == 0, errors
    assert hangs.get("timeout", 0) >= 4 and hangs.get("success", 0) == 0, hangs
    # Error text is preserved for debugging.
    an_error = next(r for r in records if r["outcome"] == "error")
    assert "500" in an_error["error"]
    # A worker never dies from failing transactions: totals match arrivals.
    assert scenario_summary(result, "errors")["total"] >= 4
