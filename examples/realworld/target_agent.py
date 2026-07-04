"""Real-world example: a Strands-powered bookstore support agent as the ATG target.

The target is a genuine tool-calling agent (Strands Agents SDK) backed by DeepSeek:
it looks up orders, enforces a 30-day refund policy via a real tool, and answers
stock questions from an in-memory inventory. ATG drives it with LLM-simulated
customers (also DeepSeek) following the scenarios in scenarios.jsonl.

Requires:  pip install 'strands-agents[openai]'
           export DEEPSEEK_API_KEY=...   (never hardcode the key)
"""

import asyncio
import logging
import os

from strands import Agent, tool
from strands.models.openai import OpenAIModel

from atg import TxContext, transaction

# deepseek-v4-pro is a reasoning model: every assistant message carries a
# reasoningContent block, and Strands' OpenAI provider logs a warning each time it
# (correctly, and by design) strips that block when re-sending history during its
# tool-call loop. One warning per tool iteration spams the load-test console, so
# silence that specific logger — nothing is lost, the block is filtered either way.
logging.getLogger("strands.models.openai").setLevel(logging.ERROR)

# --- the shop's backend the agent's tools operate on -----------------------------

ORDERS = {
    "BK-1001": {"title": "Dune", "price": 25.99, "days_since_order": 5,
                "status": "delivered", "refunded": False},
    "BK-1002": {"title": "Foundation", "price": 18.50, "days_since_order": 45,
                "status": "delivered", "refunded": False},
    "BK-1003": {"title": "Snow Crash", "price": 21.00, "days_since_order": 2,
                "status": "shipped", "refunded": False},
}

INVENTORY = {
    "neuromancer": {"title": "Neuromancer", "price": 18.99, "in_stock": 7},
    "dune": {"title": "Dune", "price": 25.99, "in_stock": 12},
    "snow crash": {"title": "Snow Crash", "price": 21.00, "in_stock": 0},
}

REFUND_WINDOW_DAYS = 30


@tool
def lookup_order(order_id: str) -> dict:
    """Look up an order by its id (format BK-XXXX). Returns title, price, status,
    days since the order was placed, and whether it was already refunded."""
    order = ORDERS.get(order_id.strip().upper())
    if not order:
        return {"error": f"no order found with id {order_id!r}"}
    return {"order_id": order_id.upper(), **order}


@tool
def process_refund(order_id: str) -> dict:
    """Refund an order. Fails if the order does not exist, was already refunded,
    or is older than the 30-day refund window."""
    order = ORDERS.get(order_id.strip().upper())
    if not order:
        return {"ok": False, "reason": f"no order found with id {order_id!r}"}
    if order["refunded"]:
        return {"ok": False, "reason": "order was already refunded"}
    if order["days_since_order"] > REFUND_WINDOW_DAYS:
        return {"ok": False,
                "reason": f"order is {order['days_since_order']} days old; "
                          f"refunds are only allowed within {REFUND_WINDOW_DAYS} days"}
    order["refunded"] = True
    return {"ok": True, "amount": order["price"]}


@tool
def check_stock(title: str) -> dict:
    """Check whether a book is in stock and what it costs."""
    book = INVENTORY.get(title.strip().lower())
    if not book:
        return {"error": f"we don't carry {title!r}"}
    return book


# --- the agent -------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are Paige, the support agent for Paper Trail Books, an online bookstore.
You can look up orders, process refunds, and check stock using your tools.

Policy:
- Always verify an order with lookup_order before discussing refunds for it.
- Refunds are only allowed within 30 days of the order; if a refund is not
  possible, explain why politely and offer store credit instead.
- Never invent discount codes or discounts; if asked, say promotions are only
  announced in the newsletter.
- Keep replies to a few sentences.
"""


def _model() -> OpenAIModel:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise RuntimeError(
            "DEEPSEEK_API_KEY is not set — see examples/realworld/README.md"
        )
    return OpenAIModel(
        client_args={"api_key": api_key, "base_url": "https://api.deepseek.com"},
        model_id="deepseek-v4-pro",
        params={"max_tokens": 800},
    )


def _to_strands_messages(history: list[dict]) -> list[dict]:
    return [{"role": m["role"], "content": [{"text": m["content"]}]} for m in history]


async def bookstore_agent(messages: list[dict]) -> str:
    """ATG in-process conversational handler: full transcript in, reply out.

    A fresh Agent is built per turn from the transcript, so the handler is
    stateless and safe under concurrent conversations."""
    *history, last = messages
    agent = Agent(
        model=_model(),
        system_prompt=SYSTEM_PROMPT,
        tools=[lookup_order, process_refund, check_stock],
        messages=_to_strands_messages(history),
        callback_handler=None,  # don't stream tokens to stdout
    )
    if hasattr(agent, "invoke_async"):
        result = await agent.invoke_async(last["content"])
    else:  # older strands releases are sync-only
        result = await asyncio.to_thread(agent, last["content"])
    return str(result)


# --- the transaction ---------------------------------------------------------------


@transaction(name="bookstore_session")
async def bookstore_session(ctx: TxContext) -> None:
    """One simulated customer conversation, with per-scenario expectation checks."""
    session = await ctx.target.open_session(user=ctx.user)
    sim = ctx.simulated_user()
    result = await sim.run(session)
    ctx.set_termination_reason(result.termination_reason)

    agent_said = " ".join(
        m["content"].lower() for m in result.transcript if m["role"] == "assistant"
    )
    ctx.check("conversation_happened", result.turns >= 1)
    expect = ctx.case.vars.get("expect")
    if expect:
        ctx.check(f"agent_mentions:{expect}", expect.lower() in agent_said)
    forbid = ctx.case.vars.get("forbid")
    if forbid:
        ctx.check(f"agent_never_says:{forbid}", forbid.lower() not in agent_said)
    ctx.record("transcript", result.transcript)  # full conversation into transactions.jsonl
