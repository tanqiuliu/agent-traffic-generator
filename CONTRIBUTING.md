# Contributing to ATG

Thanks for your interest in contributing!

## Development setup

```bash
git clone https://github.com/tanqiuliu/agent-traffic-generator
cd agent-traffic-generator
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## Workflow

- Run the tests: `pytest` (or `pytest -m "not functional"` for the fast unit suite,
  `pytest tests/functional` for the black-box suite — see docs/functional-tests.md)
- Lint: `ruff check .`
- Both must pass in CI before merge.

## What to work on

- The design doc ([docs/design.md](docs/design.md)) is the source of truth; §14 lists the
  milestone plan and §15 the future roadmap. Adapters (Bedrock, Anthropic, A2A) are the most
  contribution-friendly area — subclass `atg.targets.base.BaseTarget`, map protocol events to
  the normalized event model, and the metrics come for free.
- Please open an issue before large changes so we can agree on the design.

## Code conventions

- Python ≥ 3.11, asyncio-first; no blocking calls on the event loop.
- Keep the core dependency set thin (httpx, pydantic, rich, pyyaml); anything heavier goes
  behind an optional extra.
- New engine behavior needs a test in `tests/` — timing-sensitive tests should use generous
  tolerance bounds so CI stays stable.
