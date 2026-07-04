"""Anthropic Messages API target with SSE streaming (design §8).

httpx-based (no SDK dependency), client-managed history like openai_chat. The
API key comes from user credentials: either `api_key` (the adapter sends it as
`x-api-key`, Anthropic's scheme) or explicit credential `headers`.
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

DEFAULT_VERSION = "2023-06-01"


class AnthropicSession(Session):
    def __init__(self, target: AnthropicTarget, user: User):
        super().__init__()
        self._target = target
        self._user = user

    async def _stream(self, text: str) -> AsyncIterator[AgentEvent]:
        async for event in self._target.stream_message(list(self.transcript), self._user):
            yield event


class AnthropicTarget(BaseTarget):
    supports_sessions = True

    def __init__(self, **config: Any):
        self._base_url: str = config.get("base_url", "https://api.anthropic.com").rstrip("/")
        self._model: str = config["model"]
        self._system: str | None = config.get("system")
        self._params: dict[str, Any] = config.get("params", {})
        self._version: str = config.get("version", DEFAULT_VERSION)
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
        headers = {"anthropic-version": self._version, **self._headers}
        key = creds.api_key or creds.token
        if key:
            headers["x-api-key"] = key
        # Explicit credential headers win (e.g. proxies wanting Authorization).
        for name, value in creds.headers.items():
            if name.lower() != "authorization" or "x-api-key" not in headers:
                headers[name] = value
        return headers

    def _payload(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": self._params.get("max_tokens", 1024),
            **{k: v for k, v in self._params.items() if k != "max_tokens"},
        }
        if self._system:
            payload["system"] = self._system
        return payload

    async def stream_message(self, messages: list[dict[str, str]],
                             user: User) -> AsyncIterator[AgentEvent]:
        payload = {**self._payload(messages), "stream": True}
        stop_reason: str | None = None
        usage: dict[str, int] | None = None
        async with self._client(user).stream(
            "POST", f"{self._base_url}/v1/messages",
            json=payload, headers=await self._request_headers(user),
        ) as response:
            response.raise_for_status()
            async for data in iter_sse_data(response):
                event = json.loads(data)
                kind = event.get("type")
                if kind == "content_block_delta":
                    delta = event.get("delta", {})
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield TextDelta(text=delta["text"])
                elif kind == "content_block_start":
                    block = event.get("content_block", {})
                    if block.get("type") == "tool_use":
                        yield ToolCallStarted(name=block.get("name", ""))
                elif kind == "message_delta":
                    stop_reason = event.get("delta", {}).get("stop_reason") or stop_reason
                    if event.get("usage"):
                        usage = event["usage"]
                elif kind == "message_stop":
                    break
        yield TurnCompleted(finish_reason=stop_reason, usage=usage)

    async def invoke(self, input: Any, *, user: User) -> InvokeResult:
        """Single-turn, non-streaming message. ``input`` is the user prompt (string)
        or a full messages list."""
        if isinstance(input, str):
            messages = [{"role": "user", "content": input}]
        else:
            messages = input
        start = time.perf_counter()
        try:
            response = await self._client(user).post(
                f"{self._base_url}/v1/messages",
                json=self._payload(messages),
                headers=await self._request_headers(user),
            )
            latency = time.perf_counter() - start
            if response.status_code >= 400:
                return InvokeResult(ok=False, status=response.status_code,
                                    error=f"HTTP {response.status_code}: {response.text[:200]}",
                                    latency=latency)
            body = response.json()
            text = "".join(block.get("text", "") for block in body.get("content", [])
                           if block.get("type") == "text")
            return InvokeResult(ok=True, status=response.status_code, output=text,
                                latency=latency)
        except httpx.HTTPError as e:
            return InvokeResult(ok=False, error=f"{type(e).__name__}: {e}",
                                latency=time.perf_counter() - start)

    async def open_session(self, *, user: User) -> Session:
        return AnthropicSession(self, user)

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
