# Agent Traffic Generator (ATG) — PRD & Design

**Status:** Draft v1 · 2026-07-03
**Package name:** `atg`

---

## 1. Problem statement

Teams building agentic systems (LLM-backed agents behind request/response APIs, conversational
interfaces, or streaming endpoints) need to load-test them the way they will actually be used:

- multi-turn sessions, not isolated HTTP requests;
- streaming responses, where time-to-first-token matters more than total latency;
- many tenants with distinct credentials and distinct traffic patterns (noisy-neighbor testing);
- precisely controlled arrival rates that can step up/down over time (staircase tests);
- test content that is either scripted, generated from datasets, or produced by an LLM-simulated
  user holding a conversation with the target agent.

Existing tools each cover a slice but nothing covers the intersection:

| Tool | Precise TPS (open model) | Staircase | Multi-turn agent sessions | Streaming metrics (TTFT/ITL) | Multi-tenant identities | Simulated LLM user |
|---|---|---|---|---|---|---|
| Locust | ✗ (closed model; rate coupled to user count) | user-count only | ✗ | ✗ (single scalar latency) | manual | ✗ |
| k6 / Artillery / Gatling | ✓ | ✓ | ✗ | ✗ | manual | ✗ |
| llmperf / genai-perf / vLLM bench / GuideLLM | ✓ | partial | AIPerf only, model-endpoint only | ✓ | ✗ | ✗ |
| τ-bench / τ²-bench / promptfoo / agent-evaluation | ✗ (eval concurrency, not load) | ✗ | ✓ | ✗ | agent-evaluation: per-target AWS profile | ✓ |

ATG's niche is the full intersection: **an open-workload load engine whose unit of work is an
agent transaction (often a multi-turn conversation), generated on behalf of configurable
tenants.** (§17 compares against each framework family in detail.)

## 2. Goals

1. **Rate control.** Generate load at a specified TPS/TPM with an *open workload model* (arrivals
   scheduled independently of completions), plus an optional concurrency-capped and pure
   closed-concurrency mode. Scale across CPU cores via multiple worker processes, each running an
   asyncio event loop.
2. **Multi-tenancy.** A first-class, provider-agnostic `User` (tenant) concept carrying identity,
   credentials, and its own traffic pattern. AWS profiles, API keys, OAuth tokens, GCP/Azure
   identities, or plain usernames are all pluggable credential providers behind one interface.
3. **Time-phased load.** Declarative load schedules composed of stages
   (`rate × duration`, with optional ramps) enabling staircase, spike, and soak tests — per run
   and per user.
4. **Transactions as code.** The unit of work is a `Transaction`: an async Python callable whose
   body is fully user-defined. Typically one agent session; not restricted to that.
5. **Agentic targets.** Adapters for request/response APIs, conversational protocols
   (OpenAI-compatible, Anthropic, Bedrock, A2A), and streaming transports (SSE, WebSocket),
   normalized behind a common `Target` interface with a common event model.
6. **Simulated users.** When the target is conversational, the traffic-side "user" can itself be
   an LLM: persona + scenario driven, with layered stop conditions.
7. **Test-case sources.** Transactions parameterized by code, or sampled from datasets
   (JSONL/CSV/HuggingFace) under a sampling config. Items are static inputs or scenario
   descriptions for simulated-user conversations.
8. **Python-native.** Pure Python ≥3.11, asyncio-first, so users write transactions against the
   async SDKs they already use (openai, anthropic, aioboto3, httpx, websockets).

### Non-goals (v1)

Deferred, not rejected — each has an entry in Future plans (§15):

- A web UI. v1 emits console live-view, JSON/CSV artifacts, and OTLP/Prometheus metrics; a
  first-party dashboard comes later.
- Multi-machine distribution. Single-host multi-process first; the controller/worker protocol is
  designed so a remote-worker transport can be added later.
- Quality *evaluation* of agent outputs. We record transcripts and support optional lightweight
  checkers (assertion hooks), but full LLM-as-judge evaluation pipelines are out of scope —
  transcripts export cleanly to eval tools.
- Voice / full-duplex realtime targets (OpenAI Realtime audio). The event model reserves room for
  them; v1 is text turn-based.

## 3. Why not build on Locust

We evaluated extending Locust (per requirement 8) and decided against it. Recorded here because
it is the biggest architectural fork in the road:

1. **Closed workload core.** Locust's rate control (`constant_throughput`, `constant_pacing`) is
   per-user pacing: total TPS = user count × per-user rate, and when the target slows down the
   generator *silently sends less* (coordinated omission). Agent backends routinely have p99
   latencies of tens of seconds — exactly the regime where a closed model masks degradation. The
   long-open Locust issue #646 ("fixed RPS") and the best-effort `constant_total_ips` plugin
   confirm precise open-model TPS is not natively achievable.
