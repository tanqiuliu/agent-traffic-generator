"""Worker runtime: executes every scenario's schedule inside one asyncio loop.

One WorkerRuntime per worker process (or inline in the controller process for
single-worker runs). All cross-worker coordination happens at plan time: rate shares,
concurrency shares, user-pool partitions, and case-feed partitions are deterministic
functions of (worker_index, worker_count).
"""

from __future__ import annotations

import asyncio
import time
import zlib
from collections.abc import Callable
from pathlib import Path

from atg.cases.sources import CaseExhausted, CaseFeed, EmptyFeed
from atg.config.parsing import StageSpec
from atg.config.schema import Config, ScenarioConfig
from atg.engine.context import TxContext
from atg.engine.governor import ConcurrencyGovernor
from atg.engine.scheduler import ArrivalScheduler, run_closed
from atg.engine.transactions import resolve_transaction
from atg.metrics.records import (
    CHECK_FAILED,
    DROP_MAX_VUS,
    DROP_POOL_EXHAUSTED,
    DROPPED,
    ERROR,
    SUCCESS,
    TIMEOUT,
    TxRecord,
)
from atg.targets.registry import build_target
from atg.users.pool import NoUserAvailable, anonymous_pool, build_pool

EmitFn = Callable[[TxRecord], None]


