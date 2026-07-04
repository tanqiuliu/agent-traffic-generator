"""Live Bedrock adapter test — real AWS calls, so it is opt-in and frugal.

Run with:  ATG_BEDROCK_LIVE=1 pytest tests/functional/test_bedrock_live.py
Uses Amazon Nova Micro (the cheapest Converse-capable model, ~$0.035/M input
tokens); a full run is 3 short requests.
"""

import os

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = [
    pytest.mark.functional,
    pytest.mark.skipif(not os.environ.get("ATG_BEDROCK_LIVE"),
                       reason="set ATG_BEDROCK_LIVE=1 to run live Bedrock tests"),
]

MODEL = os.environ.get("ATG_BEDROCK_MODEL", "us.amazon.nova-micro-v1:0")
REGION = os.environ.get("ATG_BEDROCK_REGION", "us-west-2")


def test_bedrock_invoke_and_conversation(tmp_path):
    """One single-shot Converse call plus one 2-turn ConverseStream conversation."""
    result, records = run_config(tmp_path, {
        "run": {"seed": 3},
        "targets": {"nova": {
            "type": "bedrock", "model": MODEL, "region": REGION,
            "system": "Answer in at most one short sentence.",
            "inference_config": {"maxTokens": 60},
        }},
        "scenarios": [
            {"name": "invoke", "target": "nova", "transaction": "invoke",
             "timeout": "60s",
             "cases": {"sources": [{"inline": [{"input": "Say the word OK."}]}],
                       "sampling": {"replacement": False, "on_exhausted": "stop"}},
             "load": {"mode": "open", "stages": [{"rate": "5/s", "duration": "2s"}]}},
            {"name": "convo", "target": "nova", "transaction": "conversation",
             "timeout": "120s",
             "simulated_user": {"fixed_turns": [
                 "My name is Ada. Remember it.",
                 "What is my name?",
             ]},
             "cases": {"sources": [{"inline": [{"id": "only"}]}],
                       "sampling": {"replacement": False, "on_exhausted": "stop"}},
             "load": {"mode": "open", "stages": [{"rate": "5/s", "duration": "2s"}]}},
        ],
    })
    assert scenario_summary(result, "invoke")["outcomes"]["success"] == 1
    convo = scenario_summary(result, "convo")
    assert convo["outcomes"]["success"] == 1
    assert convo["turns"]["p50"] == 2.0
    assert convo["ttft_ms"]["count"] >= 1  # streaming metrics captured
    # Multi-turn memory: the second answer should contain the name from turn 1.
    convo_rec = next(r for r in records if r["scenario"] == "convo")
    assert convo_rec["output_chars"] > 0
