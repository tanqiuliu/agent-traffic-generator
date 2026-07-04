"""Run controller: spawns workers, aggregates records, writes artifacts (design §5)."""

from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
import queue as queue_mod
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from rich.console import Console

from atg.config.schema import Config
from atg.engine.worker import WorkerRuntime, worker_main
from atg.metrics.aggregate import Aggregator
from atg.metrics.exporters import MetricsStore, OTLPExporter, PrometheusExporter
from atg.metrics.records import DROPPED, SUCCESS, TxRecord

_PROGRESS_INTERVAL = 5.0


class LoadRunner:
    def __init__(self, config: Config, base_dir: Path, console: Console | None = None,
                 config_path: Path | None = None):
        self.config = config
        self.base_dir = base_dir
        self.config_path = config_path  # original YAML, copied into artifacts for replay
        self.console = console or Console()
        self.aggregator = Aggregator(goodput=config.run.goodput)
        self._jsonl: TextIO | None = None
        self._counts: dict[str, int] = {"total": 0, "success": 0, "dropped": 0, "other": 0}
        self._started = 0.0
        self._last_progress = 0.0
        self.out_dir: Path | None = None
        self._store: MetricsStore | None = None
        self._exporters: list[Any] = []
        self.ui_server: Any = None
        self._ui_state: Any = None

    # -- worker sizing --------------------------------------------------------

    def worker_count(self) -> int:
        configured = self.config.run.workers
        if configured != "auto":
            return max(1, int(configured))
        peak = 0.0
        for scenario in self.config.scenarios:
            stages = scenario.load.compiled_stages()
            if scenario.load.mode == "open":
                peak += max((max(s.start_rate, s.end_rate) for s in stages), default=0.0)
            else:
                peak += max((s.concurrency for s in stages), default=0) / 50.0
        # Budget ~100 arrivals/sec per worker process; cap at core count.
        wanted = max(1, -(-int(peak) // 100))
        return min(os.cpu_count() or 1, wanted)

    # -- record handling ------------------------------------------------------

    def _handle(self, data: dict[str, Any]) -> None:
        self.aggregator.add_dict(data)
        if self._store is not None:
            self._store.add(data)
        if self._ui_state is not None:
            self._ui_state.add(data)
        if self._jsonl is not None:
            self._jsonl.write(json.dumps(data) + "\n")
        outcome = data.get("outcome")
        self._counts["total"] += 1
        if outcome == SUCCESS:
            self._counts["success"] += 1
        elif outcome == DROPPED:
            self._counts["dropped"] += 1
        else:
            self._counts["other"] += 1
        self._maybe_progress()

    def _maybe_progress(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_progress < _PROGRESS_INTERVAL:
            return
        self._last_progress = now
        elapsed = now - self._started
        c = self._counts
        self.console.log(
            f"t+{elapsed:6.1f}s  transactions={c['total']}  success={c['success']}  "
            f"failed={c['other']}  dropped={c['dropped']}"
        )

    # -- execution ------------------------------------------------------------

    def execute(self) -> dict[str, Any]:
        run_cfg = self.config.run
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.out_dir = self.base_dir / run_cfg.output_dir / f"{run_cfg.name}-{stamp}"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        if self.config_path is not None and self.config_path.exists():
            shutil.copy(self.config_path, self.out_dir / "config.yaml")
        if "jsonl" in run_cfg.outputs:
            self._jsonl = open(  # noqa: SIM115  (closed in the finally block below)
                self.out_dir / "transactions.jsonl", "w"
            )
        self._start_exporters()
        self._start_ui()

        workers = self.worker_count()
        self.console.log(f"run {run_cfg.name!r}: {len(self.config.scenarios)} scenario(s), "
                         f"{workers} worker(s), seed={run_cfg.seed}")
        self._started = time.monotonic()
        started_at = datetime.now().isoformat(timespec="seconds")
        try:
            if workers == 1:
                asyncio.run(self._run_inline())
            else:
                self._run_multiprocess(workers)
        finally:
            if self._jsonl is not None:
                self._jsonl.close()
            for exporter in self._exporters:
                exporter.stop()
            if self._ui_state is not None:
                self._ui_state.finished = True
            if self.ui_server is not None and not (run_cfg.ui and run_cfg.ui.hold):
                self.ui_server.stop()
                self.ui_server = None
        self._maybe_progress(force=True)

        summary = self.aggregator.summary()
        result = {
            "run": {
                "name": run_cfg.name,
                "seed": run_cfg.seed,
                "workers": workers,
                "started_at": started_at,
                "duration_s": round(time.monotonic() - self._started, 3),
                "base_dir": str(self.base_dir),
            },
            "summary": summary,
        }
        if "json" in run_cfg.outputs:
            with open(self.out_dir / "run.json", "w") as f:
                json.dump(result, f, indent=2)
            self.console.log(f"artifacts written to {self.out_dir}")
        return result

    def _start_exporters(self) -> None:
        run_cfg = self.config.run
        if run_cfg.prometheus is None and run_cfg.otlp is None:
            return
        self._store = MetricsStore()
        if run_cfg.prometheus is not None:
            prom = PrometheusExporter(self._store, port=run_cfg.prometheus.port,
                                      host=run_cfg.prometheus.host)
            prom.start()
            self._exporters.append(prom)
            self.console.log(f"prometheus metrics at "
                             f"http://{run_cfg.prometheus.host}:{prom.port}/metrics")
        if run_cfg.otlp is not None:
            otlp = OTLPExporter(self._store, endpoint=run_cfg.otlp.endpoint,
                                run_name=run_cfg.name,
                                interval=run_cfg.otlp.interval_seconds())
            otlp.start()
            self._exporters.append(otlp)

    def _start_ui(self) -> None:
        if self.config.run.ui is None:
            return
        from atg.ui import UIServer, UIState

        self._ui_state = UIState(self.config.run.name)
        self.ui_server = UIServer(self._ui_state, port=self.config.run.ui.port,
                                  host=self.config.run.ui.host)
        self.ui_server.start()
        self.console.log(f"dashboard at {self.ui_server.url}")

    async def _run_inline(self) -> None:
        stopping = False

        def emit(record: TxRecord) -> None:
            self._handle(record.to_dict())

        runtime = WorkerRuntime(
            self.config, worker_index=0, worker_count=1, emit=emit,
            base_dir=self.base_dir, external_stop=lambda: stopping,
        )
        try:
            await runtime.run()
        except (KeyboardInterrupt, asyncio.CancelledError):
            stopping = True
            raise

    def _run_multiprocess(self, workers: int) -> None:
        ctx = mp.get_context("spawn")
        record_queue: Any = ctx.Queue()
        stop_event = ctx.Event()
        config_data = self.config.model_dump(mode="python")
        processes = [
            ctx.Process(
                target=worker_main,
                args=(config_data, str(self.base_dir), i, workers, record_queue, stop_event),
                daemon=True,
            )
            for i in range(workers)
        ]
        for proc in processes:
            proc.start()
        done = 0
        try:
            while done < workers:
                try:
                    kind, payload = record_queue.get(timeout=0.5)
                except queue_mod.Empty:
                    if all(not p.is_alive() for p in processes) and record_queue.empty():
                        break  # workers died without a done message
                    continue
                if kind == "records":
                    for data in payload:
                        self._handle(data)
                elif kind == "done":
                    done += 1
        except KeyboardInterrupt:
            self.console.log("interrupt received — stopping workers")
            stop_event.set()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    kind, payload = record_queue.get(timeout=0.5)
                except queue_mod.Empty:
                    if all(not p.is_alive() for p in processes):
                        break
                    continue
                if kind == "records":
                    for data in payload:
                        self._handle(data)
        finally:
            for proc in processes:
                proc.join(timeout=5)
                if proc.is_alive():
                    proc.terminate()
