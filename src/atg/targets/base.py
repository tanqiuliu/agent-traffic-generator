"""Target and Session base classes (design §8).

The base Session times every streamed turn uniformly: TTFT is the gap between
sending and the first content event, turn latency is send-to-TurnCompleted. Turn
metrics are reported to the active transaction context automatically, so adapters
only implement the protocol mapping.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from atg.targets.events import (
    AgentEvent,
    StreamError,
    TextDelta,
    ToolCallStarted,
    TurnCompleted,
)
from atg.users.user import User


@dataclass
class InvokeResult:
    ok: bool
    status: int | None = None
    output: Any = None
    error: str | None = None
    latency: float = 0.0


@dataclass
class TurnMetrics:
    latency: float
    ttft: float | None = None
    output_chars: int = 0
    tool_calls: int = 0
    usage: dict[str, int] | None = None


@dataclass
class AgentTurn:
    """One collected agent turn: full text plus the raw events and timings."""

    text: str = ""
    finish_reason: str | None = None
    events: list[AgentEvent] = field(default_factory=list)
    metrics: TurnMetrics | None = None
    usage: dict[str, int] | None = None


class Session(ABC):
    """One conversation with the target. Adapters implement ``_stream``; the base
    class provides collection, timing, and metric reporting."""

    def __init__(self) -> None:
        self.transcript: list[dict[str, str]] = []

    @abstractmethod
    def _stream(self, text: str) -> AsyncIterator[AgentEvent]:
        """Send one user message; yield normalized events for the agent's turn."""

    async def stream(self, text: str) -> AsyncIterator[AgentEvent]:
        async for event in self._instrumented(text):
            yield event

    async def send(self, text: str) -> AgentTurn:
        """Send one user message and collect the agent's full turn."""
        turn = AgentTurn()
        async for _event in self._instrumented(text, turn):
            pass
        return turn

    async def _instrumented(self, text: str,
                            turn: AgentTurn | None = None) -> AsyncIterator[AgentEvent]:
        from atg.engine.context import current_tx  # circular-import guard

        start = time.perf_counter()
        ttft: float | None = None
        chars = 0
        tool_calls = 0
        usage: dict[str, int] | None = None
        finish: str | None = None
        self.transcript.append({"role": "user", "content": text})
        parts: list[str] = []
        try:
            async for event in self._stream(text):
                if isinstance(event, TextDelta):
                    if ttft is None:
                        ttft = event.t - start
                    chars += len(event.text)
                    parts.append(event.text)
                elif isinstance(event, ToolCallStarted):
                    if ttft is None:
                        ttft = event.t - start
                    tool_calls += 1
                elif isinstance(event, TurnCompleted):
                    finish = event.finish_reason
                    usage = event.usage
                if turn is not None:
                    turn.events.append(event)
                yield event
        except Exception as e:
            error = StreamError(error=f"{type(e).__name__}: {e}")
            if turn is not None:
                turn.events.append(error)
            raise
        finally:
            latency = time.perf_counter() - start
            metrics = TurnMetrics(latency=latency, ttft=ttft, output_chars=chars,
                                  tool_calls=tool_calls, usage=usage)
            ctx = current_tx()
            if ctx is not None:
                ctx.add_turn_metrics(metrics)
            text_out = "".join(parts)
            self.transcript.append({"role": "assistant", "content": text_out})
            if turn is not None:
                turn.text = text_out
                turn.finish_reason = finish
                turn.usage = usage
                turn.metrics = metrics

    async def close(self) -> None:  # noqa: B027  (optional cleanup hook)
        pass


class BaseTarget(ABC):
    """Protocol adapter to the system under test. One instance per scenario per
    worker; per-user client state must be keyed by user id (design §6)."""

    supports_sessions = False

    @abstractmethod
    async def invoke(self, input: Any, *, user: User) -> InvokeResult:
        """Single request/response interaction."""

    async def open_session(self, *, user: User) -> Session:
        raise NotImplementedError(f"{type(self).__name__} does not support sessions")

    async def close(self) -> None:  # noqa: B027  (optional cleanup hook)
        pass
