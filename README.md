# ATG — Agent Traffic Generator

[![CI](https://github.com/tanqiuliu/agent-traffic-generator/actions/workflows/ci.yml/badge.svg)](https://github.com/tanqiuliu/agent-traffic-generator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

Open-workload load testing for **agentic systems**: rate-controlled, multi-tenant, multi-turn.

Load-testing tools treat requests as the unit of work; agent-evaluation tools hold
conversations but can't apply calibrated load. ATG does both at once: it schedules
**transactions** (typically whole multi-turn agent sessions) at a precise TPS on behalf of
**users** (tenants with their own credentials and traffic patterns), and measures what agent
operators actually need — TTFT, per-tenant latency percentiles, goodput, and dropped arrivals.

See [docs/design.md](docs/design.md) for the full PRD/design and comparison with existing
frameworks (Locust, k6, GuideLLM, τ-bench, …).

## Features

- **Open workload model** — arrivals are scheduled independently of completions ("hold this
  rate"), so a slowing target shows up as pile-up and drops instead of silently reduced load.
  Closed mode ("hold this concurrency") is also available.
- **Staircase / ramp / spike profiles** — declarative stages: `[{rate: 5/s, duration: 10m},
  {rate: 10/s, duration: 5m}, …]`, with linear ramps and a staircase generator.
- **Multi-tenant users** — a generic `User` concept with pluggable credential providers
  (API keys, env vars, AWS profiles, shell commands, custom). Per-tenant load shapes make
  noisy-neighbor tests a config file, not a custom harness.
- **Transactions as code** — `@transaction` async functions using any asyncio SDK; or use the
  built-in `invoke` / `conversation` transactions with zero code.
- **Agentic targets** — `openai_chat` (OpenAI-compatible, streaming SSE), `anthropic`
  (Messages API, streaming), `bedrock` (Converse/ConverseStream, per-tenant AWS profiles),
  `a2a` (Agent2Agent JSON-RPC with task continuity), generic `http`, and `inprocess`
  (wrap any Python callable).
- **Simulated users** — scripted turn replay (deterministic, free) or LLM-driven persona +
  scenario conversations with layered stop conditions and token budgets.
- **Dataset-driven cases** — JSONL/CSV/inline sources with weights, shuffling, seeds, trials.
- **Metrics that matter** — TTFT, transaction latency percentiles, goodput (SLO-conditioned
  throughput), termination reasons, drops — dimensioned by scenario, stage, and tenant.
  For long soaks: a Prometheus `/metrics` endpoint and OTLP/HTTP push
  (`run.prometheus` / `run.otlp`, see [examples/observability.yaml](examples/observability.yaml)).
- **Scales across cores** — one asyncio event loop per worker process; rate and user pools are
  sharded across workers at plan time.
- **Live dashboard** — `atg run … --ui` serves a self-contained web dashboard (no CDN assets):
  per-scenario rate/failure/drop and p95-latency charts, TTFT, and outcome tiles, streamed
  over SSE ([examples/dashboard.yaml](examples/dashboard.yaml)).

## Install

```bash
pip install -e ".[dev]"          # from a checkout
```

## Quickstart

```bash
atg run examples/quickstart/loadtest.yaml     # noisy-neighbor demo vs a mock agent
atg plan examples/quickstart/loadtest.yaml    # render the rate schedule without running
atg validate examples/quickstart/loadtest.yaml
atg replay out/quickstart-<stamp>             # re-run the first failed transaction
atg replay out/quickstart-<stamp> --tx <id>   # ...or a specific case, original seed
```

A minimal config:

```yaml
run: { name: smoke, seed: 7 }

targets:
  chat:
    type: openai_chat
    base_url: https://api.openai.com/v1
    model: gpt-4.1-mini

user_pools:
  keys:
    users:
      - { id: key-1, credentials: { api_key_env: OPENAI_API_KEY } }

scenarios:
  - name: staircase
    target: chat
    user_pool: keys
    transaction: invoke
    load:
      mode: open
      stages:
        - { rate: 1/s, duration: 60s }
        - { rate: 2/s, duration: 60s }
    cases:
      sources:
        - inline:
            - { input: "Summarize the plot of Hamlet in two sentences." }
```

Custom transactions are plain async Python:

```python
from atg import TxContext, transaction

@transaction(name="agent_session")
async def agent_session(ctx: TxContext) -> None:
    session = await ctx.target.open_session(user=ctx.user)
    sim = ctx.simulated_user()                    # persona/scenario from the test case
    result = await sim.run(session)
    ctx.set_termination_reason(result.termination_reason)
    ctx.check("resolved", result.turns > 0)
```

Reference it from YAML (`transaction: my_module:agent_session` or the registered name) and
list the module under `run.modules`.

## Running tests

Two suites, both run in CI on every push:

```bash
pip install -e ".[dev]"

pytest                        # everything (~45s)
pytest -m "not functional"    # unit/component tests only (fast, in-process fakes)
pytest tests/functional       # black-box functional tests (real HTTP/SSE server + CLI)
ruff check .                  # lint
```

- **Unit/component tests** (`tests/`) exercise the Python APIs directly — scheduler math,
  pools, samplers, adapters against mock transports.
- **Functional tests** (`tests/functional/`, marker `functional`) drive `atg run` with
  generated YAML configs against a spy-instrumented local HTTP/SSE server, asserting rates,
  tenant headers, concurrency caps, and TTFT from the *server's* observations. The design and
  requirement-to-test matrix live in [docs/functional-tests.md](docs/functional-tests.md).

Timing-sensitive assertions use generous tolerances; if a functional test flakes on a heavily
loaded machine, re-run it in isolation before suspecting a regression.

## Status

Alpha (`0.1.x`). Implemented: open/closed engine with staircase stages, multiprocess workers,
multi-tenant user pools, `http` / `inprocess` / `openai_chat` / `anthropic` / `bedrock` / `a2a`
targets, scripted + LLM simulated users, dataset case sources, goodput metrics, CLI
(`run` / `validate` / `plan` / `report` / `replay`), Prometheus/OTLP export, live web
dashboard (`--ui`). Planned next (design §14–15): capacity-search sweep profile, multi-host
distribution. Contributions welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT
