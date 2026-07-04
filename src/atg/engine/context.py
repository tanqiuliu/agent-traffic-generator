"""TxContext: the single argument passed to every transaction (design §7)."""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Iterator
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from atg.cases.case import TestCase
from atg.metrics.records import TxRecord
from atg.sim.simulated_user import SimulatedUser
from atg.targets.base import BaseTarget, TurnMetrics
from atg.users.user import User

if TYPE_CHECKING:
    from atg.config.schema import SimulatedUserConfig

_CURRENT_TX: ContextVar[TxContext | None] = ContextVar("atg_current_tx", default=None)


def current_tx() -> TxContext | None:
    return _CURRENT_TX.get()


class TxContext:
    def __init__(self, *, user: User, case: TestCase, target: BaseTarget, scenario: str,
                 stage: int, seed: int, deadline: float, record: TxRecord,
                 sim_config: SimulatedUserConfig | None = None):
        self.user = user
        self.case = case
        self.target = target
        self.scenario = scenario
        self.stage = stage
        self.seed = seed
        self.deadline = deadline  # time.monotonic() deadline for this transaction
        self.log = logging.getLogger(f"atg.tx.{scenario}")
        self._record = record
        self._sim_config = sim_config

    # -- metrics API ---------------------------------------------------------

    def check(self, name: str, ok: bool) -> None:
        """Non-fatal assertion; failures flip the outcome to check_failed."""
        self._record.checks[name] = bool(ok)

    def record(self, name: str, value: Any) -> None:
        """Attach a custom value to this transaction's record."""
        self._record.custom[name] = value

    @contextlib.contextmanager
    def timer(self, name: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self._record.custom[f"{name}_ms"] = round(
                (time.perf_counter() - start) * 1000, 3
            )

    def add_turn_metrics(self, metrics: TurnMetrics) -> None:
        """Called by the target base session after every streamed turn."""
        self._record.turns += 1
        if self._record.ttft_ms is None and metrics.ttft is not None:
            self._record.ttft_ms = metrics.ttft * 1000
        self._record.output_chars += metrics.output_chars
        self._record.tool_calls += metrics.tool_calls

    def set_termination_reason(self, reason: str) -> None:
        self._record.termination_reason = reason

    # -- simulated user ------------------------------------------------------

    def simulated_user(self, *, persona: str | None = None, scenario: str | None = None,
                       fixed_turns: list[Any] | None = None) -> SimulatedUser:
        """Build a SimulatedUser from the scenario's config, defaulting persona and
        scenario from the test case (vars.persona / case.scenario)."""
        if self._sim_config is None:
            raise RuntimeError(
                f"scenario {self.scenario!r} has no simulated_user config"
            )
        return SimulatedUser(
            self._sim_config,
            persona=persona if persona is not None else self.case.vars.get("persona"),
            scenario=scenario if scenario is not None else self.case.scenario,
            fixed_turns=fixed_turns if fixed_turns is not None
            else self.case.vars.get("turns"),
        )

    # -- engine internals ----------------------------------------------------

    def _activate(self) -> Any:
        return _CURRENT_TX.set(self)

    @staticmethod
    def _deactivate(token: Any) -> None:
        _CURRENT_TX.reset(token)
