"""User pools with lease policies, partitioned across workers (design §6)."""

from __future__ import annotations

import random

from atg.config.schema import UserPoolConfig
from atg.users.providers import provider_from_config
from atg.users.user import User


class NoUserAvailable(Exception):
    """Raised when an exclusive-lease pool has no free user for a new transaction."""


class UserPool:
    """A set of users plus a lease policy.

    A pool instance is local to one worker (pools are partitioned at plan time), so
    plain in-loop state suffices — no cross-process coordination needed.
    """

    def __init__(self, name: str, users: list[User], lease: str = "round_robin",
                 seed: int = 0):
        if not users:
            raise ValueError(f"user pool {name!r} has no users in this partition")
        self.name = name
        self.users = users
        self.lease_policy = lease
        self._rr_index = 0
        self._rng = random.Random(seed)
        self._in_use: set[str] = set()

    def acquire(self) -> User:
        if self.lease_policy == "round_robin":
            user = self.users[self._rr_index % len(self.users)]
            self._rr_index += 1
            return user
        if self.lease_policy == "random":
            return self._rng.choice(self.users)
        if self.lease_policy == "exclusive":
            for _ in range(len(self.users)):
                user = self.users[self._rr_index % len(self.users)]
                self._rr_index += 1
                if user.id not in self._in_use:
                    self._in_use.add(user.id)
                    return user
            raise NoUserAvailable(self.name)
        raise ValueError(f"unknown lease policy: {self.lease_policy}")

    def release(self, user: User) -> None:
        self._in_use.discard(user.id)


def build_users(name: str, cfg: UserPoolConfig) -> list[User]:
    """Materialize the full user list for a pool config (template expansion included)."""
    users: list[User] = []
    if cfg.users:
        for u in cfg.users:
            creds = provider_from_config(u.credentials) if u.credentials else None
            users.append(User(id=u.id, credentials=creds, attributes=dict(u.attributes)))
    if cfg.template:
        for i in range(cfg.count or 0):
            uid = cfg.template.id.format(i=i)
            creds = None
            if cfg.template.credentials:
                tpl = cfg.template.credentials.model_copy()
                for field_name in ("api_key", "api_key_env", "token", "command", "aws_profile"):
                    value = getattr(tpl, field_name)
                    if isinstance(value, str):
                        setattr(tpl, field_name, value.format(i=i))
                if tpl.headers:
                    tpl.headers = {k: v.format(i=i) for k, v in tpl.headers.items()}
                creds = provider_from_config(tpl)
            attrs = {k: (v.format(i=i) if isinstance(v, str) else v)
                     for k, v in cfg.template.attributes.items()}
            users.append(User(id=uid, credentials=creds, attributes=attrs))
    return users


def partition_users(users: list[User], worker_index: int, worker_count: int) -> list[User]:
    """Deterministic stride partition; workers never share a user (design §6).

    If there are fewer users than workers, users are reused across workers — safe for
    round_robin/random leases; exclusive pools should have >= worker_count users.
    """
    if len(users) < worker_count:
        return list(users)
    return [u for i, u in enumerate(users) if i % worker_count == worker_index]


def build_pool(name: str, cfg: UserPoolConfig, worker_index: int, worker_count: int,
               seed: int = 0) -> UserPool:
    users = partition_users(build_users(name, cfg), worker_index, worker_count)
    return UserPool(name, users, lease=cfg.lease, seed=seed + worker_index)


def anonymous_pool() -> UserPool:
    """Default single-user pool for scenarios that don't declare one."""
    return UserPool("default", [User(id="default")])
