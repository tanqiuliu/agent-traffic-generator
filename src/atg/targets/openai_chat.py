"""OpenAI-compatible Chat Completions target with SSE streaming (design §8).

Covers OpenAI itself plus the many gateways and servers speaking the same dialect
(vLLM, LiteLLM, Ollama, most agent gateways). Conversation history is client-managed:
the session resends the transcript each turn.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from atg.targets._sse import iter_sse_data
from atg.targets.base import BaseTarget, InvokeResult, Session
from atg.targets.events import AgentEvent, TextDelta, ToolCallStarted, TurnCompleted
from atg.users.user import User


class OpenAIChatSession(Session):
    def __init__(self, target: OpenAIChatTarget, user: User):
        super().__init__()
        self._target = target
        self._user = user

    async def _stream(self, text: str) -> AsyncIterator[AgentEvent]:
        messages = []
        if self._target.system:
            messages.append({"role": "system", "content": self._target.system})
        messages.extend(self.transcript)  # includes the just-sent user message
        async for event in self._target.stream_completion(messages, self._user):
            yield event


class OpenAIChatTarget(BaseTarget):
    supports_sessions = True

    def __init__(self, **config: Any):
        self._base_url: str = config["base_url"].rstrip("/")
        self._model: str = config["model"]
        self.system: str | None = config.get("system")
        self._params: dict[str, Any] = config.get("params", {})
        self._headers: dict[str, str] = config.get("headers", {})
        self._timeout = float(config.get("request_timeout", 120.0))
        self._clients: dict[str, httpx.AsyncClient] = {}

    def _client(self, user: User) -> httpx.AsyncClient:
        client = self._clients.get(user.id)
        if client is None:
            client = httpx.AsyncClient(timeout=self._timeout)
            self._clients[user.id] = client
        return client

    async def _request_headers(self, user: User) -> dict[str, str]:
        creds = await user.resolve_credentials()
        return {**self._headers, **creds.headers}

    async def stream_completion(self, messages: list[dict[str, str]],
                                user: User) -> AsyncIterator[AgentEvent]:
        payload = {
            "model": self._model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            **self._params,
        }
        headers = await self._request_headers(user)
        client = self._client(user)
        finish_reason: str | None = None
        usage: dict[str, int] | None = None
        seen_tools: set[int] = set()
        async with client.stream("POST", f"{self._base_url}/chat/completions",
                                 json=payload, headers=headers) as response:
            response.raise_for_status()
            async for data in iter_sse_data(response):
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta", {})
                    if delta.get("content"):
                        yield TextDelta(text=delta["content"])
                    for tool_call in delta.get("tool_calls") or []:
                        index = tool_call.get("index", 0)
                        if index not in seen_tools:
                            seen_tools.add(index)
                            name = (tool_call.get("function") or {}).get("name", "")
                            yield ToolCallStarted(name=name)
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
        yield TurnCompleted(finish_reason=finish_reason, usage=usage)

    async def invoke(self, input: Any, *, user: User) -> InvokeResult:
        """Single-turn, non-streaming completion. ``input`` is the user prompt
        (string) or a full messages list."""
        if isinstance(input, str):
            messages = [{"role": "user", "content": input}]
        else:
            messages = input
        if self.system:
            messages = [{"role": "system", "content": self.system}, *messages]
        payload = {"model": self._model, "messages": messages, **self._params}
        headers = await self._request_headers(user)
        start = time.perf_counter()
        try:
            response = await self._client(user).post(
                f"{self._base_url}/chat/completions", json=payload, headers=headers
            )
            latency = time.perf_counter() - start
            if response.status_code >= 400:
                return InvokeResult(ok=False, status=response.status_code,
                                    error=f"HTTP {response.status_code}: {response.text[:200]}",
                                    latency=latency)
            body = response.json()
            text = body["choices"][0]["message"].get("content", "")
            return InvokeResult(ok=True, status=response.status_code, output=text,
                                latency=latency)
        except httpx.HTTPError as e:
            return InvokeResult(ok=False, error=f"{type(e).__name__}: {e}",
                                latency=time.perf_counter() - start)

    async def open_session(self, *, user: User) -> Session:
        return OpenAIChatSession(self, user)

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
