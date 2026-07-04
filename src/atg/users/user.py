"""The generic tenant/user model (design §6). Not tied to any cloud or platform."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class Credentials:
    """Resolved credential material, generic across providers.

    Adapters consume whichever fields apply: ``headers`` is authoritative for HTTP
    targets; ``extra`` carries provider-specific material (e.g. AWS session keys).
    """

    headers: dict[str, str] = field(default_factory=dict)
    api_key: str | None = None
    token: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    expires_at: float | None = None  # unix timestamp; None = never expires

    def expired(self, skew: float = 60.0) -> bool:
        return self.expires_at is not None and time.time() >= self.expires_at - skew


@runtime_checkable
class CredentialProvider(Protocol):
    async def resolve(self) -> Credentials: ...


class CachingProvider:
    """Wraps a provider, caching the resolved credentials until near expiry."""

    def __init__(self, inner: CredentialProvider):
        self._inner = inner
        self._cached: Credentials | None = None

    async def resolve(self) -> Credentials:
        if self._cached is None or self._cached.expired():
            self._cached = await self._inner.resolve()
        return self._cached


@dataclass
class User:
    """A tenant identity: name + credentials + arbitrary attributes."""

    id: str
    credentials: CredentialProvider | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    async def resolve_credentials(self) -> Credentials:
        if self.credentials is None:
            return Credentials()
        return await self.credentials.resolve()
