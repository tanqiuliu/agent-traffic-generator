"""atg replay: re-execute one recorded transaction from run artifacts."""

import json
from pathlib import Path

import pytest
import yaml

from atg.cli import main as cli_main

pytestmark = pytest.mark.functional


def _run_cli(tmp_path: Path, config: dict) -> Path:
    path = tmp_path / "run.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    assert cli_main(["run", str(path)]) == 0
    out_dirs = sorted((tmp_path / "out").iterdir())
    return out_dirs[-1]


def test_replay_specific_case(agent_server, tmp_path, capsys):
    """Replaying --tx <case_id> re-sends the exact same case input with the same
    seed, and the run dir's config copy makes it self-contained."""
    out_dir = _run_cli(tmp_path, {
        "run": {"name": "orig", "workers": 1, "seed": 42},
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{"name": "s", "target": "api", "transaction": "invoke",
                       "cases": {"sources": [{"name": "qs", "inline": [
                           {"id": "q-alpha", "input": "alpha"},
                           {"id": "q-beta", "input": "beta"},
                       ]}], "sampling": {"replacement": False, "on_exhausted": "stop"}},
                       "load": {"mode": "open",
                                "stages": [{"rate": "10/s", "duration": "2s"}]}}],
    })
    assert (out_dir / "config.yaml").exists()
    originals = [json.loads(line)
                 for line in (out_dir / "transactions.jsonl").read_text().splitlines()]
    beta = next(r for r in originals if r["case_id"] == "q-beta")
    assert beta["seed"] is not None

    before = len([r for r in agent_server.observed("/api/answer")
                  if r["body"] == "beta"])
    rc = cli_main(["replay", str(out_dir), "--tx", "q-beta"])
    assert rc == 0
    after = [r for r in agent_server.observed("/api/answer") if r["body"] == "beta"]
    assert len(after) == before + 1  # the same case input hit the wire again

    out = capsys.readouterr().out
    flat = " ".join(out.split())  # rich wraps lines to the captured terminal width
    assert "q-beta" in flat
    assert f"seed={beta['seed']}" in flat
    replayed = json.loads(out[out.index("{"):out.rindex("}") + 1])
    assert replayed["case_id"] == "q-beta"
    assert replayed["seed"] == beta["seed"]
    assert replayed["outcome"] == "success"


def test_replay_defaults_to_first_failure(agent_server, tmp_path, capsys):
    """Without --tx, replay picks the first failed record — the debugging case."""
    out_dir = _run_cli(tmp_path, {
        "run": {"name": "failing", "workers": 1},
        "targets": {"bad": {"type": "http", "url": f"{agent_server.url}/api/error"}},
        "scenarios": [{"name": "s", "target": "bad", "transaction": "invoke",
                       "cases": {"sources": [{"inline": [{"id": "boom", "input": "x"}]}],
                                 "sampling": {"replacement": False,
                                              "on_exhausted": "stop"}},
                       "load": {"mode": "open",
                                "stages": [{"rate": "10/s", "duration": "2s"}]}}],
    })
    rc = cli_main(["replay", str(out_dir)])
    assert rc == 1  # still failing on replay -> non-zero exit
    flat = " ".join(capsys.readouterr().out.split())
    assert "boom" in flat
    assert "original outcome: error" in flat


def test_replay_unknown_case_errors(agent_server, tmp_path):
    out_dir = _run_cli(tmp_path, {
        "run": {"name": "small", "workers": 1},
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{"name": "s", "target": "api", "transaction": "invoke",
                       "load": {"mode": "open",
                                "stages": [{"rate": "10/s", "duration": "0.4s"}]}}],
    })
    assert cli_main(["replay", str(out_dir), "--tx", "nope"]) == 2
