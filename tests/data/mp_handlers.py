"""Handler module for the multiprocess test; loaded via run.modules in worker processes."""


async def echo(input):
    return {"ok": True}
