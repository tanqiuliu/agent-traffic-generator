"""End-to-end runs through LoadRunner (inline single-worker mode)."""

from rich.console import Console

from atg.config.schema import Config
from atg.engine.controller import LoadRunner
from tests import handlers  # noqa: F401  (registers test transactions)

ECHO_TARGET = {"type": "inprocess", "handler": "tests.handlers:echo"}
CHAT_TARGET = {"type": "inprocess", "handler": "tests.handlers:chat"}
SLOW_TARGET = {"type": "inprocess", "handler": "tests.handlers:slow"}


def _run(tmp_path, scenarios, targets, pools=None, **run_overrides):
    config = Config.model_validate({
        "run": {"name": "test", "workers": 1, "outputs": ["json", "jsonl"],
                **run_overrides},
        "targets": targets,
        "user_pools": pools or {},
        "scenarios": scenarios,
    })
    runner = LoadRunner(config, base_dir=tmp_path, console=Console(quiet=True))
    return runner.execute()


def test_open_mode_hits_target_rate(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "echo", "target": "t", "transaction": "invoke",
          "load": {"mode": "open", "stages": [{"rate": "20/s", "duration": "1s"}]}}],
        {"t": ECHO_TARGET},
    )
    sc = result["summary"]["scenarios"]["echo"]
    assert 15 <= sc["outcomes"]["success"] <= 25
    assert "0" in sc["stages"]


def test_open_mode_multi_stage(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "stairs", "target": "t", "transaction": "invoke",
          "load": {"mode": "open", "stages": [
              {"rate": "5/s", "duration": "0.5s"},
              {"rate": "30/s", "duration": "0.5s"},
          ]}}],
        {"t": ECHO_TARGET},
    )
    stages = result["summary"]["scenarios"]["stairs"]["stages"]
    stage0 = stages["0"]["outcomes"].get("success", 0)
    stage1 = stages["1"]["outcomes"].get("success", 0)
    assert stage1 > stage0 * 2, (stage0, stage1)


def test_max_vus_drops_are_counted(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "capped", "target": "t", "transaction": "invoke", "timeout": "5s",
          "load": {"mode": "open", "max_vus": 2,
                   "stages": [{"rate": "20/s", "duration": "1s"}]}}],
        {"t": SLOW_TARGET},
    )
    sc = result["summary"]["scenarios"]["capped"]
    assert sc["arrivals_dropped"].get("max_vus", 0) >= 5
    executed = sc["total"] - sc["outcomes"].get("dropped", 0)
    assert executed <= 8  # 2 vus * (1s / 0.4s per tx) + drain


def test_closed_mode(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "closed", "target": "t", "transaction": "invoke",
          "load": {"mode": "closed",
                   "stages": [{"concurrency": 3, "duration": "0.6s"}]}}],
        {"t": ECHO_TARGET},
    )
    sc = result["summary"]["scenarios"]["closed"]
    assert sc["outcomes"]["success"] > 10  # 3 loops of instant transactions


def test_noisy_neighbor_dimensions(tmp_path):
    scenarios = [
        {"name": "victim", "target": "t", "transaction": "invoke", "user_pool": "tenant_a",
         "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "0.8s"}]}},
        {"name": "aggressor", "target": "t", "transaction": "invoke", "user_pool": "tenant_b",
         "load": {"mode": "open", "stages": [{"rate": "20/s", "duration": "0.8s"}]}},
    ]
    pools = {
        "tenant_a": {"users": [{"id": "alice"}, {"id": "bob"}]},
        "tenant_b": {"template": {"id": "b-{i}"}, "count": 5},
    }
    result = _run(tmp_path, scenarios, {"t": ECHO_TARGET}, pools=pools)
    scenarios_summary = result["summary"]["scenarios"]
    assert scenarios_summary["victim"]["user_pools"].keys() == {"tenant_a"}
    assert scenarios_summary["aggressor"]["user_pools"].keys() == {"tenant_b"}
    assert scenarios_summary["victim"]["outcomes"]["success"] >= 5
    assert scenarios_summary["aggressor"]["outcomes"]["success"] >= 10


def test_conversation_with_scripted_sim(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "convo", "target": "t", "transaction": "conversation",
          "simulated_user": {"fixed_turns": ["hi", "tell me more", "bye"]},
          "load": {"mode": "open", "stages": [{"rate": "5/s", "duration": "0.8s"}]}}],
        {"t": CHAT_TARGET},
    )
    sc = result["summary"]["scenarios"]["convo"]
    assert sc["outcomes"]["success"] >= 2
    assert sc["termination_reasons"].get("script_end", 0) >= 2
    assert sc["turns"]["p50"] == 3.0
    assert sc["ttft_ms"]["count"] > 0


