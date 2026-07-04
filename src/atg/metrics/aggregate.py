"""Aggregation of transaction records into the run summary (design §11)."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

from atg.config.schema import GoodputConfig
from atg.metrics.records import DROPPED, SUCCESS, TxRecord

PERCENTILES = (50, 90, 95, 99)


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return math.nan
    k = (len(sorted_values) - 1) * pct / 100.0
    lower = math.floor(k)
    upper = math.ceil(k)
    if lower == upper:
        return sorted_values[lower]
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * (k - lower)


def _distribution(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"count": 0, "mean": None, "max": None,
                **{f"p{p}": None for p in PERCENTILES}}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "mean": round(sum(ordered) / len(ordered), 3),
        "max": round(ordered[-1], 3),
        **{f"p{p}": round(percentile(ordered, p), 3) for p in PERCENTILES},
    }


class _Bucket:
    def __init__(self) -> None:
        self.outcomes: Counter[str] = Counter()
        self.drop_reasons: Counter[str] = Counter()
        self.termination_reasons: Counter[str] = Counter()
        self.latencies_ms: list[float] = []
        self.ttfts_ms: list[float] = []
        self.turns: list[int] = []
        self.checks_failed = 0
        self.goodput_met = 0
        self.first_ts: float | None = None
        self.last_ts: float | None = None

    def add(self, rec: TxRecord, goodput: GoodputConfig | None) -> None:
        self.outcomes[rec.outcome] += 1
        if rec.drop_reason:
            self.drop_reasons[rec.drop_reason] += 1
        if rec.termination_reason:
            self.termination_reasons[rec.termination_reason] += 1
        if rec.outcome == DROPPED:
            return
        self.first_ts = rec.ts if self.first_ts is None else min(self.first_ts, rec.ts)
        self.last_ts = rec.ts if self.last_ts is None else max(self.last_ts, rec.ts)
        self.latencies_ms.append(rec.duration_ms)
        if rec.ttft_ms is not None:
            self.ttfts_ms.append(rec.ttft_ms)
        if rec.turns:
            self.turns.append(rec.turns)
        self.checks_failed += sum(1 for ok in rec.checks.values() if not ok)
        if goodput is not None and rec.outcome == SUCCESS and self._meets_slo(rec, goodput):
            self.goodput_met += 1

    @staticmethod
    def _meets_slo(rec: TxRecord, goodput: GoodputConfig) -> bool:
        # A TTFT SLO only applies to transactions that streamed (have a TTFT sample);
        # non-streaming transactions are judged on tx_latency alone.
        ttft_slo = goodput.ttft_seconds()
        latency_slo = goodput.tx_latency_seconds()
        if ttft_slo is not None and rec.ttft_ms is not None and rec.ttft_ms > ttft_slo * 1000:
            return False
        return not (latency_slo is not None and rec.duration_ms > latency_slo * 1000)

    def summary(self, goodput: GoodputConfig | None) -> dict[str, Any]:
        executed = sum(self.outcomes.values()) - self.outcomes[DROPPED]
        elapsed = ((self.last_ts - self.first_ts)
                   if self.first_ts is not None and self.last_ts is not None else 0.0)
        out: dict[str, Any] = {
            "total": sum(self.outcomes.values()),
            "outcomes": dict(self.outcomes),
            "achieved_tps": round(executed / elapsed, 3) if elapsed > 0 else None,
            "latency_ms": _distribution(self.latencies_ms),
            "arrivals_dropped": dict(self.drop_reasons),
            "checks_failed": self.checks_failed,
        }
        if self.ttfts_ms:
            out["ttft_ms"] = _distribution(self.ttfts_ms)
        if self.turns:
            out["turns"] = _distribution([float(t) for t in self.turns])
            out["termination_reasons"] = dict(self.termination_reasons)
        if goodput is not None and executed > 0:
            out["goodput"] = round(self.goodput_met / executed, 4)
        return out


class Aggregator:
    """Aggregates TxRecords by scenario, stage, and user pool."""

    def __init__(self, goodput: GoodputConfig | None = None):
        self._goodput = goodput
        self._by_scenario: dict[str, _Bucket] = defaultdict(_Bucket)
        self._by_stage: dict[tuple[str, int], _Bucket] = defaultdict(_Bucket)
        self._by_pool: dict[tuple[str, str], _Bucket] = defaultdict(_Bucket)
        self.total = 0

    def add(self, rec: TxRecord) -> None:
        self.total += 1
        self._by_scenario[rec.scenario].add(rec, self._goodput)
        self._by_stage[(rec.scenario, rec.stage)].add(rec, self._goodput)
        if rec.user_pool:
            self._by_pool[(rec.scenario, rec.user_pool)].add(rec, self._goodput)

    def add_dict(self, data: dict[str, Any]) -> None:
        self.add(TxRecord(**{k: v for k, v in data.items() if k in TxRecord.__dataclass_fields__}))

    def summary(self) -> dict[str, Any]:
        scenarios: dict[str, Any] = {}
        for name, bucket in self._by_scenario.items():
            stages = {
                str(stage): b.summary(self._goodput)
                for (scenario, stage), b in sorted(self._by_stage.items())
                if scenario == name
            }
            pools = {
                pool: b.summary(self._goodput)
                for (scenario, pool), b in sorted(self._by_pool.items())
                if scenario == name
            }
            entry = bucket.summary(self._goodput)
            entry["stages"] = stages
            if pools:
                entry["user_pools"] = pools
            scenarios[name] = entry
        return {"total_transactions": self.total, "scenarios": scenarios}
