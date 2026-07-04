# Functional Test Design

**Scope:** black-box verification that ATG delivers its user-facing guarantees end-to-end.
Complements the unit/component tests in `tests/` (which exercise Python APIs with in-process
fakes); functional tests live in `tests/functional/` and exercise the system the way a user
does — a YAML config through the CLI — against a real HTTP/SSE server on a local socket.

## Principles

1. **Black box.** Tests drive `atg run` (in-process `cli.main()` for speed; a subprocess for
   the true-CLI cases) with generated YAML configs, and assert on the run artifacts
   (`run.json`, `transactions.jsonl`) — never on engine internals.
2. **Server-side truth.** The mock agent server records every request it sees (arrival
   timestamp, auth headers, body, in-flight count). Rate, tenant isolation, concurrency caps,
   and conversation-history growth are asserted from the *server's* observations, so a bug
   that mis-reports client-side metrics cannot self-certify.
3. **Real transports.** Requests cross a real socket (`ThreadingHTTPServer`), including SSE
   streaming with configurable time-to-first-chunk — so TTFT measurement is validated against
   ground truth the server controls.
4. **Deterministic tolerances.** Timing assertions use generous bounds (rates ±~30%, ordering
   windows ±0.5s) so CI machines under load stay green; correctness assertions (headers,
   counts, outcomes, history) are exact.
5. **Runtime budget.** Stage durations are 1–3s; the whole functional suite must stay under
   ~60s so it runs in CI on every push (separate CI step from unit tests).

## Harness

`tests/functional/mock_server.py` — a threaded HTTP server ("the spy") with:

| Route | Behavior |
|---|---|
| `POST /api/answer` | request/response JSON; configurable `latency` |
| `POST /api/error` | always 500 |
| `POST /api/hang` | sleeps `hang_seconds` before answering |
| `POST /v1/chat/completions` | OpenAI-compatible; streaming SSE with configurable `ttft_delay` / `chunk_delay`, or non-streaming; deterministic replies (`reply-<n_messages>`) |
| `POST /sim/v1/chat/completions` | stateless mock LLM for the *user simulator*: returns scripted user turns, then `###STOP###` after `sim_stop_after` turns; fixed `total_tokens` per call |

Spy state: per-request `{path, t, auth, x_user, body}` plus a high-water mark of concurrent
in-flight requests. `tests/functional/conftest.py` provides the server fixture and a
`run_config()` helper (write YAML → run CLI → parse artifacts).

## Test matrix

| ID | Requirement (design ref) | Verified by | Test |
|---|---|---|---|
| F1 | Precise open-model TPS (§5.2–5.3, req 1) | server-observed arrival count + median gap | `test_rate_control.py::test_open_rate_precision` |
| F2 | Staircase stages (§5.4, req 3) | per-stage counts in run.json ∝ stage rates | `test_rate_control.py::test_staircase_stage_counts` |
| F3 | max_vus cap + drop accounting (§5.3) | server max in-flight ≤ cap; drops in run.json | `test_concurrency.py::test_max_vus_caps_server_side_concurrency` |
| F4 | Closed mode holds concurrency (§5.2) | server max in-flight == N | `test_concurrency.py::test_closed_mode_holds_concurrency` |
| F5 | Tenant credentials + isolation (§6, req 2) | per-tenant auth headers observed server-side; per-pool metrics | `test_multitenancy.py::test_tenant_credentials_reach_the_wire` |
| F6 | Per-tenant traffic patterns / noisy neighbor (§6, req 2) | aggressor burst confined to its stage window while victim runs throughout | `test_multitenancy.py::test_noisy_neighbor_burst_window` |
| F7 | Streaming metrics: TTFT vs latency (§8, §11, req 5) | run.json TTFT ≈ server-configured first-chunk delay | `test_streaming.py::test_ttft_matches_server_delay` |
| F8 | Multi-turn session with client-managed history (§8, req 4/5) | server sees per-turn requests with growing message lists | `test_conversations.py::test_history_grows_across_turns` |
| F9 | LLM-simulated user + stop conditions (§9, req 6) | conversation ends `user_stop` / `token_budget` per mock-LLM script | `test_conversations.py::test_llm_sim_user_stop`, `::test_llm_sim_token_budget` |
| F10 | Dataset-driven cases, exhaust-once (§10, req 7) | server received exactly the corpus, once each | `test_datasets.py::test_dataset_replayed_exactly_once` |
| F11 | CLI contract: run/validate/report exit codes + artifacts (§12) | subprocess `python -m atg.cli` | `test_cli_blackbox.py` |
| F12 | Multiprocess workers share rate & user pools (§5.1, req 1) | workers=2 via CLI; all partitioned users observed server-side | `test_cli_blackbox.py::test_multiprocess_run_covers_all_partitions` |
| F13 | Failure taxonomy: error vs timeout outcomes (§7) | 500s → `error`, hangs → `timeout` in run.json | `test_failures.py` |
| F14 | Anthropic / A2A adapters (§8) | mock protocol servers: SSE streaming + history growth; JSON-RPC task continuity across turns | `test_adapters.py` |
| F15 | Bedrock adapter (§8) | live Converse/ConverseStream against Amazon Nova Micro; opt-in via `ATG_BEDROCK_LIVE=1` | `test_bedrock_live.py` |
| F16 | Prometheus / OTLP export (§11) | live mid-run scrape with growing counters; OTLP push whose sums match run.json | `test_observability.py` |
| F17 | Replay (§12) | identical case input re-sent with original seed; default-to-first-failure selection | `test_replay.py` |
| F18 | Web dashboard (§15.1) | page served self-contained; snapshot fills mid-run; SSE pushes events | `test_ui.py` |

Deliberately not covered here: SIGINT handling (flaky in CI; covered manually), LLM-simulated
users against real LLM APIs (cost; the mock-LLM contract is identical), and multi-host
distribution (not implemented; design §15).

## Running

```bash
pytest tests/functional              # just the functional suite
pytest -m "not functional"           # just unit/component tests
pytest                               # everything
```
