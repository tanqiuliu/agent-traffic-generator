"""Generic HTTP request/response target (design §8).

The test-case input is sent as the JSON body (or substituted into ``body_template``
where the string ``"$input"`` appears). Credentials contribute headers; clients are
cached per user so tenant connection pools never mix.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from atg.targets.base import BaseTarget, InvokeResult
from atg.users.user import User


def _substitute(template: Any, input: Any) -> Any:
    if template == "$input":
        return input
    if isinstance(template, dict):
        return {k: _substitute(v, input) for k, v in template.items()}
    if isinstance(template, list):
        return [_substitute(v, input) for v in template]
    return template


class HTTPTarget(BaseTarget):
    def __init__(self, **config: Any):
        self._url: str = config["url"]
        self._method: str = config.get("method", "POST")
        self._headers: dict[str, str] = config.get("headers", {})
        self._body_template = config.get("body_template")
        self._timeout = float(config.get("request_timeout", 60.0))
        self._clients: dict[str, httpx.AsyncClient] = {}

    def _client(self, user: User) -> httpx.AsyncClient:
        client = self._clients.get(user.id)
        if client is None:
            client = httpx.AsyncClient(timeout=self._timeout)
            self._clients[user.id] = client
        return client

    async def invoke(self, input: Any, *, user: User) -> InvokeResult:
        creds = await user.resolve_credentials()
        headers = {**self._headers, **creds.headers}
        body = _substitute(self._body_template, input) if self._body_template else input
        start = time.perf_counter()
        try:
            response = await self._client(user).request(
                self._method, self._url, headers=headers,
                json=body if body is not None else None,
            )
            latency = time.perf_counter() - start
            try:
                output = response.json()
            except ValueError:
                output = response.text
            return InvokeResult(
                ok=response.status_code < 400, status=response.status_code,
                output=output, latency=latency,
                error=None if response.status_code < 400 else f"HTTP {response.status_code}",
            )
        except httpx.HTTPError as e:
            return InvokeResult(ok=False, error=f"{type(e).__name__}: {e}",
                                latency=time.perf_counter() - start)

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
