from pathlib import Path

from atg.cli import main

REPO_ROOT = Path(__file__).parent.parent
QUICKSTART = REPO_ROOT / "examples" / "quickstart" / "loadtest.yaml"


def test_validate_quickstart():
    assert main(["validate", str(QUICKSTART)]) == 0


def test_plan_quickstart(capsys):
    assert main(["plan", str(QUICKSTART)]) == 0
    out = capsys.readouterr().out
    assert "victim" in out
    assert "aggressor" in out


def test_run_and_report(tmp_path):
    config = tmp_path / "mini.yaml"
    config.write_text(
        """
run: { name: mini, workers: 1 }
targets:
  t: { type: inprocess, handler: "tests.handlers:echo" }
scenarios:
  - name: mini
    target: t
    transaction: invoke
    load: { mode: open, stages: [{ rate: 10/s, duration: 0.3s }] }
"""
    )
    assert main(["run", str(config)]) == 0
    run_jsons = list(tmp_path.glob("out/*/run.json"))
    assert len(run_jsons) == 1
    assert main(["report", str(run_jsons[0])]) == 0


def test_validate_rejects_bad_config(tmp_path):
    config = tmp_path / "bad.yaml"
    config.write_text(
        """
targets:
  t: { type: inprocess, handler: "x:y" }
scenarios:
  - name: broken
    target: missing_target
    load: { stages: [{ rate: 1/s, duration: 1s }] }
"""
    )
    assert main(["validate", str(config)]) == 2
