"""Quickstart example: a mock in-process agent plus a custom transaction.

Referenced from loadtest.yaml via `run.modules`. Swap the inprocess target for
`openai_chat` / `http` to point the same scenarios at a real endpoint.
"""

import asyncio

from atg import TxContext, transaction


async def support_agent(messages: list[dict]) -> str:
    """A pretend support agent: replies to the latest user message with fake latency."""
    await asyncio.sleep(0.05)
    last = messages[-1]["content"]
    if "refund" in last.lower():
        return "I can help with that refund. Could you share your order number?"
    return f"Thanks for your message ({len(messages)} turns so far). How can I help?"


async def api_endpoint(input) -> dict:
    """Request/response shape for the `invoke` transaction (the aggressor traffic)."""
    await asyncio.sleep(0.05)
    return {"answered": input}


@transaction(name="custom_session")
async def custom_session(ctx: TxContext) -> None:
    """Custom transaction: drive a session and assert on the agent's behavior."""
    session = await ctx.target.open_session(user=ctx.user)
    sim = ctx.simulated_user()
    result = await sim.run(session)
    ctx.set_termination_reason(result.termination_reason)
    ctx.check("agent_replied", result.turns > 0)
    ctx.check("mentioned_order_number",
              any("order number" in m["content"] for m in result.transcript
                  if m["role"] == "assistant"))
