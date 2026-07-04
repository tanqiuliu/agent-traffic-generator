"""Case sources: inline / JSONL / CSV / factory, with weighted sampling (design §10).

Datasets are loaded fully into memory (load-test corpora are small relative to the
traffic they generate); the feed then samples deterministically from a seeded RNG.
"""

from __future__ import annotations

import csv
import itertools
import json
import random
from pathlib import Path
from typing import Any

from atg.cases.case import EMPTY_CASE, TestCase
from atg.config.loader import resolve_ref
from atg.config.schema import CasesConfig, CaseSourceConfig


class CaseExhausted(Exception):
    """Raised when a no-replacement feed has consumed every case."""


def _get_path(item: dict[str, Any], path: str) -> Any:
    """Resolve a "$.a.b" style path against a dict."""
    if path.startswith("$."):
        path = path[2:]
    value: Any = item
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _map_item(item: dict[str, Any], mapping: dict[str, str], case_id: str,
              source: str) -> TestCase:
    if not mapping:
        case_vars = {k: v for k, v in item.items()
                     if k not in ("id", "input", "scenario", "vars")}
        case_vars.update(item.get("vars") or {})
        return TestCase(
            id=str(item.get("id", case_id)),
            input=item.get("input"),
            scenario=item.get("scenario"),
            vars=case_vars,
            source=source,
        )
    case = TestCase(id=str(item.get("id", case_id)), source=source)
    for dest, src_path in mapping.items():
        value = _get_path(item, src_path)
        if dest == "input":
            case.input = value
        elif dest == "scenario":
            case.scenario = value
        elif dest == "id":
            case.id = str(value)
        elif dest.startswith("vars."):
            case.vars[dest[5:]] = value
        else:
            case.vars[dest] = value
    return case


def load_source(cfg: CaseSourceConfig, base_dir: Path) -> list[TestCase]:
    items: list[dict[str, Any]]
    if cfg.inline is not None:
        items = cfg.inline
    elif cfg.factory is not None:
        produced = resolve_ref(cfg.factory)()
        items = [it if isinstance(it, dict) else {"input": it} for it in produced]
    else:
        assert cfg.dataset is not None
        path = Path(cfg.dataset["path"])
        if not path.is_absolute():
            path = base_dir / path
        if path.suffix == ".jsonl":
            with open(path) as f:
                items = [json.loads(line) for line in f if line.strip()]
        elif path.suffix == ".csv":
            with open(path, newline="") as f:
                items = list(csv.DictReader(f))
        else:
            raise ValueError(f"unsupported dataset format: {path.suffix} ({path})")
    return [
        _map_item(item, cfg.map, case_id=f"{cfg.name}-{i}", source=cfg.name)
        for i, item in enumerate(items)
    ]


class CaseFeed:
    """Samples cases from weighted sources; one instance per worker.

    Partitioning: without replacement, each worker takes a stride slice of every
    source so the union across workers covers the corpus exactly once. With
    replacement, workers sample independently from the full corpus with distinct
    seeds.
    """

    def __init__(self, cfg: CasesConfig, base_dir: Path, seed: int,
                 worker_index: int = 0, worker_count: int = 1):
        self._cfg = cfg
        self._rng = random.Random(f"{seed}:{worker_index}")
        pools: list[list[TestCase]] = []
        weights: list[float] = []
        for source_cfg in cfg.sources:
            cases = load_source(source_cfg, base_dir)
            cases = [
                TestCase(id=f"{c.id}#t{t}" if cfg.trials > 1 else c.id, input=c.input,
                         scenario=c.scenario, vars=dict(c.vars), source=c.source, trial=t)
                for c in cases
                for t in range(cfg.trials)
            ]
            if cfg.sampling.order == "shuffle":
                random.Random(f"{seed}:{source_cfg.name}").shuffle(cases)
            if not cfg.sampling.replacement:
                cases = cases[worker_index::worker_count]
            if cases:
                pools.append(cases)
                weights.append(source_cfg.weight)
        if not pools:
            raise ValueError("no cases loaded from any source")
        self._pools = pools
        self._weights = weights
        self._iters = [itertools.cycle(p) if cfg.sampling.replacement else iter(p)
                       for p in pools]
        # Remaining-case counter (no-replacement feeds only) lets the engine stop
        # launching the moment the corpus is consumed instead of on a failed next().
        self._remaining = None if cfg.sampling.replacement else sum(len(p) for p in pools)

    @property
    def has_more(self) -> bool:
        return self._remaining is None or self._remaining > 0

    def next(self) -> TestCase:
        """Return the next case; raises CaseExhausted when a no-replacement feed is dry."""
        order = self._rng.choices(range(len(self._pools)), weights=self._weights, k=1) \
            if len(self._pools) > 1 else [0]
        candidates = order + [i for i in range(len(self._pools)) if i not in order]
        for idx in candidates:
            if self._cfg.sampling.order == "random" and self._cfg.sampling.replacement:
                return self._rng.choice(self._pools[idx])
            try:
                case = next(self._iters[idx])
            except StopIteration:
                continue
            if self._remaining is not None:
                self._remaining -= 1
            return case
        raise CaseExhausted()

    @property
    def on_exhausted(self) -> str:
        return self._cfg.sampling.on_exhausted


class EmptyFeed:
    """Feed for scenarios with no case config: yields an empty case forever."""

    on_exhausted = "hold"
    has_more = True

    def next(self) -> TestCase:
        return EMPTY_CASE
