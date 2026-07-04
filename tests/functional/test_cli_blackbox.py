"""F11/F12: the true CLI contract via subprocess, including multiprocess workers."""

import json
import subprocess
import sys

import pytest
import yaml

pytestmark = pytest.mark.functional


def _atg(*args, cwd=None, timeout=90):
    return subprocess.run(
        [sys.executable, "-m", "atg.cli", *args],
        capture_output=True, text=True, cwd=cwd, timeout=timeout,
    )


def test_multiprocess_run_covers_all_partitions(agent_server, tmp_path):
    """workers=2 through the real CLI: rate is sharded and the user pool is
    partitioned; seeing every user's header at the server proves both workers ran."""
    config = {
        "run": {"name": "mp", "workers": 2},
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "user_pools": {"pool": {
            "template": {"id": "u{i}", "credentials": {"headers": {"x-user": "u{i}"}}},
            "count": 4,
        }},
        "scenarios": [{
            "name": "spread", "target": "api", "user_pool": "pool",
            "transaction": "invoke",
            "load": {"mode": "open", "stages": [{"rate": "16/s", "duration": "1.5s"}]},
        }],
    }
    path = tmp_path / "mp.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    proc = _atg("run", str(path))
    assert proc.returncode == 0, proc.stderr

    seen_users = {r["x_user"] for r in agent_server.observed("/api/answer")}
    assert seen_users == {"u0", "u1", "u2", "u3"}  # both workers' partitions active

    run_json = next((tmp_path / "out").glob("mp-*/run.json"))
    result = json.loads(run_json.read_text())
    assert result["run"]["workers"] == 2
    success = result["summary"]["scenarios"]["spread"]["outcomes"]["success"]
    assert 16 <= success <= 30, success  # ~24 expected; slack for process startup


def test_validate_and_plan_exit_codes(tmp_path):
    good = tmp_path / "good.yaml"
    good.write_text(yaml.safe_dump({
        "targets": {"t": {"type": "http", "url": "http://localhost:1/x"}},
        "scenarios": [{"name": "s", "target": "t", "transaction": "invoke",
                       "load": {"mode": "open",
                                "stages": [{"rate": "1/s", "duration": "1s"}]}}],
    }))
    assert _atg("validate", str(good)).returncode == 0
    plan = _atg("plan", str(good))
    assert plan.returncode == 0
    assert "s" in plan.stdout

    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({
        "targets": {"t": {"type": "http", "url": "http://localhost:1/x"}},
        "scenarios": [{"name": "s", "target": "nope",
                       "load": {"stages": [{"rate": "1/s", "duration": "1s"}]}}],
    }))
    assert _atg("validate", str(bad)).returncode == 2


def test_report_rerenders_from_artifacts(agent_server, tmp_path):
    config = tmp_path / "r.yaml"
    config.write_text(yaml.safe_dump({
        "run": {"name": "rep"},
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{"name": "s", "target": "api", "transaction": "invoke",
                       "load": {"mode": "open",
                                "stages": [{"rate": "10/s", "duration": "0.5s"}]}}],
    }))
    assert _atg("run", str(config)).returncode == 0
    run_json = next((tmp_path / "out").glob("rep-*/run.json"))
    report = _atg("report", str(run_json))
    assert report.returncode == 0
    assert "transactions" in report.stdout
