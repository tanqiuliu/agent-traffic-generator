"""Fixtures and helpers for the functional suite (see docs/functional-tests.md)."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from atg.cli import main as cli_main
from tests.functional.mock_server import MockAgentServer

_run_counter = itertools.count()


@pytest.fixture()
def agent_server():
    server = MockAgentServer().start()
    yield server
    server.stop()


def run_config(tmp_path: Path, config: dict[str, Any]) -> tuple[dict, list[dict]]:
    """Write the config, run it through the CLI in-process, and return
    (run.json contents, transactions.jsonl records)."""
    name = f"fn-{next(_run_counter)}"
    config.setdefault("run", {})
    config["run"].setdefault("name", name)
    config["run"].setdefault("workers", 1)
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    rc = cli_main(["run", str(path)])
    assert rc == 0, f"atg run failed for {path}"
    out_dirs = sorted((tmp_path / "out").glob(f"{config['run']['name']}-*"))
    assert out_dirs, "no output directory written"
    out = out_dirs[-1]
    result = json.loads((out / "run.json").read_text())
    records = [
        json.loads(line)
        for line in (out / "transactions.jsonl").read_text().splitlines()
        if line.strip()
    ]
    return result, records


def scenario_summary(result: dict, name: str) -> dict:
    return result["summary"]["scenarios"][name]
