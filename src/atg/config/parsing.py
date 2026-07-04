"""Parsing helpers for human-friendly config values: rates, durations, stages."""

from __future__ import annotations

import re
from dataclasses import dataclass

_RATE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:/\s*(s|sec|m|min|h|hr))?\s*$")
_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)?\s*$")

_RATE_UNIT_SECONDS = {"s": 1.0, "sec": 1.0, "m": 60.0, "min": 60.0, "h": 3600.0, "hr": 3600.0}
_DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_rate(value: str | int | float) -> float:
    """Parse a rate spec into transactions per second.

    Accepts ``5``, ``"5"``, ``"5/s"``, ``"300/m"``, ``"0.5/s"``, ``"1200/h"``.
    Bare numbers are per second.
    """
    if isinstance(value, int | float):
        rate = float(value)
    else:
        m = _RATE_RE.match(value)
        if not m:
            raise ValueError(f"invalid rate: {value!r} (expected e.g. '5/s', '300/m')")
        rate = float(m.group(1)) / _RATE_UNIT_SECONDS[m.group(2) or "s"]
    if rate < 0:
        raise ValueError(f"rate must be >= 0, got {rate}")
    return rate


def parse_duration(value: str | int | float) -> float:
    """Parse a duration spec into seconds.

    Accepts ``90``, ``"90s"``, ``"10m"``, ``"1h"``, ``"1500ms"``. Bare numbers are seconds.
    """
    if isinstance(value, int | float):
        seconds = float(value)
    else:
        m = _DURATION_RE.match(value)
        if not m:
            raise ValueError(f"invalid duration: {value!r} (expected e.g. '90s', '10m')")
        seconds = float(m.group(1)) * _DURATION_UNIT_SECONDS[m.group(2) or "s"]
    if seconds < 0:
        raise ValueError(f"duration must be >= 0, got {seconds}")
    return seconds


@dataclass(frozen=True)
class StageSpec:
    """One compiled load stage.

    Open mode: rate ramps linearly from ``start_rate`` to ``end_rate`` (tx/s) over ``duration``.
    Closed mode: ``concurrency`` loops run transactions back-to-back for ``duration``.
    """

    duration: float
    start_rate: float = 0.0
    end_rate: float = 0.0
    concurrency: int = 0

    def rate_at(self, elapsed: float) -> float:
        if self.duration <= 0:
            return self.end_rate
        frac = min(max(elapsed / self.duration, 0.0), 1.0)
        return self.start_rate + (self.end_rate - self.start_rate) * frac


def compile_stages(raw_stages: list[dict], mode: str) -> list[StageSpec]:
    """Compile raw stage dicts (already YAML-parsed) into StageSpecs.

    Open-mode stage forms:
      {rate: "5/s", duration: "10m"}   constant rate
      {rate: "10/s", ramp: "2m"}       linear ramp from previous stage's end rate
      {staircase: {start, step, levels, level_duration, ramp?}}   expands to steps
    Closed-mode: {concurrency: 10, duration: "5m"}
    """
    stages: list[StageSpec] = []
    expanded: list[dict] = []
    for raw in raw_stages:
        if "staircase" in raw:
            expanded.extend(_expand_staircase(raw["staircase"]))
        else:
            expanded.append(raw)

    prev_rate = 0.0
    for raw in expanded:
        if mode == "closed":
            if "concurrency" not in raw or "duration" not in raw:
                raise ValueError(f"closed-mode stage needs concurrency and duration: {raw}")
            stages.append(
                StageSpec(duration=parse_duration(raw["duration"]),
                          concurrency=int(raw["concurrency"]))
            )
            continue
        if "rate" not in raw:
            raise ValueError(f"open-mode stage needs a rate: {raw}")
        rate = parse_rate(raw["rate"])
        if "ramp" in raw:
            stages.append(
                StageSpec(duration=parse_duration(raw["ramp"]), start_rate=prev_rate, end_rate=rate)
            )
        elif "duration" in raw:
            stages.append(
                StageSpec(duration=parse_duration(raw["duration"]), start_rate=rate, end_rate=rate)
            )
        else:
            raise ValueError(f"stage needs duration or ramp: {raw}")
        prev_rate = rate
    if not stages:
        raise ValueError("load profile has no stages")
    return stages


def _expand_staircase(spec: dict) -> list[dict]:
    start = parse_rate(spec["start"])
    step = parse_rate(spec["step"])
    levels = int(spec["levels"])
    level_duration = spec["level_duration"]
    ramp = spec.get("ramp")
    out: list[dict] = []
    for i in range(levels):
        rate = start + step * i
        if ramp and i > 0:
            out.append({"rate": rate, "ramp": ramp})
        out.append({"rate": rate, "duration": level_duration})
    return out
