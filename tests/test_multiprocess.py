"""Multiprocess controller path: rate sharding across spawned workers."""

from pathlib import Path

from rich.console import Console

from atg.config.loader import load_config
from atg.engine.controller import LoadRunner

DATA_DIR = Path(__file__).parent / "data"


def test_two_worker_run(tmp_path):
    config = load_config(DATA_DIR / "mp_config.yaml")
    config.run.output_dir = str(tmp_path)
    runner = LoadRunner(config, base_dir=DATA_DIR, console=Console(quiet=True))
    result = runner.execute()
    assert result["run"]["workers"] == 2
    sc = result["summary"]["scenarios"]["spread"]
    # 20/s for 1s split across 2 workers; allow slack for process startup skew.
    assert 12 <= sc["outcomes"]["success"] <= 28, sc["outcomes"]
