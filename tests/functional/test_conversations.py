"""F8/F9: multi-turn sessions over the wire, scripted and LLM-simulated users."""

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_history_grows_across_turns(agent_server, tmp_path):
    """One 3-turn conversation against the OpenAI-compatible endpoint: the server
    must receive 3 completion requests with a client-managed transcript growing
    1 -> 3 -> 5 messages."""
    result, _ = run_config(tmp_path, {
        "targets": {"chat": {"type": "openai_chat",
                             "base_url": f"{agent_server.url}/v1",
                             "model": "mock-model"}},
        "scenarios": [{
            "name": "one-convo", "target": "chat", "transaction": "conversation",
            "simulated_user": {"fixed_turns": ["hi", "tell me more", "thanks, bye"]},
            "cases": {"sources": [{"inline": [{"id": "only"}]}],
                      "sampling": {"replacement": False, "on_exhausted": "stop"}},
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "3s"}]},
        }],
    })
    requests = agent_server.observed("/v1/chat/completions")
    assert len(requests) == 3
    lengths = [len(r["body"]["messages"]) for r in requests]
    assert lengths == [1, 3, 5], lengths
    # Last request carries the full alternating history.
    roles = [m["role"] for m in requests[-1]["body"]["messages"]]
    assert roles == ["user", "assistant", "user", "assistant", "user"]
    sc = scenario_summary(result, "one-convo")
    assert sc["outcomes"]["success"] == 1
    assert sc["termination_reasons"] == {"script_end": 1}


def test_llm_sim_user_stop(agent_server, tmp_path):
    """LLM-simulated user backed by the mock LLM: it scripts 2 user turns then emits
    the stop token, so conversations terminate with user_stop after 2 turns."""
    agent_server.sim_stop_after = 2
    result, records = run_config(tmp_path, {
        "targets": {"chat": {"type": "openai_chat",
                             "base_url": f"{agent_server.url}/v1",
                             "model": "mock-model"}},
        "scenarios": [{
            "name": "llm-sim", "target": "chat", "transaction": "conversation",
            "simulated_user": {
                "model": {"base_url": f"{agent_server.url}/sim/v1", "name": "mock-sim"},
                "persona": "Curious customer",
                "token_budget": 100000,
            },
            "cases": {"sources": [{"inline": [
                {"scenario": "You want to know the store's opening hours."},
            ]}], "sampling": {"replacement": False, "on_exhausted": "stop"}},
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "5s"}]},
        }],
    })
    sc = scenario_summary(result, "llm-sim")
    assert sc["outcomes"]["success"] == 1
    assert sc["termination_reasons"] == {"user_stop": 1}
    assert records[0]["turns"] == 2
    # The simulator called the mock LLM 3 times (turn 1, turn 2, then stop).
    assert len(agent_server.observed("/sim/v1/chat/completions")) == 3
    # The system prompt carried the persona and the scenario from the test case.
    first_sim_call = agent_server.observed("/sim/v1/chat/completions")[0]
    system = first_sim_call["body"]["messages"][0]
    assert system["role"] == "system"
    assert "Curious customer" in system["content"]
    assert "opening hours" in system["content"]


def test_llm_sim_token_budget(agent_server, tmp_path):
    """Token budget is a hard stop: 10 tokens per sim call and a 25-token budget
    allows exactly 3 turns before termination_reason=token_budget."""
    agent_server.sim_stop_after = 100  # never stops on its own
    _, records = run_config(tmp_path, {
        "targets": {"chat": {"type": "openai_chat",
                             "base_url": f"{agent_server.url}/v1",
                             "model": "mock-model"}},
        "scenarios": [{
            "name": "budgeted", "target": "chat", "transaction": "conversation",
            "simulated_user": {
                "model": {"base_url": f"{agent_server.url}/sim/v1", "name": "mock-sim"},
                "token_budget": 25,
            },
            "cases": {"sources": [{"inline": [{"scenario": "chat forever"}]}],
                      "sampling": {"replacement": False, "on_exhausted": "stop"}},
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "5s"}]},
        }],
    })
    assert records[0]["termination_reason"] == "token_budget"
    assert records[0]["turns"] == 3  # 10 -> 20 -> 30 tokens; checked before each turn
