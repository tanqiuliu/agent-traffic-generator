"""Simulated users driving multi-turn conversations against a conversational target
(design §9). Scripted mode replays fixed turns deterministically; LLM mode generates
user turns from a persona + scenario with layered stop conditions.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from atg.config.schema import SimModelConfig, SimulatedUserConfig
from atg.sim.prompts import DEFAULT_SCENARIO, PERSONA_BLOCK, USER_SIM_SYSTEM
from atg.targets.base import Session

# Termination reason taxonomy (design §9); recorded on every conversation.
USER_STOP = "user_stop"
AGENT_STOP = "agent_stop"
MAX_TURNS = "max_turns"
ERROR_BUDGET = "error_budget"
TIMEOUT = "timeout"
TOKEN_BUDGET = "token_budget"
SCRIPT_END = "script_end"


@dataclass
class ConversationResult:
    turns: int = 0
    termination_reason: str = SCRIPT_END
    transcript: list[dict[str, str]] = field(default_factory=list)


class _SimLLMClient:
    """Minimal OpenAI-compatible chat client for generating user turns."""

    def __init__(self, cfg: SimModelConfig):
        self._cfg = cfg
        self._client: httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        import os

        key = self._cfg.api_key
        if key is None and self._cfg.api_key_env:
            key = os.environ.get(self._cfg.api_key_env)
        return {"Authorization": f"Bearer {key}"} if key else {}

    async def complete(self, messages: list[dict[str, str]]) -> tuple[str, int]:
        """Returns (text, total_tokens_used)."""
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=60.0)
        response = await self._client.post(
            f"{self._cfg.base_url.rstrip('/')}/chat/completions",
            json={"model": self._cfg.name, "messages": messages, **self._cfg.params},
            headers=self._headers(),
        )
        response.raise_for_status()
        body = response.json()
        text = body["choices"][0]["message"].get("content") or ""
        tokens = (body.get("usage") or {}).get("total_tokens") or 0
        return text, tokens

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class SimulatedUser:
    def __init__(self, cfg: SimulatedUserConfig, *, persona: str | None = None,
                 scenario: str | None = None, fixed_turns: list[Any] | None = None):
        self._cfg = cfg
        self._persona = persona if persona is not None else cfg.persona
        self._scenario = scenario or DEFAULT_SCENARIO
        self._fixed_turns = fixed_turns if fixed_turns is not None else cfg.fixed_turns
        if self._fixed_turns is None and cfg.model is None:
            raise ValueError(
                "simulated user needs either fixed_turns (scripted) or a model (LLM)"
            )

    async def run(self, session: Session) -> ConversationResult:
        deadline = time.monotonic() + self._cfg.stop.timeout_seconds()
        try:
            if self._fixed_turns is not None:
                return await self._run_scripted(session, deadline)
            return await self._run_llm(session, deadline)
        finally:
            await session.close()

    async def _run_scripted(self, session: Session, deadline: float) -> ConversationResult:
        result = ConversationResult()
        errors = 0
        for raw in self._fixed_turns or []:
            if result.turns >= self._cfg.stop.max_turns:
                result.termination_reason = MAX_TURNS
                break
            text, delay = self._parse_turn(raw)
            if delay:
                await asyncio.sleep(delay)
            if time.monotonic() > deadline:
                result.termination_reason = TIMEOUT
                break
            try:
                await session.send(text)
                result.turns += 1
            except Exception:
                errors += 1
                if errors >= self._cfg.stop.max_errors:
                    result.termination_reason = ERROR_BUDGET
                    break
        result.transcript = list(session.transcript)
        return result

    async def _run_llm(self, session: Session, deadline: float) -> ConversationResult:
        assert self._cfg.model is not None
        client = _SimLLMClient(self._cfg.model)
        result = ConversationResult()
        stop_token = self._cfg.stop.stop_token
        tokens_used = 0
        errors = 0
        persona_block = PERSONA_BLOCK.format(persona=self._persona) if self._persona else ""
        system = USER_SIM_SYSTEM.format(
            persona_block=persona_block, scenario=self._scenario, stop_token=stop_token
        )
        try:
            while True:
                if result.turns >= self._cfg.stop.max_turns:
                    result.termination_reason = MAX_TURNS
                    break
                if time.monotonic() > deadline:
                    result.termination_reason = TIMEOUT
                    break
                if self._cfg.token_budget and tokens_used >= self._cfg.token_budget:
                    result.termination_reason = TOKEN_BUDGET
                    break
                try:
                    user_text, tokens = await client.complete(
                        self._sim_messages(system, session.transcript)
                    )
                    tokens_used += tokens
                    if stop_token in user_text:
                        result.termination_reason = USER_STOP
                        break
                    await session.send(user_text)
                    result.turns += 1
                except Exception:
                    errors += 1
                    if errors >= self._cfg.stop.max_errors:
                        result.termination_reason = ERROR_BUDGET
                        break
        finally:
            await client.close()
        result.transcript = list(session.transcript)
        return result

    @staticmethod
    def _sim_messages(system: str,
                      transcript: list[dict[str, str]]) -> list[dict[str, str]]:
        """Role-flip the transcript: the simulator speaks as 'assistant', the agent's
        messages arrive as 'user' (the convergent pattern across user-sim tools)."""
        messages = [{"role": "system", "content": system}]
        for msg in transcript:
            role = "assistant" if msg["role"] == "user" else "user"
            messages.append({"role": role, "content": msg["content"]})
        return messages

    @staticmethod
    def _parse_turn(raw: Any) -> tuple[str, float]:
        if isinstance(raw, str):
            return raw, 0.0
        return str(raw.get("text", "")), float(raw.get("delay", 0.0))
