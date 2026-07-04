"""In-flight transaction cap with drop accounting (design §5.3, k6 semantics)."""

from __future__ import annotations

import asyncio
import contextlib


class ConcurrencyGovernor:
    def __init__(self, max_vus: int):
        self.max_vus = max_vus
        self.active = 0
        self._idle = asyncio.Event()
        self._idle.set()

    def try_acquire(self) -> bool:
        if self.active >= self.max_vus:
            return False
        self.active += 1
        self._idle.clear()
        return True

    def release(self) -> None:
        self.active -= 1
        if self.active <= 0:
            self._idle.set()

    async def drain(self, timeout: float) -> None:
        """Wait for all in-flight transactions to finish (bounded)."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._idle.wait(), timeout=timeout)