class ScenarioRuntime:
    def __init__(self, config: Config, scenario: ScenarioConfig, *, worker_index: int,
                 worker_count: int, emit: EmitFn, base_dir: Path,
                 external_stop: Callable[[], bool]):
        self.scenario = scenario
        self.worker_index = worker_index
        self.worker_count = worker_count
        self.emit = emit
        self._external_stop = external_stop
        self._exhausted = False
        self._arrival_counter = 0

        self.target = build_target(config.targets[scenario.target])
        if scenario.user_pool:
            self.pool = build_pool(scenario.user_pool,
                                   config.user_pools[scenario.user_pool],
                                   worker_index, worker_count, seed=config.run.seed)
        else:
            self.pool = anonymous_pool()
        if scenario.cases:
            self.feed: CaseFeed | EmptyFeed = CaseFeed(
                scenario.cases, base_dir,
                seed=scenario.cases.sampling.seed or config.run.seed,
                worker_index=worker_index, worker_count=worker_count,
            )
        else:
            self.feed = EmptyFeed()
        self.fn = resolve_transaction(scenario.transaction)
        self.stages = scenario.load.compiled_stages()
        self.timeout = scenario.timeout_seconds()
        self.run_seed = config.run.seed
        max_vus_share = max(1, -(-scenario.load.max_vus // worker_count))  # ceil div
        self.governor = ConcurrencyGovernor(max_vus_share)
        self.sim_config = scenario.simulated_user

    def _should_stop(self) -> bool:
        return self._external_stop() or (
            self._exhausted and self.feed.on_exhausted == "stop"
        )

    async def run(self) -> None:
        try:
            if self.scenario.load.mode == "open":
                scheduler = ArrivalScheduler(
                    self.stages,
                    rate_scale=1.0 / self.worker_count,
                    burstiness=self.scenario.load.burstiness,
                    seed=self.run_seed + self.worker_index,
                    phase=self.worker_index / self.worker_count,
                )
                await scheduler.run(self._launch, self._should_stop)
                await self.governor.drain(timeout=self.timeout + 5.0)
            else:
                await run_closed(
                    self.stages,
                    concurrency_for=self._concurrency_share,
                    run_tx=self._execute,
                    should_stop=self._should_stop,
                )
        finally:
            await self.target.close()

    def _concurrency_share(self, stage: StageSpec) -> int:
        base, remainder = divmod(stage.concurrency, self.worker_count)
        return base + (1 if self.worker_index < remainder else 0)

    def _launch(self, stage: int) -> None:
        if not self.feed.has_more and self.feed.on_exhausted == "stop":
            # Corpus consumed: end the scenario cleanly rather than recording
            # arrivals that could never have run as max_vus drops.
            self._exhausted = True
            return
        if not self.governor.try_acquire():
            self.emit(TxRecord(scenario=self.scenario.name, stage=stage, outcome=DROPPED,
                               drop_reason=DROP_MAX_VUS, user_pool=self.pool.name))
            return
        asyncio.get_running_loop().create_task(self._guarded(stage))

    async def _guarded(self, stage: int) -> None:
        try:
            await self._execute(stage)
        finally:
            self.governor.release()

    async def _execute(self, stage: int) -> None:
        try:
            user = self.pool.acquire()
        except NoUserAvailable:
            self.emit(TxRecord(scenario=self.scenario.name, stage=stage, outcome=DROPPED,
                               drop_reason=DROP_POOL_EXHAUSTED, user_pool=self.pool.name))
            return
        try:
            try:
                case = self.feed.next()
            except CaseExhausted:
                self._exhausted = True
                return
            self._arrival_counter += 1
            seed = zlib.crc32(
                f"{self.run_seed}:{self.scenario.name}:{case.id}:"
                f"{case.trial}:{self._arrival_counter}".encode()
            )
            record = TxRecord(
                scenario=self.scenario.name, stage=stage, outcome=SUCCESS,
                user_id=user.id, user_pool=self.pool.name,
                case_id=case.id, case_source=case.source, seed=seed,
            )
            ctx = TxContext(
                user=user, case=case, target=self.target, scenario=self.scenario.name,
                stage=stage, seed=seed, deadline=time.monotonic() + self.timeout,
                record=record, sim_config=self.sim_config,
            )
            token = ctx._activate()
            start = time.perf_counter()
            try:
                async with asyncio.timeout(self.timeout):
                    await self.fn(ctx)
                if not all(record.checks.values()):
                    record.outcome = CHECK_FAILED
            except TimeoutError:
                record.outcome = TIMEOUT
            except asyncio.CancelledError:
                raise
            except Exception as e:
                record.outcome = ERROR
                record.error = f"{type(e).__name__}: {e}"
            finally:
                ctx._deactivate(token)
                record.duration_ms = (time.perf_counter() - start) * 1000
            self.emit(record)
        finally:
            self.pool.release(user)


class WorkerRuntime:
    def __init__(self, config: Config, *, worker_index: int, worker_count: int,
                 emit: EmitFn, base_dir: Path,
                 external_stop: Callable[[], bool] = lambda: False):
        self.runtimes = [
            ScenarioRuntime(config, scenario, worker_index=worker_index,
                            worker_count=worker_count, emit=emit, base_dir=base_dir,
                            external_stop=external_stop)
            for scenario in config.scenarios
        ]

    async def run(self) -> None:
        await asyncio.gather(*(rt.run() for rt in self.runtimes))


def worker_main(config_data: dict, base_dir: str, worker_index: int, worker_count: int,
                queue, stop_event) -> None:
    """Entry point for spawned worker processes; streams record batches to the queue."""
    from atg.config.loader import import_run_modules

    config = Config.model_validate(config_data)
    import_run_modules(config, Path(base_dir))

    buffer: list[dict] = []

    def emit(record: TxRecord) -> None:
        buffer.append(record.to_dict())

    def flush() -> None:
        if buffer:
            queue.put(("records", buffer[:]))
            buffer.clear()

    async def main() -> None:
        runtime = WorkerRuntime(
            config, worker_index=worker_index, worker_count=worker_count,
            emit=emit, base_dir=Path(base_dir),
            external_stop=stop_event.is_set,
        )

        async def flusher() -> None:
            while True:
                await asyncio.sleep(0.5)
                flush()

        flush_task = asyncio.create_task(flusher())
        try:
            await runtime.run()
        finally:
            flush_task.cancel()

    try:
        asyncio.run(main())
    finally:
        flush()
        queue.put(("done", worker_index))