2. **gevent vs asyncio.** Locust runs on gevent greenlets with monkey-patching. The SDKs our
   users must call (openai, anthropic, aioboto3, A2A clients, websockets) are asyncio-first;
   bridging asyncio into gevent is fragile and forfeits the ecosystem.
3. **Single-scalar stats model.** Locust's `request` event carries one `response_time`. Streaming
   metrics (TTFT, inter-token latency) and per-turn/per-transaction hierarchies would all be
   bolted-on custom events, bypassing its stats pipeline — we'd keep the UI and rebuild the rest.
4. **No credential feeder.** Multi-tenant credential distribution across workers is a known
   Locust pain point (issues #561, #1506) requiring custom ZeroMQ messaging.

What we *keep* from Locust: the ergonomics. Weighted user classes, `on_start`/`on_stop`
lifecycle hooks, decorator-registered tasks, and pluggable shapes all reappear in ATG's API.
The engine itself follows GuideLLM's proven layering (scheduler / strategy / backend, asyncio
workers scaled by multiprocessing), k6's arrival-rate semantics (auto-scaled worker pool,
*dropped arrivals counted, never silently deferred*), Gatling's explicit open/closed split, and
AIPerf's multi-turn session datasets.

## 4. Core concepts

```
Run
 └─ Scenario (weighted mix)                 what work, for whom, how fast
     ├─ UserPool → User (tenant)            identity + credentials + client factory
     ├─ LoadProfile → stages                open/closed, rate(t), concurrency caps
     ├─ Transaction (code)                  async fn: one unit of work (e.g. agent session)
     ├─ CaseSource (optional)               dataset/sampler feeding TestCases into transactions
     └─ Target                              protocol adapter to the system under test
SimulatedUser                               LLM persona that converses with a conversational Target
```

- **Run** — one invocation of the tool; owns global wall clock, seed, metrics sink, report.
- **Scenario** — binds a transaction + user pool + target + load profile + optional case source.
  A run holds one or more scenarios executing concurrently (this is how noisy-neighbor is
  expressed: two scenarios, different user pools, different profiles).
- **User** — a tenant identity. Generic: a name plus a credential provider plus arbitrary
  attributes. Not tied to any cloud.
- **Transaction** — user-authored async function; receives a `TxContext`. One transaction
  execution = one sample in transaction-level metrics.
- **TestCase** — the data for one transaction execution: either `input` (static payload) or
  `scenario` (natural-language situation for a simulated user), plus arbitrary vars.
- **Target** — protocol adapter owning session state, emitting normalized `AgentEvent`s.
- **SimulatedUser** — an LLM client + persona + scenario that generates the *user side* of a
  conversation against a conversational target.

## 5. Architecture

```
┌────────────────────────── controller process ──────────────────────────┐
│  config loader → plan compiler → schedule (stages, per-worker shares)  │
│  worker supervisor (spawn/heartbeat)     metrics aggregator → sinks    │
│  live console view                       report writer (JSON/CSV/HTML) │
└───────────────┬───────────────────────────────▲────────────────────────┘
        control channel (mp.Pipe / socket)      │ metric frames (batched)
                ▼                               │
┌── worker process 1..N (one per core, asyncio loop) ─────────────────────┐
│  ArrivalScheduler (per-scenario, this worker's rate share)              │
│    └─ launches Transaction tasks ── TxContext                           │
│         ├─ User (leased from UserPool partition)                        │
│         ├─ TestCase (from CaseSource iterator partition)                │
│         ├─ Target client (per-user connection/session cache)            │
│         └─ SimulatedUser (if conversational)                            │
│  ConcurrencyGovernor (cap + drop accounting)   local MetricsBuffer      │
└─────────────────────────────────────────────────────────────────────────┘
```

### 5.1 Process & concurrency model

- **Controller** (main process): compiles the run plan, spawns `--workers` processes
  (default: `min(cpu_count, ceil(peak_tps / tps_per_worker_budget))`), broadcasts stage
  transitions, aggregates metrics, renders live output, writes the report.
- **Workers**: each is a separate OS process running a single asyncio event loop.
  **Why processes rather than threads:** CPython's Global Interpreter Lock (GIL) allows only one
  thread per process to execute Python bytecode at a time, so OS threads provide concurrency
  (useful for blocking I/O) but *not* CPU parallelism — 8 threads still saturate at ~1 core.
  Processes each get their own interpreter and GIL, so N processes use N cores. This is the
  standard Python scaling pattern: Locust runs one worker *process* per core (`--processes`,
  docs explicitly say threads are not the scaling unit), and GuideLLM/AIPerf are multiprocess
  for the same reason.
  **Why asyncio inside each process rather than a thread pool:** the workload is I/O-bound
  waiting on slow LLM backends. A single event loop multiplexes thousands of in-flight requests
  as coroutines (~KB each, cooperative scheduling), whereas a thread per in-flight session costs
  ~MB of stack plus context-switch and GIL contention, and caps out around hundreds. Threads
  would add cost without adding capability here. So: **asyncio for I/O concurrency within a
  core, processes for parallelism across cores** — one loop comfortably drives hundreds of
  concurrent agent sessions; multiprocessing buys CPU headroom (TLS, JSON, tokenization) and
  fault isolation. (Python 3.13+ free-threading may eventually relax the GIL constraint, but
  the SDK ecosystem is asyncio-first regardless, so the architecture would not change.)
