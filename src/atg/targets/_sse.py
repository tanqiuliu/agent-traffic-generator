"""Minimal Server-Sent Events line parser for httpx streaming responses."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx


async def iter_sse_data(response: httpx.Response) -> AsyncIterator[str]:
    """Yield the payload of each SSE ``data:`` line ('[DONE]' sentinel included)."""
    async for line in response.aiter_lines():
        line = line.strip()
        if line.startswith("data:"):
            yield line[5:].strip()
