"""Per-transaction records and engine counters flowing from workers to the controller."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

# Transaction outcomes (design §7).
SUCCESS = "success"
CHECK_FAILED = "check_failed"
ERROR = "error"
TIMEOUT = "timeout"
DROPPED = "dropped"

# Drop reasons.
DROP_MAX_VUS = "max_vus"
DROP_POOL_EXHAUSTED = "pool_exhausted"


@dataclass
class TxRecord:
    scenario: str
    stage: int
    outcome: str
    ts: float = field(default_factory=time.time)
    duration_ms: float = 0.0
    user_id: str = ""
    user_pool: str = ""
    case_id: str = ""
    case_source: str = ""
    turns: int = 0
    ttft_ms: float | None = None       # first turn's TTFT
    output_chars: int = 0
    tool_calls: int = 0
    checks: dict[str, bool] = field(default_factory=dict)
    custom: dict[str, Any] = field(default_factory=dict)
    termination_reason: str | None = None
    drop_reason: str | None = None
    error: str | None = None
    seed: int | None = None  # per-execution RNG seed; enables `atg replay`

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "scenario": self.scenario,
            "stage": self.stage,
            "outcome": self.outcome,
            "duration_ms": round(self.duration_ms, 3),
            "user_id": self.user_id,
            "user_pool": self.user_pool,
            "case_id": self.case_id,
            "case_source": self.case_source,
            "turns": self.turns,
            "ttft_ms": round(self.ttft_ms, 3) if self.ttft_ms is not None else None,
            "output_chars": self.output_chars,
            "tool_calls": self.tool_calls,
            "checks": self.checks,
            "custom": self.custom,
            "termination_reason": self.termination_reason,
            "drop_reason": self.drop_reason,
            "error": self.error,
            "seed": self.seed,
        }