- **Rate sharding**: total rate for a stage is split across workers
  (`worker_rate = stage_rate / N`, with fractional remainders rotated per stage to avoid bias).
  Each worker schedules arrivals independently; the controller verifies achieved aggregate rate
  and reports drift.
- **CPU-heavy steps** (client-side tokenization for ITL, large payload generation) run in a
  `ProcessPoolExecutor` off the event loop — never on it (lesson from LLM-Locust).

### 5.2 Workload models: open vs closed

Two fundamentally different ways to generate load, distinguished by *what triggers the next
unit of work*:

- **Closed model** — a fixed pool of N workers, each starting its next transaction only when
  the previous one finishes. Concurrency is the controlled variable; the arrival rate is a
  *consequence* of target speed: `achieved TPS ≈ N / avg_latency`. When the target slows down,
  the generator automatically slows with it — which *masks degradation* (the "coordinated
  omission" problem): your dashboard shows lower TPS and decent latency right when the system
  is actually falling over. Models user populations that genuinely wait for responses before
  acting (a fixed set of connections, a call-center with N agents). Locust's core is closed.

- **Open model** — transactions are *launched on a schedule*, independent of whether earlier
  ones have completed. Rate is the controlled variable; concurrency is the consequence: if the
  target slows down, in-flight work piles up — exactly like real production traffic, where new
  users arrive regardless of how the backend is doing. This is the model that answers "what
  happens at 10 TPS?", and it is why requirement 1 ("specified TPS") forces an open-model
  engine. k6 (`constant-arrival-rate`), Gatling (`injectOpen`), Artillery phases, and the LLM
  bench tools (vLLM `--request-rate`, genai-perf) all provide it.

Rule of thumb: **open = "hold this rate," closed = "hold this concurrency."** ATG supports
both (`mode: open | closed`) but never mixed within one scenario. In open mode, `max_vus` is
the safety valve: when pile-up hits the cap, further arrivals are dropped *and counted* rather
than deferred — deferring would silently turn the test back into a closed one.

### 5.3 Arrival scheduling (open model)

Per worker, per scenario:

```python
next_t = start
while now() < stage_end:
    await sleep_until(next_t)
    if governor.try_acquire():                  # under max_vus?
        spawn(transaction_task())               # fire-and-forget; completion releases
    else:
        metrics.count("arrivals_dropped")       # k6 semantics: drop & count, never defer
    next_t += interarrival()                    # schedule from ideal time, not from now()
                                                # => no cumulative drift
```

- `interarrival()` is derived from the stage rate and a **burstiness** knob (gamma-distributed
  interarrivals; `burstiness=1.0` → Poisson, `constant` → evenly spaced), following vLLM bench.
- **Rates are arrival rates of transactions**, not requests. A transaction that makes 6 API
  calls at 5 TPS produces ~30 requests/s downstream — the report shows both.
- `max_vus` caps in-flight transactions per scenario. When saturated, arrivals are **dropped and
  counted** (`arrivals_dropped` is a headline metric): the graph of dropped arrivals *is* the
  capacity finding.
- Closed mode (`mode: closed`, `concurrency: N`) is implemented as N loops each running
  transactions back-to-back with optional pacing — for soak tests and fixed-pool semantics
  (§5.2).

### 5.4 Load profiles & stages (staircase)

```yaml
load:
  mode: open                    # open | closed
  burstiness: 1.0               # 0=constant spacing, 1=Poisson, >1 smoother
  max_vus: 500                  # in-flight transaction cap (drop & count beyond)
  stages:
    - {rate: 5/s,  duration: 10m}          # requirement 3, verbatim
    - {rate: 10/s, duration: 5m}
    - {rate: 3/s,  duration: 5m}
    - {rate: 10/s, ramp: 2m}               # linear ramp from previous rate
    - {rate: 10/s, duration: 10m}
```

- Units: `N/s`, `N/m` (TPM), `N/h`; bare numbers = per second.
- `ramp: d` interpolates linearly from the previous stage's ending rate.
- Sugar generator for staircases:
  `stages: staircase(start=5/s, step=5/s, levels=4, level_duration=10m, ramp=1m)`.
- Closed-mode stages use `concurrency:` instead of `rate:` (Gatling `injectClosed` analog).
- Profiles attach at scenario level; since each user pool can be its own scenario, per-user
  traffic patterns (requirement 2) need no extra mechanism.

## 6. Users & multi-tenancy

```python
@dataclass
class User:
    id: str                              # "tenant-a-user-3"
    credentials: CredentialProvider      # resolved lazily, cached, auto-refreshed
    attributes: dict[str, Any] = field(default_factory=dict)   # region, tier, org_id, ...

class CredentialProvider(Protocol):
    async def resolve(self) -> Credentials: ...   # token/keys + expiry; provider refreshes
```

Built-in providers: `StaticToken`, `ApiKey`, `EnvVars`, `AwsProfile` (thin wrapper over the
boto3 chain), `AwsAssumeRole`, `OAuthClientCredentials`, `CommandCredential` (shells out, e.g.
`gcloud auth print-access-token`), and `CustomProvider` (user code). Nothing above the provider
interface knows what a cloud is — this keeps the `User` concept generic (requirement 2).

**UserPool** — declares a set of users and how transactions lease them:

```yaml
user_pools:
  tenant_a:
    users:
      - {id: alice, credentials: {aws_profile: tenant-a}}
      - {id: bob,   credentials: {aws_profile: tenant-a-b}}
  fleet:                                   # template expansion for large pools
    template:
      id: "user-{i}"
      credentials: {api_key_env: "KEY_{i}"}
    count: 50
    lease: round_robin                     # round_robin | random | sticky | exclusive
```

- `exclusive` leases guarantee at most one in-flight transaction per user (for stateful backends
  that reject concurrent sessions); the governor blocks arrivals (and counts drops) when the
  pool is exhausted.
- Pools are **partitioned across workers** at plan time (user 1..25 → worker A, 26..50 → worker
  B), so no cross-process locking is needed for round_robin/sticky/exclusive. `random` with
  shared users is allowed only for stateless credential types.
- Per-user client caches: the target adapter keys connections/sessions by user id, so tenant A's
  TLS sessions, tokens, and HTTP/2 pools never mix with tenant B's.

**Noisy neighbor** is then just composition:

```yaml
scenarios:
  - name: victim
    user_pool: tenant_a
    transaction: my_txns.chat_session
    load: {mode: open, stages: [{rate: 2/s, duration: 30m}]}
  - name: aggressor
    user_pool: tenant_b
    transaction: my_txns.chat_session
    load: {mode: open, stages: [{rate: 0/s, duration: 10m},
                                {rate: 50/s, duration: 10m},
                                {rate: 0/s, duration: 10m}]}
```

All metrics carry `scenario`, `user_pool`, and `user_id` dimensions, so the victim's p99-vs-time
during the aggressor burst falls out of the standard report.

## 7. Transactions

A transaction is an async function registered by decorator; the body is arbitrary code
(requirement 4). `TxContext` is the single argument:

```python
from atg import transaction, TxContext

@transaction(name="agent_session")
async def agent_session(ctx: TxContext):
    """One conversational agent session driven by a simulated user."""
    convo = await ctx.target.open_session(user=ctx.user)
    sim = ctx.simulated_user(persona=ctx.case.vars.get("persona"),
                             scenario=ctx.case.scenario)
    async for turn in sim.drive(convo, max_turns=8):
        ctx.check("turn_nonempty", bool(turn.agent_text))
    await convo.close()

@transaction(name="single_shot")
async def single_shot(ctx: TxContext):
    """Plain request/response — a transaction need not be a conversation."""
    with ctx.timer("invoke"):
        resp = await ctx.target.invoke(ctx.case.input, user=ctx.user)
    ctx.check("status_ok", resp.ok)
```

`TxContext` provides:

| Member | Purpose |
|---|---|
| `ctx.user` | leased `User` (identity, credentials, attributes) |
| `ctx.case` | the `TestCase` (`input`, `scenario`, `vars`) sampled for this execution |
| `ctx.target` | target adapter bound to this scenario, credential-scoped to `ctx.user` |
| `ctx.simulated_user(...)` | factory for a `SimulatedUser` (§9) |
| `ctx.timer(name)` / `ctx.record(name, value)` | custom spans & metrics, tagged with all dimensions |
| `ctx.check(name, ok)` | non-fatal assertion; feeds `checks_failed` metric (llmperf-style quality-under-load) |
| `ctx.log`, `ctx.seed`, `ctx.deadline` | structured logger, per-execution RNG seed, stage-aware timeout |

Semantics:

- **Outcome**: `success` | `check_failed` | `error` | `timeout` | `dropped` (never launched).
  Exceptions mark `error` and are recorded, never crash the worker.
- **Timeout**: per-transaction `timeout` (config) enforced by the engine via cancellation;
  on_cancel the target adapter closes sessions cleanly.
- Lifecycle hooks: `on_user_start` / `on_user_stop` (once per user per worker — login, warmup),
  `on_run_start` / `on_run_stop` (controller side — seed data, teardown). Mirrors Locust's
  `on_start`/`on_stop` ergonomics.

## 8. Targets

One interface, two capability levels; adapters declare what they support.

```python
class Target(Protocol):
    async def invoke(self, input: Any, *, user: User) -> InvokeResult: ...
    def stream(self, input: Any, *, user: User) -> AsyncIterator[AgentEvent]: ...

class ConversationalTarget(Target, Protocol):
    async def open_session(self, *, user: User) -> Session: ...

class Session(Protocol):
    def send(self, message: Message) -> AsyncIterator[AgentEvent]: ...
    async def close(self) -> None: ...
```

**Session-state duality** (the key lesson from the protocol survey): some protocols manage
history server-side (OpenAI Responses `previous_response_id`, A2A task ids, AG-UI threads),
others client-side (Chat Completions, Anthropic Messages — resend full transcript). The
adapter owns this: client-managed adapters keep the transcript inside `Session`; server-managed
adapters keep the session id. Above the adapter, everyone just calls `session.send(msg)`.

**Normalized event model** (vocabulary borrowed from AG-UI):

```
TurnStarted | TextDelta(text) | ToolCallStarted(name, args) | ToolCallResult(...)
| StateDelta(patch) | TurnCompleted(finish_reason, usage) | AwaitingInput | TaskTerminal(status)
| StreamError(err)
```

Adapters map protocol-specific completion signals (`finish_reason`, `message_stop`,
A2A `final: true` / `input-required`, `RUN_FINISHED`) onto `TurnCompleted` / `AwaitingInput` /
`TaskTerminal`. The metrics layer timestamps every event on arrival — TTFT, inter-token latency,
and turn latency are computed in the adapter base class, uniformly, for free (§11).

**v1 adapters:**

| Adapter | Transport | Notes |
|---|---|---|
| `http` | httpx | generic request/response with templated request builder |
| `openai_chat` | httpx + SSE | OpenAI-compatible Chat Completions (covers vLLM, most gateways); client-managed history |
| `openai_responses` | httpx + SSE | server-managed via `previous_response_id` |
| `anthropic` | anthropic SDK | Messages API, streaming |
| `bedrock` | aioboto3 | Converse/ConverseStream + InvokeAgent; natural fit with `AwsProfile` users |
| `a2a` | httpx JSON-RPC + SSE | `message/send` / `message/stream`, `input-required` → `AwaitingInput` |
| `sse` / `websocket` | httpx / websockets | raw streaming escape hatches with user-supplied codec |
| `inprocess` | direct call | wraps any async Python callable — test agents without a network (openevals pattern; also how ATG tests itself) |

Custom adapters: subclass `BaseTarget`, implement `invoke`/`stream`/`open_session`; event
normalization + metrics come from the base class.

## 9. Simulated users (requirement 6)

For conversational targets, the traffic side may need to *be* an agent. `SimulatedUser` is an
LLM client + persona + scenario that produces user turns from the conversation so far.

Design follows the convergent pattern across τ²-bench, promptfoo, openevals, and PyRIT:

```yaml
simulated_user:
  model: {provider: openai, name: gpt-4.1-mini}   # cheap model, independent of target
  persona: "Impatient customer, terse, types in lowercase"
  # scenario comes from the TestCase (dataset-sampled or inline)
  first_speaker: user            # user | agent (τ²: agent greets first — configurable)
  seed_history: []               # optional: start mid-conversation
  stop:                          # layered guards — ALL are active
    max_turns: 10
    stop_token: "###STOP###"     # simulator emits when goal met/impossible
    max_errors: 3
    timeout: 120s
  token_budget: 20_000           # hard cap per conversation (cost control at load scale)
```

- **Scenario schema** (τ² split, simplified for v1): `persona` (stable style) is configured or
  sampled independently from `scenario` (goal, reason for contact, known/unknown info) which
  comes from the test case. The system prompt is a template shipping with ATG, overridable.
- Every conversation records a `termination_reason`
  (`user_stop | agent_stop | max_turns | error_budget | timeout | token_budget`) — a first-class
  metric dimension, since a spike in `max_turns` terminations under load is itself a finding.
- **Scripted mode**: `fixed_turns: [...]` replays a predetermined user script with optional
  per-turn `delay` (AIPerf-style timed session replay) — no LLM cost, deterministic, the right
  default for high-volume load. LLM simulation is for realism at moderate rates; the config makes
  the cost trade-off explicit (`token_budget` required when `model` is set).
- Simulator LLM traffic goes through its own client pool and is **excluded from target metrics**
  but tracked in the run's cost accounting.

## 10. Test cases & datasets (requirement 7)

```python
@dataclass
class TestCase:
    id: str
    input: Any | None = None        # static payload (request/response targets)
    scenario: str | None = None     # situation description (simulated-user targets)
    vars: dict[str, Any] = field(default_factory=dict)
```

Sources, unified behind `CaseSource` (an async iterator, partitioned across workers):

```yaml
cases:
  sources:
    - name: refunds
      weight: 3                                # weighted mix across sources
      dataset: {path: data/refunds.jsonl}      # jsonl | csv | huggingface: org/name?split=test
      map: {scenario: "$.situation", vars.persona: "$.persona"}   # field mapping
    - name: smoke
      weight: 1
      inline:
        - {input: {prompt: "hello"}}
  sampling:
    order: shuffle              # sequential | shuffle | random
    seed: 42
    replacement: true           # loop forever (load runs) vs exhaust-once (eval-style runs)
  trials: 1                     # τ-bench-style repetition: N executions per case
```

- Weighted interleaving across sources = HF `interleave_datasets(probabilities=...)` semantics.
- `replacement: false` + `on_exhausted: stop|hold` lets a run end when the corpus is consumed.
- Code-defined cases: a scenario can instead point at a generator function
  (`cases: {factory: my_txns.make_cases}`) for fully synthetic data.
- The per-execution seed (`ctx.seed`) is derived from `(run_seed, case_id, trial)` so any single
  transaction is reproducible in isolation (`atg replay --tx <id>`).

## 11. Metrics & reporting

Three levels, all dimensioned by `scenario / user_pool / user_id / case_source / stage`:

1. **Transaction**: latency (end-to-end), outcome counts, turns per session, tokens in/out,
   checks failed, termination_reason.
2. **Turn / request**: turn latency, **TTFT** (first `TextDelta` after send), **ITL/TPOT**
   (inter-token deltas; tokenization off-loop), tool-call counts, per-request status.
3. **Engine health**: achieved vs target arrival rate (drift %), `arrivals_dropped`, in-flight
   VUs, worker CPU/loop-lag — so a report can distinguish "SUT degraded" from "generator
   saturated" (loop-lag > threshold flags the run as invalid).

Aggregations: p50/p90/p95/p99 + mean/max over sliding windows and per stage.
**Goodput** (vLLM's SLO-conditioned throughput) is configurable:
`goodput: {ttft: 1500ms, tx_latency: 30s}` → fraction/rate of transactions meeting all SLOs.

Outputs:
- Live console (rich): per-stage rate, achieved TPS, p95 TTFT, drops, errors.
- `run.json` (full summary), `transactions.jsonl` (per-execution records incl. transcript refs),
  `transcripts/` (full conversations, for downstream eval tooling), CSV extracts.
- OTLP export + Prometheus endpoint for long soaks.

## 12. Configuration & CLI

A run = one YAML file + Python modules it references. Everything shown above composes:

```yaml
# loadtest.yaml
run:
  name: noisy-neighbor-staircase
  seed: 7
  workers: auto
  outputs: [console, json, otlp]
  goodput: {ttft: 1500ms, tx_latency: 30s}

targets:
  prod_agent:
    type: bedrock
    agent_id: XYZ
    region: us-west-2

user_pools: { ... §6 ... }
scenarios:  [ ... §6 noisy-neighbor example, each with load:, transaction:, cases: ... ]
```

```bash
atg run loadtest.yaml                     # execute
atg run loadtest.yaml --override scenarios.aggressor.load.stages[1].rate=100/s
atg validate loadtest.yaml               # compile plan, print resolved schedule, no traffic
atg plan loadtest.yaml                   # render rate-vs-time chart of the schedule (dry run)
atg replay --run out/… --tx <id>         # re-execute one transaction with its original seed
atg report out/run.json                  # re-render report from artifacts
```

Python-first is equally supported (the YAML is just a constructor for these objects):

```python
run = Run(scenarios=[Scenario(transaction=agent_session, target=..., users=..., load=...)])
asyncio.run(run.execute())
```

## 13. Package layout

```
atg/
  engine/        # controller, worker, arrival scheduler, governor, plan compiler
  users/         # User, UserPool, credential providers
  targets/       # base + adapters (http, openai_chat, openai_responses, anthropic,
                 #                  bedrock, a2a, sse, websocket, inprocess)
  sim/           # SimulatedUser, personas, prompts, scripted replay
  cases/         # TestCase, CaseSource, dataset loaders, samplers
  metrics/       # event timestamping, aggregation, goodput, exporters (otlp, prometheus)
  config/        # YAML schema (pydantic), overrides, plan rendering
  cli/
  report/
```

Dependencies (deliberately thin core): `httpx`, `websockets`, `pydantic`, `rich`, `pyyaml`.
Extras: `atg[bedrock]` (aioboto3), `atg[anthropic]`, `atg[openai]`, `atg[hf]` (datasets),
`atg[otel]`.

## 14. Milestones

| Phase | Scope | Exit criterion |
|---|---|---|
| **M1 — Engine core** | open/closed scheduler, stages/staircase, multiprocess workers, governor + drop accounting, `http` + `inprocess` targets, single user, console+JSON output | 100 TPS staircase against a mock server with <1% rate drift; drops counted correctly when capped |
| **M2 — Multi-tenant** | User/UserPool, credential providers (static, env, AWS profile), pool partitioning, per-scenario profiles, dimensioned metrics | noisy-neighbor demo: victim p99 shift visible in report, per-tenant breakdown correct |
| **M3 — Agentic targets** | event model, `openai_chat`, `anthropic`, `bedrock`, SSE/WS; TTFT/ITL/goodput | streaming metrics validated against vLLM bench on the same endpoint (±5%) |
| **M4 — Conversations** | Session API, SimulatedUser (LLM + scripted), stop conditions, transcripts, token budgets | multi-turn session load with termination_reason breakdown; scripted replay deterministic |
| **M5 — Datasets & polish** | CaseSource (jsonl/csv/HF), sampling, trials, replay CLI, `a2a` + `openai_responses` adapters, OTLP/Prometheus | dataset-driven mixed-scenario run reproducible from seed |

## 15. Future plans (post-v1)

> **Status update:** items originally listed here as future work have started landing in
> 0.1: the web UI (`atg run --ui`, SSE + self-contained page — v1 of item 1, without live
> rate controls or the transcript browser yet), Prometheus/OTLP export, `atg replay`, and
> the Anthropic/Bedrock/A2A adapters (item 5 partially). See CHANGELOG.md.

Roughly in priority order:

1. **Web UI.** A first-party dashboard served by the controller (`atg run --ui`): live charts of
   target-vs-achieved rate, latency/TTFT percentiles, drops and errors per stage; per-tenant
   breakdown views (the noisy-neighbor victim/aggressor overlay); a transcript browser for
   sampled conversations; start/stop and live rate override controls. Architecture is already
   shaped for this: the controller aggregates all metric frames, so the UI is a consumer of the
   same stream that feeds `run.json`/OTLP — a FastAPI + websocket app, no engine changes.
   Locust's UI is the ergonomic reference; ours must additionally render transaction/
   conversation-level views, not just requests.
2. **Distributed multi-host workers.** Promote the controller↔worker channel from a local pipe
   to gRPC/ZeroMQ so workers can run on remote hosts (rate sharding and pool partitioning
   already assume no shared memory). Needed only beyond ~10k concurrent sessions or when
   generating from multiple regions.
3. **Capacity-search profile.** GuideLLM-style `sweep` mode: automatically ramp rate to find
   the maximum load that still meets the goodput SLOs, bracketing with a baseline run —
   answers "what's our capacity?" without hand-tuning a staircase.
4. **Evaluation integration.** Optional post-run LLM-as-judge scoring over recorded transcripts
   (rubrics per case source), and τ-bench-style pass^k reliability aggregation over `trials` —
   quality-under-load as a first-class report section rather than an external step.
5. **More target adapters.** MCP (`tools/call` against an agent exposed as an MCP server),
   AG-UI, gRPC streaming; contributions likely once `BaseTarget` is stable.
6. **Voice / full-duplex realtime targets.** OpenAI Realtime (WebSocket audio) and similar; the
   turn-based orchestrator needs a tick/stream-based variant (τ²-bench's half-duplex vs
   full-duplex split is the precedent).
7. **Fault injection.** Client-side chaos knobs (abort mid-stream, stall reads, drop
   connections) to test target/gateway resilience under concurrent load.

## 16. Open questions

1. **Rate semantics under `exclusive` leases** — when the pool is exhausted, is a dropped arrival
   an engine artifact or a finding? Current answer: count separately as `arrivals_dropped{reason=pool_exhausted}`.
2. **Simulated-user fidelity** — recent literature ("Lost in Simulation", 2026) questions LLM
   user-sims as behavioral proxies. For *load* purposes fidelity matters less than for evals,
   but we should document the caveat and keep scripted mode the default.

## 17. Comparison with existing frameworks & value proposition

Four framework families overlap with ATG. For each: what it does well, why it doesn't cover
this use case, and what ATG deliberately borrows from it.

### 17.1 General-purpose load testers — Locust, k6, Gatling, Artillery, JMeter

*Good at:* calibrated load at scale, staircase/ramp profiles (k6 `ramping-arrival-rate`,
Gatling injection DSL, Artillery phases), distributed generation, mature reporting.

*Why they fall short here:*
- The unit of work is an HTTP request (or a script of requests). There is no concept of a
  multi-turn session with accumulating conversation state, no simulated interlocutor, and no
  way to express "keep talking until the agent resolves the issue."
- Streaming is opaque: one scalar `response_time` per request. TTFT and inter-token latency —
  the metrics that actually matter for LLM UX — are invisible without invasive customization.
- Multi-tenant identity is manual: CSV feeders of credentials at best, with no per-tenant load
  shape, no per-tenant client/session isolation, and no per-tenant metric dimensions.
- k6/Gatling/Artillery are not Python: transactions can't reuse the team's existing agent SDK
  code. Locust is Python but gevent-based (§3), which conflicts with asyncio-first LLM SDKs.

*ATG borrows:* the open-workload arrival-rate executor and drop-and-count semantics (k6), the
explicit open/closed split and staircase DSL (Gatling), declarative phases (Artillery), and
weighted user classes + lifecycle hooks + decorator ergonomics (Locust).

### 17.2 LLM inference benchmarks — llmperf, genai-perf/AIPerf, vLLM bench, GuideLLM, llmeter

*Good at:* precise request rates with Poisson/gamma interarrivals, first-class streaming
metrics (TTFT/ITL/TPOT), goodput, capacity sweeps.

*Why they fall short here:* they benchmark a *model endpoint*, not an *agent system*. Inputs
are synthetic token blobs or fixed prompt files; there is no application-level transaction
logic, no tool-calling/agent protocols (A2A, Bedrock agents), no simulated user, and no
multi-tenancy (AIPerf's multi-turn sessions are replayed transcripts against a bare endpoint,
the closest any of them gets). They answer "how fast is my inference server," not "what happens
to tenant A's sessions when tenant B bursts."

*ATG borrows:* the scheduler/strategy/backend layering and multiprocess-asyncio worker design
(GuideLLM), burstiness-shaped interarrivals and SLO-conditioned goodput (vLLM bench), TTFT/ITL
measurement methodology and off-loop tokenization (genai-perf, LLM-Locust), timed session
replay as a scripted-traffic format (AIPerf).

### 17.3 Agent evaluation & simulation — τ-bench/τ²-bench, promptfoo, awslabs/agent-evaluation, openevals, PyRIT

*Good at:* LLM-simulated users with personas and scenarios, multi-turn orchestration with
layered stop conditions, transcript judging.

*Why they fall short here:* they are correctness tools, not load tools. Concurrency knobs
exist only to finish eval suites faster; there is no arrival-rate control, no load shapes, no
streaming latency metrics, and (except agent-evaluation's per-target `aws_profile`) no tenant
concept. Running τ-bench at 10 TPS is not a supported or sensible operation.

*ATG borrows:* the persona/scenario schema and termination-reason taxonomy (τ²-bench), the
simulated-user stop-token/max-turns pattern (promptfoo, openevals), per-target cloud profiles
(agent-evaluation), trials-based repetition and pass^k-style aggregation (τ-bench, future §15).

### 17.4 Commercial agent-simulation platforms — Maxim, Future AGI, etc.

Closest in spirit ("simulate personas at concurrency"), but closed-source, eval-centric,
priced per conversation, without precise rate control or staircase profiles, and not something
you can point at an internal Bedrock endpoint with your own credential chain and run in CI.

### 17.5 The value proposition

ATG's value is the *intersection*, which no surveyed tool occupies (§1 table):

1. **Load semantics for conversations.** The schedulable, rate-controlled unit is an agent
   transaction — typically a whole multi-turn session — with open-model TPS, staircase stages,
   and drop accounting. Load tools give you this for requests; eval tools give you
   conversations without load; ATG gives you both at once.
2. **Multi-tenancy as a first-class dimension.** Generic users with pluggable credentials, per
   tenant load shapes, isolated client pools, and per-tenant metrics make noisy-neighbor and
   fairness testing a config file rather than a custom harness. No surveyed tool has this.
3. **The metrics agent operators actually need**, jointly: TTFT/ITL/goodput (from the inference
   benchmarks) × per-tenant/per-stage dimensions (from load tools) × turns, termination reasons
   and transcript capture (from eval tools) — plus engine-health metrics that tell you when the
   *generator* is the bottleneck, so findings are trustworthy.
4. **Traffic that behaves like users**, priced sanely: scripted/replayed sessions by default
   for high-volume load, LLM-simulated users with hard token budgets when realism matters.
5. **Python-asyncio-native transactions**: teams drop their existing openai/anthropic/aioboto3
   agent-client code into a `@transaction` unmodified — no DSL, no JS runtime, no gevent
   monkey-patching.

**When *not* to use ATG** (honest scoping keeps the project focused):
- Benchmarking a raw model server's tokens/sec → vLLM bench or GuideLLM.
- Correctness/quality evaluation of agent behavior → τ-bench, promptfoo, LangSmith (ATG's
  transcripts export to them; deeper integration is future work, §15).
- Plain HTTP load on a non-agentic service → k6 or Locust.

## Appendix A — research sources

Engine & rate control: Locust docs (locustfile, custom load shapes, distributed, issue #646/#1506),
k6 executors & open-vs-closed docs, Artillery phases, Gatling injection DSL, GuideLLM,
vLLM `bench serve` (burstiness, goodput), NVIDIA genai-perf/AIPerf (multi-turn sessions, trace
replay), llmperf, LLM-Locust (off-loop tokenization).
Agent simulation & protocols: τ-bench / τ²-bench (task schema, user-sim strategies, termination
reasons, pass^k), awslabs/agent-evaluation (per-target `aws_profile`, evaluator-driven tests),
awslabs/llmeter, promptfoo `simulated-user`, LangSmith/openevals `run_multiturn_simulation`,
Microsoft PyRIT orchestrators, A2A spec, AG-UI event taxonomy, OpenAI Responses/Realtime,
Anthropic Messages, HF `datasets` interleaving.
