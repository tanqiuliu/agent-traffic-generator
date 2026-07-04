"""TestCase: the data for one transaction execution (design §10)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class TestCase:
    id: str
    input: Any | None = None       # static payload (request/response targets)
    scenario: str | None = None    # situation description (simulated-user targets)
    vars: dict[str, Any] = field(default_factory=dict)
    source: str = "default"
    trial: int = 0


EMPTY_CASE = TestCase(id="_empty", source="_builtin")
