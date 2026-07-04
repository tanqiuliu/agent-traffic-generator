"""Arrival scheduling: the open-model heart of the engine (design §5.2–5.3).

Open mode schedules arrivals from ideal timestamps (never from ``now``), so pacing
does not drift with launch overhead; if the loop falls behind it catches up by
launching back-to-back, which is the correct open-model behavior.

For time-varying (ramp) stages, the next arrival is found by integrating the rate
function until one arrival-unit accumulates (``∫ r(t) dt = X``), which is exact for
linear ramps — using the instantaneous rate would produce absurd gaps near a ramp's
zero end. ``X = 1`` gives constant spacing; drawing X from a unit-mean gamma gives
Poisson (burstiness=1) or smoother/burstier processes.
"""

from __future__ import annotations

import asyncio
import math
import random
from collections.abc import Awaitable, Callable

from atg.config.parsing import StageSpec

# Max sleep slice so stop requests are noticed promptly.
_TICK = 0.2


class ArrivalScheduler:
    def __init__(self, stages: list[StageSpec], *, rate_scale: float = 1.0,
                 burstiness: float = 0.0, seed: int = 0, phase: float = 0.0):
        """``rate_scale`` is this worker's share of the total rate (1/worker_count).
        ``phase`` in [0, 1) staggers the first arrival across workers."""
        self._stages = stages
        self._rate_scale = rate_scale
        self._burstiness = burstiness
        self._rng = random.Random(seed)
        self._phase = phase

    def _draw_unit(self) -> float:
        """One arrival-unit: 1.0 for constant spacing, unit-mean gamma otherwise."""
        if self._burstiness <= 0:
            return 1.0
        return self._rng.gammavariate(self._burstiness, 1.0 / self._burstiness)

    def _delta_to_next(self, stage: StageSpec, tau: float, units: float) -> float:
        """Time from stage-offset ``tau`` until ``units`` arrival-units accumulate
        under this stage's (possibly ramping) rate. Returns inf if they never do."""
        r0 = max(stage.rate_at(tau), 0.0) * self._rate_scale
        slope = 0.0
        if stage.duration > 0:
            slope = (stage.end_rate - stage.start_rate) / stage.duration * self._rate_scale
        if r0 <= 1e-12 and slope <= 1e-12:
            return math.inf
        if units <= 0:
            return 0.0
        if abs(slope) < 1e-12:
            return units / r0
        # Solve r0*d + slope*d^2/2 = units for d.
        disc = r0 * r0 + 2.0 * slope * units
        if disc <= 0:
            return math.inf  # ramping down; rate hits zero before accumulating
        return (math.sqrt(disc) - r0) / slope

    async def run(self, launch: Callable[[int], None],
                  should_stop: Callable[[], bool]) -> None:
        loop = asyncio.get_running_loop()
        stage_start = loop.time()
        first_arrival = True
        for index, stage in enumerate(self._stages):
            stage_end = stage_start + stage.duration
            units = self._phase if first_arrival else self._draw_unit()
            pending = stage_start + self._delta_to_next(stage, 0.0, units)
            while not should_stop():
                now = loop.time()
                if now >= stage_end or pending >= stage_end:
                    break
                if now + 1e-4 >= pending:
                    launch(index)
                    first_arrival = False
                    # Advance from the ideal arrival time, not from now(): drift-free.
                    pending += self._delta_to_next(
                        stage, pending - stage_start, self._draw_unit()
                    )
                else:
                    await asyncio.sleep(min(pending - now, _TICK))
            # Idle out the remainder of the stage (zero-rate tail, early pending cutoff).
            while not should_stop():
                remaining = stage_end - loop.time()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(remaining, _TICK))
            stage_start = stage_end


async def run_closed(stages: list[StageSpec], *,
                     concurrency_for: Callable[[StageSpec], int],
                     run_tx: Callable[[int], Awaitable[None]],
                     should_stop: Callable[[], bool]) -> None:
    """Closed model: per stage, N loops each running transactions back-to-back."""
    loop = asyncio.get_running_loop()
    for index, stage in enumerate(stages):
        stage_end = loop.time() + stage.duration

        async def worker_loop(stage_index: int, end: float) -> None:
            while loop.time() < end and not should_stop():
                await run_tx(stage_index)

        count = concurrency_for(stage)
        if count <= 0:
            # This worker has no share of this stage's concurrency; idle through it.
            while loop.time() < stage_end and not should_stop():
                await asyncio.sleep(_TICK)
            continue
        tasks = [asyncio.create_task(worker_loop(index, stage_end)) for _ in range(count)]
        await asyncio.gather(*tasks)
