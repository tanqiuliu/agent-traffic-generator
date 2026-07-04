"""Built-in credential providers (design §6)."""

from __future__ import annotations

import asyncio
import os
import shlex
from collections.abc import Awaitable, Callable

from atg.config.loader import resolve_ref
from atg.config.schema import CredentialsConfig
from atg.users.user import CachingProvider, CredentialProvider, Credentials


class StaticToken:
    def __init__(self, token: str, header_name: str = "Authorization", scheme: str = "Bearer"):
        self._creds = Credentials(
            token=token, headers={header_name: f"{scheme} {token}".strip()}
        )

    async def resolve(self) -> Credentials:
        return self._creds


class ApiKey:
    def __init__(self, key: str, header_name: str = "Authorization", scheme: str = "Bearer"):
        value = f"{scheme} {key}".strip() if scheme else key
        self._creds = Credentials(api_key=key, headers={header_name: value})

    async def resolve(self) -> Credentials:
        return self._creds


class StaticHeaders:
    def __init__(self, headers: dict[str, str]):
        self._creds = Credentials(headers=dict(headers))

    async def resolve(self) -> Credentials:
        return self._creds


class EnvApiKey:
    """Reads the key from an environment variable at resolve time."""

    def __init__(self, env_var: str, header_name: str = "Authorization", scheme: str = "Bearer"):
        self._env_var = env_var
        self._header_name = header_name
        self._scheme = scheme

    async def resolve(self) -> Credentials:
        key = os.environ.get(self._env_var)
        if not key:
            raise RuntimeError(f"environment variable {self._env_var} is not set")
        value = f"{self._scheme} {key}".strip() if self._scheme else key
        return Credentials(api_key=key, headers={self._header_name: value})


class CommandCredential:
    """Shells out for a token (e.g. `gcloud auth print-access-token`), with a TTL."""

    def __init__(self, command: str, header_name: str = "Authorization",
                 scheme: str = "Bearer", ttl: float = 300.0):
        self._command = command
        self._header_name = header_name
        self._scheme = scheme
        self._ttl = ttl

    async def resolve(self) -> Credentials:
        import time

        proc = await asyncio.create_subprocess_exec(
            *shlex.split(self._command),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"credential command failed ({proc.returncode}): {stderr.decode().strip()}"
            )
        token = stdout.decode().strip()
        value = f"{self._scheme} {token}".strip() if self._scheme else token
        return Credentials(
            token=token,
            headers={self._header_name: value},
            expires_at=time.time() + self._ttl,
        )


class AwsProfile:
    """Resolves AWS credentials for a named profile via the boto3 chain.

    The resolved key material lands in ``Credentials.extra`` for AWS-native adapters
    (e.g. the future bedrock target). Requires the ``atg[aws]`` extra.
    """

    def __init__(self, profile: str, region: str | None = None):
        self._profile = profile
        self._region = region

    async def resolve(self) -> Credentials:
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as e:
            raise RuntimeError(
                "AWS credentials require boto3 — install with: pip install 'atg[aws]'"
            ) from e
        session = boto3.Session(profile_name=self._profile, region_name=self._region)
        frozen = await asyncio.to_thread(lambda: session.get_credentials().get_frozen_credentials())
        return Credentials(
            extra={
                "aws_access_key_id": frozen.access_key,
                "aws_secret_access_key": frozen.secret_key,
                "aws_session_token": frozen.token,
                "aws_profile": self._profile,
                "aws_region": self._region or session.region_name,
            }
        )


class CallableProvider:
    """Adapts a user-supplied (async or sync) callable returning Credentials."""

    def __init__(self, fn: Callable[[], Credentials | Awaitable[Credentials]]):
        self._fn = fn

    async def resolve(self) -> Credentials:
        result = self._fn()
        if asyncio.iscoroutine(result):
            result = await result
        return result  # type: ignore[return-value]


def provider_from_config(cfg: CredentialsConfig) -> CredentialProvider:
    if cfg.api_key is not None:
        inner: CredentialProvider = ApiKey(cfg.api_key, cfg.header_name, cfg.scheme)
    elif cfg.api_key_env is not None:
        inner = EnvApiKey(cfg.api_key_env, cfg.header_name, cfg.scheme)
    elif cfg.token is not None:
        inner = StaticToken(cfg.token, cfg.header_name, cfg.scheme)
    elif cfg.headers is not None:
        inner = StaticHeaders(cfg.headers)
    elif cfg.aws_profile is not None:
        inner = AwsProfile(cfg.aws_profile, cfg.region)
    elif cfg.command is not None:
        inner = CommandCredential(cfg.command, cfg.header_name, cfg.scheme)
    elif cfg.provider is not None:
        factory = resolve_ref(cfg.provider)
        inner = factory()
    else:
        raise ValueError("credentials config has no credential source")
    return CachingProvider(inner)
