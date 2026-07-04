"""Normalized agent event model (design §8; vocabulary borrowed from AG-UI)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentEvent:
    t: float = field(default_factory=time.perf_counter, init=False, compare=False)


@dataclass
class TurnStarted(AgentEvent):
    pass


@dataclass
class TextDelta(AgentEvent):
    text: str = ""


@dataclass
class ToolCallStarted(AgentEvent):
    name: str = ""
    arguments: Any = None


@dataclass
class ToolCallResult(AgentEvent):
    name: str = ""
    result: Any = None


@dataclass
class TurnCompleted(AgentEvent):
    finish_reason: str | None = None
    usage: dict[str, int] | None = None


@dataclass
class AwaitingInput(AgentEvent):
    pass


@dataclass
class TaskTerminal(AgentEvent):
    status: str = "completed"


@dataclass
class StreamError(AgentEvent):
    error: str = ""
