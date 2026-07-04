"""Aggregated live state feeding the dashboard (design §15.1).

The controller pushes every transaction record in; the UI server reads JSON
snapshots out. Per-second buckets provide the rate/latency timeseries; overall
percentiles use a bounded reservoir so long soaks stay O(1) in memory.
"""

from __future__ import annotations

import random
import threading
import time
from collections import OrderedDict, defaultdict
from typing import Any

from atg.metrics.aggregate import percentile

_SERIES_SECONDS = 180
_RESERVOIR = 4000


class _ScenarioState:
    def __init__(self) -> None:
        self.outcomes: dict[str, int] = defaultdict(int)
        self.drops: dict[str, int] = defaultdict(int)
        self.latencies: list[float] = []
        self.ttfts: list[float] = []
        self.seen = 0
        self.buckets: OrderedDict[int, dict[str, Any]] = OrderedDict()
        self.rng = random.Random(0)

    def bucket(self, second: int) -> dict[str, Any]:
        bucket = self.buckets.get(second)
        if bucket is None:
            bucket = {"t": second, "ok": 0, "fail": 0, "drop": 0, "lat": []}
            self.buckets[second] = bucket
            while len(self.buckets) > _SERIES_SECONDS:
                self.buckets.popitem(last=False)
        return bucket

    def observe(self, value: float, samples: list[float]) -> None:
        if len(samples) < _RESERVOIR:
            samples.append(value)
        else:  # reservoir sampling keeps percentiles honest on long runs
            self.seen += 1
            slot = self.rng.randrange(self.seen + _RESERVOIR)
            if slot < _RESERVOIR:
                samples[slot] = value


class UIState:
    def __init__(self, run_name: str):
        self.run_name = run_name
        self.started = time.time()
        self.finished = False
        self._lock = threading.Lock()
        self._scenarios: dict[str, _ScenarioState] = defaultdict(_ScenarioState)

    def add(self, record: dict[str, Any]) -> None:
        scenario = record.get("scenario", "")
        second = int(record.get("ts") or time.time())
        with self._lock:
            state = self._scenarios[scenario]
            outcome = record.get("outcome", "")
            state.outcomes[outcome] += 1
            bucket = state.bucket(second)
            if outcome == "dropped":
                state.drops[record.get("drop_reason") or "unknown"] += 1
                bucket["drop"] += 1
                return
            if outcome == "success":
                bucket["ok"] += 1
            else:
                bucket["fail"] += 1
            latency_ms = record.get("duration_ms", 0.0)
            bucket["lat"].append(latency_ms)
            state.observe(latency_ms, state.latencies)
            if record.get("ttft_ms") is not None:
                state.observe(record["ttft_ms"], state.ttfts)

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            scenarios = {}
            for name, state in sorted(self._scenarios.items()):
                series = [
                    {"t": b["t"], "ok": b["ok"], "fail": b["fail"], "drop": b["drop"],
                     "p95": round(percentile(sorted(b["lat"]), 95), 1) if b["lat"] else None}
                    for b in state.buckets.values()
                ]
                latencies = sorted(state.latencies)
                ttfts = sorted(state.ttfts)
                recent = [b for b in state.buckets.values() if b["t"] >= now - 10]
                recent_tx = sum(b["ok"] + b["fail"] for b in recent)
                scenarios[name] = {
                    "outcomes": dict(state.outcomes),
                    "drops": dict(state.drops),
                    "achieved_tps": round(recent_tx / max(1, len(recent)), 2),
                    "latency_ms": {
                        "p50": round(percentile(latencies, 50), 1) if latencies else None,
                        "p95": round(percentile(latencies, 95), 1) if latencies else None,
                        "p99": round(percentile(latencies, 99), 1) if latencies else None,
                    },
                    "ttft_ms": {
                        "p50": round(percentile(ttfts, 50), 1),
                        "p95": round(percentile(ttfts, 95), 1),
                    } if ttfts else None,
                    "series": series,
                }
            return {
                "run": self.run_name,
                "state": "finished" if self.finished else "running",
                "elapsed": round(now - self.started, 1),
                "scenarios": scenarios,
            }
