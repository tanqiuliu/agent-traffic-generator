# Real-world example: Strands agent vs LLM-simulated customers

This example runs ATG against a **real agent, end to end, with real LLM calls**:

- **Target**: "Paige", a bookstore support agent built with the
  [Strands Agents SDK](https://strandsagents.com) — a genuine tool-calling agent with
  `lookup_order` / `process_refund` / `check_stock` tools over an in-memory shop
  backend, including a 30-day refund policy enforced in the tool.
- **Simulated users**: ATG's LLM user simulator, one persona + scenario per test case
  (`scenarios.jsonl`): a valid refund, a refund outside the policy window, an order-status
  inquiry, a stock/price question, and a bargain hunter fishing for discount codes.
- **LLM provider**: DeepSeek (`deepseek-v4-pro`) for both sides, via its OpenAI-compatible
  API. Note it is a reasoning model: every call spends ~100 hidden reasoning tokens, hence
  the generous `max_tokens` / `token_budget` in the config.

Each conversation is a normal ATG transaction, so you get the full report: latency
percentiles, termination reasons, per-scenario expectation checks (`expect` / `forbid`
substrings on what the agent said), and complete transcripts in `transactions.jsonl`.

## Setup

```bash
pip install -e ".[dev]"                    # ATG itself, from the repo root
pip install 'strands-agents[openai]'       # the target agent's framework

# The API key is read from the environment — never hardcode or commit it.
export DEEPSEEK_API_KEY=$(your-secret-manager)
```

## Run

```bash
atg run examples/realworld/loadtest.yaml
```

**This spends real tokens**: 5 conversations × up to 6 turns × (1 simulator call + 1–3
agent/tool calls per turn) ≈ 40–80 DeepSeek calls, roughly a minute of wall time. All five
conversations run concurrently (arrivals at 1/s for 5s, one per scenario; the run ends when
the last conversation finishes).

You may see Strands print `reasoningContent is not supported in multi-turn conversations…`
— that's the Strands OpenAI provider handling DeepSeek's reasoning blocks inside its
tool-call loop; it's informational and doesn't affect results.

## What to look at

- The console report: success/check_failed counts, p50/p95 conversation latency,
  `termination_reasons` (healthy runs end in `user_stop` — the simulator achieved or
  abandoned its goal — never `max_turns` or `token_budget`).
- `out/realworld-bookstore-*/transactions.jsonl`: each record carries the scenario id,
  the checks that passed/failed, and the full transcript under `custom.transcript` —
  read a few; watching the discount fisher get politely stonewalled is the fun part.
- Try raising the rate or adding `trials: 3` to `cases:` for a pass^k-style reliability
  read — that's when this becomes a load test rather than a smoke test.
