"""F10: dataset-driven cases reach the wire exactly as configured."""

import json

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_dataset_replayed_exactly_once(agent_server, tmp_path):
    """A 6-row JSONL corpus with replacement=false: the server receives exactly
    those 6 inputs, each once, and the run stops early on exhaustion."""
    corpus = [{"input": f"question-{i}"} for i in range(6)]
    dataset = tmp_path / "corpus.jsonl"
    dataset.write_text("\n".join(json.dumps(row) for row in corpus))

    result, records = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{
            "name": "corpus", "target": "api", "transaction": "invoke",
            "cases": {
                "sources": [{"name": "qs", "dataset": {"path": "corpus.jsonl"}}],
                "sampling": {"order": "shuffle", "seed": 9,
                             "replacement": False, "on_exhausted": "stop"},
            },
            "load": {"mode": "open", "stages": [{"rate": "20/s", "duration": "5s"}]},
        }],
    })
    seen = [r["body"] for r in agent_server.observed("/api/answer")]
    assert sorted(seen) == sorted(row["input"] for row in corpus)  # each exactly once
    assert scenario_summary(result, "corpus")["outcomes"]["success"] == 6
    assert result["run"]["duration_s"] < 4.0  # exhausted early, well before 5s
    assert {r["case_source"] for r in records} == {"qs"}


def test_weighted_mix_reaches_target(agent_server, tmp_path):
    """Two sources weighted 4:1 — the server-observed mix should lean heavily to
    the weighted source."""
    _, _ = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [{
            "name": "mix", "target": "api", "transaction": "invoke",
            "cases": {"sources": [
                {"name": "heavy", "weight": 4, "inline": [{"input": "heavy"}]},
                {"name": "light", "weight": 1, "inline": [{"input": "light"}]},
            ]},
            "load": {"mode": "open", "stages": [{"rate": "20/s", "duration": "1.5s"}]},
        }],
    })
    seen = [r["body"] for r in agent_server.observed("/api/answer")]
    heavy = seen.count("heavy")
    light = seen.count("light")
    assert heavy + light >= 20
    assert heavy > light * 2, (heavy, light)  # expected ratio 4:1, generous bound
