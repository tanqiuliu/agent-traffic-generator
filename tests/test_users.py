import pytest

from atg.config.schema import UserPoolConfig
from atg.users.pool import NoUserAvailable, UserPool, build_users, partition_users
from atg.users.providers import ApiKey, CommandCredential, EnvApiKey, StaticHeaders
from atg.users.user import CachingProvider, Credentials, User


def _users(n: int) -> list[User]:
    return [User(id=f"u{i}") for i in range(n)]


def test_round_robin_lease():
    pool = UserPool("p", _users(3))
    ids = [pool.acquire().id for _ in range(6)]
    assert ids == ["u0", "u1", "u2", "u0", "u1", "u2"]


def test_exclusive_lease_exhaustion():
    pool = UserPool("p", _users(2), lease="exclusive")
    first = pool.acquire()
    second = pool.acquire()
    assert {first.id, second.id} == {"u0", "u1"}
    with pytest.raises(NoUserAvailable):
        pool.acquire()
    pool.release(first)
    assert pool.acquire().id == first.id


def test_partition_users_covers_all_without_overlap():
    users = _users(10)
    parts = [partition_users(users, i, 3) for i in range(3)]
    all_ids = [u.id for part in parts for u in part]
    assert sorted(all_ids) == sorted(u.id for u in users)


def test_partition_fewer_users_than_workers_reuses():
    users = _users(2)
    part = partition_users(users, 3, 4)
    assert len(part) == 2


def test_template_expansion():
    cfg = UserPoolConfig.model_validate({
        "template": {"id": "tenant-{i}", "attributes": {"idx": "{i}"}},
        "count": 5,
    })
    users = build_users("fleet", cfg)
    assert [u.id for u in users] == [f"tenant-{i}" for i in range(5)]
    assert users[3].attributes["idx"] == "3"


async def test_api_key_provider_headers():
    creds = await ApiKey("sk-123").resolve()
    assert creds.headers == {"Authorization": "Bearer sk-123"}
    creds = await ApiKey("k", header_name="x-api-key", scheme="").resolve()
    assert creds.headers == {"x-api-key": "k"}


async def test_env_provider(monkeypatch):
    monkeypatch.setenv("ATG_TEST_KEY", "secret")
    creds = await EnvApiKey("ATG_TEST_KEY").resolve()
    assert creds.api_key == "secret"
    monkeypatch.delenv("ATG_TEST_KEY")
    with pytest.raises(RuntimeError):
        await EnvApiKey("ATG_TEST_KEY").resolve()


async def test_command_credential():
    provider = CommandCredential("echo tok-abc", ttl=60)
    creds = await provider.resolve()
    assert creds.token == "tok-abc"
    assert creds.expires_at is not None


async def test_caching_provider_caches():
    calls = 0

    class Counting:
        async def resolve(self) -> Credentials:
            nonlocal calls
            calls += 1
            return Credentials(token="t")

    cached = CachingProvider(Counting())
    await cached.resolve()
    await cached.resolve()
    assert calls == 1


async def test_static_headers():
    creds = await StaticHeaders({"x-tenant": "a"}).resolve()
    assert creds.headers == {"x-tenant": "a"}
