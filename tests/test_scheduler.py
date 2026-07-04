import asyncio

import pytest

from atg.config.parsing import StageSpec
from atg.engine.scheduler import ArrivalScheduler, run_closed


async def test_open_constant_rate():
    """20/s for 1s should launch ~20 arrivals with constant spacing."""
    stages = [StageSpec(duration=1.0, start_rate=20.0, end_rate=20.0)]
    launches: list[int] = []
    scheduler = ArrivalScheduler(stages)
    await scheduler.run(lambda stage: launches.append(stage), lambda: False)
    assert 17 <= len(launches) <= 23


async def test_open_multi_stage_counts():
    stages = [
        StageSpec(duration=0.5, start_rate=10.0, end_rate=10.0),
        StageSpec(duration=0.5, start_rate=40.0, end_rate=40.0),
    ]
    launches: list[int] = []
    scheduler = ArrivalScheduler(stages)
    await scheduler.run(lambda stage: launches.append(stage), lambda: False)
    stage0 = launches.count(0)
    stage1 = launches.count(1)
    assert 3 <= stage0 <= 8, stage0
    assert 15 <= stage1 <= 25, stage1


async def test_open_ramp():
    """Ramp 0 -> 40/s over 1s averages ~20/s -> ~20 arrivals."""
    stages = [StageSpec(duration=1.0, start_rate=0.0, end_rate=40.0)]
    launches: list[int] = []
    scheduler = ArrivalScheduler(stages)
    await scheduler.run(lambda stage: launches.append(stage), lambda: False)
    assert 12 <= len(launches) <= 30


async def test_open_zero_rate_stage_launches_nothing():
    stages = [StageSpec(duration=0.3, start_rate=0.0, end_rate=0.0)]
    launches: list[int] = []
    scheduler = ArrivalScheduler(stages)
    await scheduler.run(lambda stage: launches.append(stage), lambda: False)
    assert launches == []


async def test_open_poisson_mean_rate():
    stages = [StageSpec(duration=1.0, start_rate=30.0, end_rate=30.0)]
    launches: list[int] = []
    scheduler = ArrivalScheduler(stages, burstiness=1.0, seed=123)
    await scheduler.run(lambda stage: launches.append(stage), lambda: False)
    assert 15 <= len(launches) <= 50  # Poisson(30) over 1s, generous bounds


async def test_open_respects_stop():
    stages = [StageSpec(duration=5.0, start_rate=100.0, end_rate=100.0)]
    launches: list[int] = []
    stop = False

    def should_stop() -> bool:
        return stop

    async def stopper():
        nonlocal stop
        await asyncio.sleep(0.2)
        stop = True

    scheduler = ArrivalScheduler(stages)
    await asyncio.gather(
        scheduler.run(lambda stage: launches.append(stage), should_stop), stopper()
    )
    assert len(launches) < 60  # stopped early, nowhere near 500


async def test_rate_scale_halves_arrivals():
    stages = [StageSpec(duration=1.0, start_rate=20.0, end_rate=20.0)]
    launches: list[int] = []
    scheduler = ArrivalScheduler(stages, rate_scale=0.5)
    await scheduler.run(lambda stage: launches.append(stage), lambda: False)
    assert 7 <= len(launches) <= 13


async def test_closed_concurrency():
    stages = [StageSpec(duration=0.5, concurrency=3)]
    running = 0
    peak = 0
    count = 0

    async def run_tx(stage: int) -> None:
        nonlocal running, peak, count
        running += 1
        peak = max(peak, running)
        count += 1
        await asyncio.sleep(0.05)
        running -= 1

    await run_closed(stages, concurrency_for=lambda s: s.concurrency,
                     run_tx=run_tx, should_stop=lambda: False)
    assert peak == 3
    assert count == pytest.approx(30, abs=12)  # 3 loops * ~10 iterations
