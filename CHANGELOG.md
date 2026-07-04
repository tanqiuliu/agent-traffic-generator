# Changelog

## 0.1.0 (unreleased)

Added after the initial implementation:

- Live web dashboard (design §15.1): `atg run --ui` (or `run.ui: {port, hold}`)
  serves a self-contained page — per-scenario transactions/s with failure and
  drop series, per-second p95 latency charts, TTFT and outcome tiles — fed by
  SSE snapshots from the controller; light/dark theme, zero external assets.

- `atg replay <run_dir> [--tx <case_id>]` re-executes one recorded transaction
  with its original case, user identity, and per-execution seed — defaulting to
  the first failure. Runs now copy their config into the output directory and
  record `seed` on every transaction, so a run dir is self-contained for replay.

- Metrics export for long soaks (design §11): `run.prometheus: {port}` serves a
  dependency-free `/metrics` endpoint (transactions/drops/checks counters plus
  duration and TTFT histograms, all labeled by scenario); `run.otlp: {endpoint,
  interval}` pushes the same aggregates as OTLP/HTTP JSON with a final flush at
  run end. Example: `examples/observability.yaml`.

- Target adapters: `anthropic` (Messages API over httpx with SSE streaming),
  `bedrock` (Converse/ConverseStream via boto3, per-tenant AWS profiles/keys,
  live-tested against Amazon Nova Micro), `a2a` (Agent2Agent JSON-RPC
  `message/send` with server-managed task/context continuity and
  input-required -> AwaitingInput mapping). Examples: `examples/anthropic.yaml`,
  `examples/bedrock_multitenant.yaml`, `examples/a2a.yaml`. The `atg[aws]`
  extra now installs boto3.

Initial implementation (design milestones M1–M4 core):

Initial implementation (design milestones M1–M4 core):

- Open-workload arrival scheduler (constant / Poisson / gamma interarrivals) with staircase,
  ramp, and zero-rate stages; drop-and-count `max_vus` governor; closed-concurrency mode.
- Multiprocess workers (one asyncio loop per process) with plan-time rate sharding, user-pool
  partitioning, and case-feed partitioning; single-process inline mode.
- Generic multi-tenant `User` / `UserPool` with credential providers: static token, API key,
  env var, headers, shell command, AWS profile, custom.
- Targets: `inprocess`, `http`, `openai_chat` (SSE streaming, client-managed history) behind a
  normalized event model with automatic TTFT/turn-latency measurement.
- Simulated users: scripted turn replay and LLM persona/scenario mode with layered stop
  conditions (max turns, stop token, error budget, timeout, token budget).
- Case sources: inline / JSONL / CSV / factory with weights, shuffle, seeds, trials,
  no-replacement exhaustion.
- Metrics: per-scenario/stage/tenant latency + TTFT percentiles, goodput, termination reasons,
  dropped arrivals; artifacts: `run.json`, `transactions.jsonl`; console report.
- CLI: `atg run | validate | plan | report`.
