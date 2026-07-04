"""In-process target: wraps an async Python callable as an agent (design §8).

Two handler shapes are supported:
- request/response: ``async def handler(input) -> Any``
- conversational:   ``async def handler(messages: list[dict]) -> str | AsyncIterator[str]``
  (receives the full transcript, returns the agent's reply, optionally streamed)

Used for testing agents without a network and for ATG's own test suite.
"""

from __future__ import annotations

import inspect
import time
from collections.abc import AsyncIterator
from typing import Any

from atg.config.loader import resolve_ref
from atg.targets.base import BaseTarget, InvokeResult, Session
from atg.targets.events import AgentEvent, TextDelta, TurnCompleted
from atg.users.user import User


class InProcessSession(Session):
    def __init__(self, handler: Any, user: User):
        super().__init__()
        self._handler = handler
        self._user = user

    async def _stream(self, text: str) -> AsyncIterator[AgentEvent]:
        # self.transcript already includes the just-sent user message
        result = self._handler(list(self.transcript))
        if inspect.isawaitable(result):
            result = await result
        if hasattr(result, "__aiter__"):
            async for chunk in result:
                yield TextDelta(text=str(chunk))
            yield TurnCompleted(finish_reason="stop")
        else:
            yield TextDelta(text=str(result))
            yield TurnCompleted(finish_reason="stop")


class InProcessTarget(BaseTarget):
    supports_sessions = True

    def __init__(self, handler: Any = None, **config: Any):
        if handler is None:
            handler = config.get("handler")
        if isinstance(handler, str):
            handler = resolve_ref(handler)
        if handler is None:
            raise ValueError("inprocess target needs a handler ('module:callable')")
        self._handler = handler

    async def invoke(self, input: Any, *, user: User) -> InvokeResult:
        start = time.perf_counter()
        try:
            result = self._handler(input)
            if inspect.isawaitable(result):
                result = await result
            if hasattr(result, "__aiter__"):
                result = "".join([str(c) async for c in result])
            return InvokeResult(ok=True, output=result, latency=time.perf_counter() - start)
        except Exception as e:
            return InvokeResult(ok=False, error=f"{type(e).__name__}: {e}",
                                latency=time.perf_counter() - start)

    async def open_session(self, *, user: User) -> Session:
        return InProcessSession(self._handler, user)
