"""Metrics exporters: Prometheus scrape endpoint and OTLP/HTTP push (design §11).

Both are dependency-free: Prometheus uses the text exposition format over a
stdlib HTTP server; OTLP uses the OTLP/HTTP JSON encoding via httpx. Exporters
receive every transaction record from the controller (single writer) and are
read/pushed from background threads, so state is lock-guarded.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

DURATION_BUCKETS = [0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0]
TTFT_BUCKETS = [0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0]


class _Histogram:
    def __init__(self, bounds: list[float]):
        self.bounds = bounds
        self.bucket_counts = [0] * (len(bounds) + 1)  # +Inf bucket last
        self.total = 0.0
        self.count = 0

    def observe(self, value: float) -> None:
        self.count += 1
        self.total += value
        for i, bound in enumerate(self.bounds):
            if value <= bound:
                self.bucket_counts[i] += 1
                return
        self.bucket_counts[-1] += 1

    def cumulative(self) -> list[int]:
        out, running = [], 0
        for c in self.bucket_counts:
            running += c
            out.append(running)
        return out


class MetricsStore:
    """Shared aggregate state consumed by both exporters."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.transactions: dict[tuple[str, str], int] = defaultdict(int)   # (scenario, outcome)
        self.drops: dict[tuple[str, str], int] = defaultdict(int)          # (scenario, reason)
        self.checks_failed: dict[str, int] = defaultdict(int)              # scenario
        self.durations: dict[str, _Histogram] = {}
        self.ttfts: dict[str, _Histogram] = {}
        self.started_ns = time.time_ns()

    def add(self, record: dict[str, Any]) -> None:
        scenario = record.get("scenario", "")
        with self.lock:
            self.transactions[(scenario, record.get("outcome", ""))] += 1
            if record.get("drop_reason"):
                self.drops[(scenario, record["drop_reason"])] += 1
                return
            hist = self.durations.setdefault(scenario, _Histogram(DURATION_BUCKETS))
            hist.observe(record.get("duration_ms", 0.0) / 1000.0)
            if record.get("ttft_ms") is not None:
                self.ttfts.setdefault(scenario, _Histogram(TTFT_BUCKETS)) \
                    .observe(record["ttft_ms"] / 1000.0)
            checks = record.get("checks") or {}
            failed = sum(1 for ok in checks.values() if not ok)
            if failed:
                self.checks_failed[scenario] += failed


# --- Prometheus -------------------------------------------------------------------


def _prom_labels(**labels: str) -> str:
    inner = ",".join(f'{k}="{v}"' for k, v in labels.items())
    return "{" + inner + "}"


def render_prometheus(store: MetricsStore) -> str:
    lines: list[str] = []
    with store.lock:
        lines.append("# TYPE atg_transactions_total counter")
        for (scenario, outcome), count in sorted(store.transactions.items()):
            lines.append(
                f"atg_transactions_total{_prom_labels(scenario=scenario, outcome=outcome)}"
                f" {count}"
            )
        lines.append("# TYPE atg_arrivals_dropped_total counter")
        for (scenario, reason), count in sorted(store.drops.items()):
            lines.append(
                f"atg_arrivals_dropped_total{_prom_labels(scenario=scenario, reason=reason)}"
                f" {count}"
            )
        lines.append("# TYPE atg_checks_failed_total counter")
        for scenario, count in sorted(store.checks_failed.items()):
            lines.append(f"atg_checks_failed_total{_prom_labels(scenario=scenario)} {count}")
        for name, hists in (("atg_transaction_duration_seconds", store.durations),
                            ("atg_ttft_seconds", store.ttfts)):
            lines.append(f"# TYPE {name} histogram")
            for scenario, hist in sorted(hists.items()):
                cumulative = hist.cumulative()
                for bound, count in zip(hist.bounds, cumulative, strict=False):
                    lines.append(
                        f"{name}_bucket{_prom_labels(scenario=scenario, le=str(bound))}"
                        f" {count}"
                    )
                lines.append(
                    f'{name}_bucket{_prom_labels(scenario=scenario, le="+Inf")}'
                    f" {cumulative[-1]}"
                )
                lines.append(f"{name}_sum{_prom_labels(scenario=scenario)}"
                             f" {round(hist.total, 6)}")
                lines.append(f"{name}_count{_prom_labels(scenario=scenario)} {hist.count}")
    return "\n".join(lines) + "\n"


