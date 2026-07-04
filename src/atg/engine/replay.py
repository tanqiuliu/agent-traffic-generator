"""Replay a single recorded transaction from a run's artifacts (design §12).

`atg replay <run_dir>` re-executes one transaction — same scenario, same case,
same user identity, same per-execution seed — so any single failure from a load
run can be reproduced in isolation.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from atg.cases.case import EMPTY_CASE, TestCase
from atg.cases.sources import load_source
from atg.config.loader import import_run_modules, load_config
from atg.config.schema import Config, ScenarioConfig
from atg.engine.context import TxContext
from atg.engine.transactions import resolve_transaction
from atg.metrics.records import CHECK_FAILED, ERROR, SUCCESS, TIMEOUT, TxRecord
from atg.targets.registry import build_target
from atg.users.pool import build_users
from atg.users.user import User


@dataclass
class ReplaySelection:
    record: dict[str, Any]
    config: Config
    base_dir: Path


def load_run_artifacts(run_dir: str | Path, *, case_id: str | None = None,
                       config_path: str | Path | None = None) -> ReplaySelection:
    """Load run artifacts and pick the record to replay.

    Selection: the record matching --tx <case_id> if given; otherwise the first
    non-success record (replaying failures is the common case); otherwise the
    first record.
    """
    run_dir = Path(run_dir)
    run_meta = json.loads((run_dir / "run.json").read_text())["run"]
    records = [
        json.loads(line)
        for line in (run_dir / "transactions.jsonl").read_text().splitlines()
        if line.strip()
    ]
    records = [r for r in records if r.get("outcome") != "dropped"]
    if not records:
        raise ValueError(f"no executed transactions recorded in {run_dir}")

    if case_id is not None:
        matches = [r for r in records if r.get("case_id") == case_id]
        if not matches:
            raise ValueError(f"no record with case id {case_id!r} in {run_dir}")
        record = matches[0]
    else:
        record = next((r for r in records if r.get("outcome") != "success"), records[0])

    if config_path is None:
        config_path = run_dir / "config.yaml"
        if not config_path.exists():
            raise ValueError(
                f"{config_path} not found — pass --config with the original run config"
            )
    config = load_config(config_path)
    base_dir = Path(run_meta.get("base_dir") or Path(config_path).parent)
    return ReplaySelection(record=record, config=config, base_dir=base_dir)


def _find_case(scenario: ScenarioConfig, base_dir: Path, case_id: str) -> TestCase:
    if scenario.cases is None:
        return EMPTY_CASE
    base_id, _, trial_suffix = case_id.partition("#t")
    trial = int(trial_suffix) if trial_suffix else 0
    for source_cfg in scenario.cases.sources:
        for case in load_source(source_cfg, base_dir):
            if case.id == base_id:
                return TestCase(id=case_id, input=case.input, scenario=case.scenario,
                                vars=dict(case.vars), source=case.source, trial=trial)
    raise ValueError(f"case {case_id!r} not found in scenario {scenario.name!r} sources")


def _find_user(config: Config, scenario: ScenarioConfig, user_id: str) -> User:
    if scenario.user_pool is None:
        return User(id=user_id or "default")
    users = build_users(scenario.user_pool, config.user_pools[scenario.user_pool])
    for user in users:
        if user.id == user_id:
            return user
    raise ValueError(f"user {user_id!r} not found in pool {scenario.user_pool!r}")


async def replay_transaction(selection: ReplaySelection) -> TxRecord:
    """Re-execute the selected transaction; returns the fresh record."""
    record = selection.record
    config = selection.config
    import_run_modules(config, selection.base_dir)

    scenario = next(
        (s for s in config.scenarios if s.name == record["scenario"]), None)
    if scenario is None:
        raise ValueError(f"scenario {record['scenario']!r} not in config")

    target = build_target(config.targets[scenario.target])
    user = _find_user(config, scenario, record.get("user_id", ""))
    case = _find_case(scenario, selection.base_dir, record.get("case_id", "_empty"))
    fn = resolve_transaction(scenario.transaction)
    timeout = scenario.timeout_seconds()

    fresh = TxRecord(
        scenario=scenario.name, stage=record.get("stage", 0), outcome=SUCCESS,
        user_id=user.id, user_pool=scenario.user_pool or "default",
        case_id=case.id, case_source=case.source, seed=record.get("seed"),
    )
    ctx = TxContext(
        user=user, case=case, target=target, scenario=scenario.name,
        stage=fresh.stage, seed=record.get("seed") or 0,
        deadline=time.monotonic() + timeout, record=fresh,
        sim_config=scenario.simulated_user,
    )
    token = ctx._activate()
    start = time.perf_counter()
    try:
        async with asyncio.timeout(timeout):
            await fn(ctx)
        if not all(fresh.checks.values()):
            fresh.outcome = CHECK_FAILED
    except TimeoutError:
        fresh.outcome = TIMEOUT
    except Exception as e:
        fresh.outcome = ERROR
        fresh.error = f"{type(e).__name__}: {e}"
    finally:
        ctx._deactivate(token)
        fresh.duration_ms = (time.perf_counter() - start) * 1000
        await target.close()
    return fresh
