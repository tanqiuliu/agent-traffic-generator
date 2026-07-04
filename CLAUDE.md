# ATG — Agent Traffic Generator

Open-workload load testing for agentic systems (multi-turn, multi-tenant, rate-controlled).
The design doc is the source of truth: `docs/design.md` (architecture, §-references used in
code comments); `docs/functional-tests.md` maps requirements to functional tests.

## Commands

```bash
pip install -e ".[dev]"            # setup (venv lives at .venv/)
pytest                             # full suite (~60s)
pytest -m "not functional"         # fast unit/component tests only
pytest tests/functional            # black-box suite (real sockets + CLI)
ruff check .                       # lint — must pass before committing
atg run|validate|plan|report|replay …
```

Both test suites and lint must be green before a commit. Timing-sensitive tests use generous
tolerances; a lone functional flake on a loaded machine → re-run before suspecting code.

Live/paid tests are opt-in and frugal:
- Bedrock: `ATG_BEDROCK_LIVE=1 pytest tests/functional/test_bedrock_live.py` — uses Amazon
  Nova Micro (cheapest Converse model; Anthropic models are Marketplace-blocked on this
  account). AWS profiles on this machine.
- DeepSeek api key(used in examples/realworld): `DEEPSEEK_API_KEY`.
  Never hardcode or commit keys — env vars only.

## Layout

`src/atg/` — `engine/` (controller, worker, arrival scheduler, governor, replay),
`targets/` (protocol adapters over a normalized event model in `base.py`/`events.py`),
`users/` (tenants, credential providers, pools), `sim/` (simulated users), `cases/`
(datasets/sampling), `metrics/` (aggregation + Prometheus/OTLP exporters), `ui/` (dashboard),
`config/` (pydantic schema + rate/duration parsing), `cli.py`.

Tests: `tests/` (unit, in-process fakes) and `tests/functional/` (drive the CLI against the
spy-instrumented `mock_server.py`; assert from the *server's* observations, not ATG's own
records).

## Invariants

- **Open-model semantics are sacred**: arrivals are scheduled from ideal timestamps, never
  from `now()`; when capacity is exceeded, arrivals are *dropped and counted* — never
  silently deferred. Ramp stages integrate the rate function (`scheduler.py`), not 1/rate.
- **asyncio-first, never block the event loop**: sync SDKs (boto3) go through
  `asyncio.to_thread` / thread-pumped queues; CPU-heavy work stays off the loop.
- **Workers share nothing at runtime**: rate shares, user-pool partitions, and case-feed
  partitions are deterministic functions of `(worker_index, worker_count)` at plan time.
- **Thin core deps** (httpx, pydantic, rich, pyyaml); anything heavier goes behind an
  optional extra (`atg[aws]`, …). Exporters/UI are stdlib + httpx by design.
- New target adapters subclass `BaseTarget`/`Session` and map protocol events onto the
  normalized event model — TTFT/turn metrics then come free from the base class.
- Determinism: every RNG is seeded from config; per-transaction `seed` is recorded so
  `atg replay` can reproduce any single transaction.

## When shipping a feature

One commit per feature, including: functional test(s), an example YAML under `examples/`
when it's user-facing, and doc updates (README features/status, CHANGELOG, and the design
doc / functional-test matrix when applicable).
