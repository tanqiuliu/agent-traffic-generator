"""Built-in transactions, so config-only runs need no user code (design §7).

- ``invoke``:       one request/response call with the case input.
- ``conversation``: one multi-turn session driven by the scenario's simulated user.
"""

from __future__ import annotations

from atg.engine.context import TxContext
from atg.engine.transactions import transaction
from atg.errors import TargetError


@transaction(name="invoke")
async def invoke(ctx: TxContext) -> None:
    result = await ctx.target.invoke(ctx.case.input, user=ctx.user)
    if not result.ok:
        raise TargetError(result.error or f"HTTP {result.status}")
    ctx.record("status", result.status)


@transaction(name="conversation")
async def conversation(ctx: TxContext) -> None:
    session = await ctx.target.open_session(user=ctx.user)
    sim = ctx.simulated_user()
    result = await sim.run(session)
    ctx.set_termination_reason(result.termination_reason)
    ctx.check("held_conversation", result.turns > 0)
