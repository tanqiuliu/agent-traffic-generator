# Changelog

## 0.1.0 (unreleased)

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
