"""Transaction registration and resolution (design §7)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from atg.engine.context import TxContext

TransactionFn = Callable[["TxContext"], Awaitable[None]]

_REGISTRY: dict[str, TransactionFn] = {}


def transaction(name: str | None = None) -> Callable[[TransactionFn], TransactionFn]:
    """Register an async function as a named transaction.

    Usage::

        @transaction(name="agent_session")
        async def agent_session(ctx: TxContext): ...
    """

    def decorator(fn: TransactionFn) -> TransactionFn:
        key = name or fn.__name__
        _REGISTRY[key] = fn
        fn.__atg_transaction__ = key  # type: ignore[attr-defined]
        return fn

    return decorator


def resolve_transaction(ref: str) -> TransactionFn:
    """Resolve a transaction reference: registry name, builtin, or "module:function"."""
    import atg.builtin  # noqa: F401  (registers builtin transactions)

    if ref in _REGISTRY:
        return _REGISTRY[ref]
    if ":" in ref:
        from atg.config.loader import resolve_ref

        fn = resolve_ref(ref)
        if not callable(fn):
            raise TypeError(f"{ref!r} is not callable")
        return fn
    raise ValueError(
        f"unknown transaction {ref!r}; registered: {sorted(_REGISTRY)} "
        f"(or use 'module:function')"
    )
