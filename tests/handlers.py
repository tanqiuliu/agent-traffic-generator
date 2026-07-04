"""Shared in-process agent handlers and transactions for the test suite."""

import asyncio

from atg import TxContext, transaction


async def echo(input):
    return {"echo": input}


async def slow(input):
    await asyncio.sleep(0.4)
    return "done"


async def failing(input):
    raise RuntimeError("boom")


async def chat(messages):
    return f"reply-{len(messages)}"


async def streaming_chat(messages):
    for chunk in ("hello", " ", "world"):
        await asyncio.sleep(0.005)
        yield chunk


@transaction(name="test_check_fail")
async def check_fail_txn(ctx: TxContext):
    ctx.check("always_fails", False)


@transaction(name="test_custom_metric")
async def custom_metric_txn(ctx: TxContext):
    with ctx.timer("step"):
        await asyncio.sleep(0.01)
    ctx.record("user_attr", ctx.user.attributes.get("tier"))