class PrometheusExporter:
    """Serves /metrics on a background thread for the duration of the run."""

    def __init__(self, store: MetricsStore, port: int, host: str = "127.0.0.1"):
        self.store = store
        exporter = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path != "/metrics":
                    self.send_response(404)
                    self.end_headers()
                    return
                data = render_prometheus(exporter.store).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._httpd = ThreadingHTTPServer((host, port), Handler)
        self.port = self._httpd.server_address[1]

    def start(self) -> None:
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


# --- OTLP/HTTP (JSON encoding) ------------------------------------------------------


def _attrs(**kv: str) -> list[dict[str, Any]]:
    return [{"key": k, "value": {"stringValue": v}} for k, v in kv.items()]


def render_otlp(store: MetricsStore, run_name: str) -> dict[str, Any]:
    now_ns = time.time_ns()
    with store.lock:
        def sum_metric(name: str, points: dict[tuple[str, str], int],
                       label: str) -> dict[str, Any]:
            return {
                "name": name,
                "sum": {
                    "aggregationTemporality": 2,  # cumulative
                    "isMonotonic": True,
                    "dataPoints": [
                        {"asInt": str(count),
                         "startTimeUnixNano": str(store.started_ns),
                         "timeUnixNano": str(now_ns),
                         "attributes": _attrs(scenario=scenario, **{label: value})}
                        for (scenario, value), count in sorted(points.items())
                    ],
                },
            }

        def histogram_metric(name: str, hists: dict[str, _Histogram]) -> dict[str, Any]:
            return {
                "name": name,
                "unit": "s",
                "histogram": {
                    "aggregationTemporality": 2,
                    "dataPoints": [
                        {"startTimeUnixNano": str(store.started_ns),
                         "timeUnixNano": str(now_ns),
                         "count": str(hist.count),
                         "sum": hist.total,
                         "bucketCounts": [str(c) for c in hist.bucket_counts],
                         "explicitBounds": hist.bounds,
                         "attributes": _attrs(scenario=scenario)}
                        for scenario, hist in sorted(hists.items())
                    ],
                },
            }

        metrics = [
            sum_metric("atg.transactions", store.transactions, "outcome"),
            sum_metric("atg.arrivals.dropped", store.drops, "reason"),
            histogram_metric("atg.transaction.duration", store.durations),
            histogram_metric("atg.ttft", store.ttfts),
        ]
    return {
        "resourceMetrics": [{
            "resource": {"attributes": _attrs(**{"service.name": "atg",
                                                 "atg.run": run_name})},
            "scopeMetrics": [{"scope": {"name": "atg"}, "metrics": metrics}],
        }],
    }


class OTLPExporter:
    """Pushes cumulative metrics to an OTLP/HTTP collector on an interval, plus a
    final flush at close."""

    def __init__(self, store: MetricsStore, endpoint: str, run_name: str,
                 interval: float = 10.0):
        self.store = store
        self.endpoint = endpoint.rstrip("/")
        self.run_name = run_name
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.errors = 0

    def _push(self) -> None:
        payload = render_otlp(self.store, self.run_name)
        try:
            httpx.post(f"{self.endpoint}/v1/metrics", json=payload,
                       headers={"Content-Type": "application/json"}, timeout=10.0)
        except httpx.HTTPError:
            self.errors += 1  # exporting must never take down the run

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._push()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._push()  # final flush