def test_check_failure_flips_outcome(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "checks", "target": "t", "transaction": "test_check_fail",
          "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "0.5s"}]}}],
        {"t": ECHO_TARGET},
    )
    sc = result["summary"]["scenarios"]["checks"]
    assert sc["outcomes"].get("check_failed", 0) >= 2
    assert sc["outcomes"].get("success", 0) == 0
    assert sc["checks_failed"] >= 2


def test_timeout_outcome(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "timeouts", "target": "t", "transaction": "invoke", "timeout": "100ms",
          "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "0.5s"}]}}],
        {"t": SLOW_TARGET},
    )
    sc = result["summary"]["scenarios"]["timeouts"]
    assert sc["outcomes"].get("timeout", 0) >= 2


def test_case_exhaustion_stops_run(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "finite", "target": "t", "transaction": "invoke",
          "cases": {"sources": [{"inline": [{"input": i} for i in range(5)]}],
                    "sampling": {"replacement": False, "on_exhausted": "stop"}},
          "load": {"mode": "open", "stages": [{"rate": "50/s", "duration": "5s"}]}}],
        {"t": ECHO_TARGET},
    )
    sc = result["summary"]["scenarios"]["finite"]
    assert sc["outcomes"]["success"] == 5
    assert result["run"]["duration_s"] < 4.0  # stopped early, not after 5s


def test_exhausted_corpus_does_not_count_drops(tmp_path):
    """After the corpus is consumed, remaining scheduled arrivals must end the
    scenario — not pile up as max_vus drops while in-flight work finishes.
    (Regression: examples/realworld with a 30s stage and 5 cases logged 11
    phantom drops.)"""
    result = _run(
        tmp_path,
        [{"name": "finite", "target": "t", "transaction": "invoke", "timeout": "5s",
          "cases": {"sources": [{"inline": [{"input": i} for i in range(5)]}],
                    "sampling": {"replacement": False, "on_exhausted": "stop"}},
          "load": {"mode": "open", "max_vus": 5,
                   "stages": [{"rate": "20/s", "duration": "3s"}]}}],
        {"t": SLOW_TARGET},  # 0.4s per tx: all 5 slots busy when arrival 6 fires
    )
    sc = result["summary"]["scenarios"]["finite"]
    assert sc["outcomes"]["success"] == 5
    assert sc["outcomes"].get("dropped", 0) == 0, sc
    assert result["run"]["duration_s"] < 2.5  # ended on exhaustion, not at stage end


def test_artifacts_written(tmp_path):
    _run(
        tmp_path,
        [{"name": "echo", "target": "t", "transaction": "invoke",
          "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "0.3s"}]}}],
        {"t": ECHO_TARGET},
    )
    out_dirs = list((tmp_path / "out").iterdir())
    assert len(out_dirs) == 1
    assert (out_dirs[0] / "run.json").exists()
    assert (out_dirs[0] / "transactions.jsonl").exists()
    lines = (out_dirs[0] / "transactions.jsonl").read_text().strip().splitlines()
    assert len(lines) >= 2


def test_goodput_reported(tmp_path):
    result = _run(
        tmp_path,
        [{"name": "echo", "target": "t", "transaction": "invoke",
          "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "0.5s"}]}}],
        {"t": ECHO_TARGET},
        goodput={"ttft": "1s", "tx_latency": "5s"},
    )
    sc = result["summary"]["scenarios"]["echo"]
    assert sc["goodput"] == 1.0  # echo is instant; every tx meets the SLOs
