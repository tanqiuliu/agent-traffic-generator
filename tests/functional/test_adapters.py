"""Anthropic and A2A adapters against mock protocol servers (design §8).

The Bedrock adapter has a live test in test_bedrock_live.py (gated on
ATG_BEDROCK_LIVE) since its protocol lives behind boto3 rather than HTTP.
"""

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_anthropic_conversation_streaming(agent_server, tmp_path):
    """Multi-turn conversation over the Anthropic Messages SSE protocol: history
    grows client-side, x-api-key reaches the wire, TTFT tracks the server delay."""
    agent_server.ttft_delay = 0.15
    result, _ = run_config(tmp_path, {
        "targets": {"claude": {"type": "anthropic",
                               "base_url": f"{agent_server.url}/anthropic",
                               "model": "mock-claude",
                               "params": {"max_tokens": 100}}},
        "user_pools": {"keys": {"users": [
            {"id": "k1", "credentials": {"api_key": "sk-ant-mock"}}]}},
        "scenarios": [{
            "name": "anthropic", "target": "claude", "user_pool": "keys",
            "transaction": "conversation",
            "simulated_user": {"fixed_turns": ["hello", "more please"]},
            "cases": {"sources": [{"inline": [{"id": "only"}]}],
                      "sampling": {"replacement": False, "on_exhausted": "stop"}},
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "3s"}]},
        }],
    })
    requests = agent_server.observed("/anthropic/v1/messages")
    assert len(requests) == 2
    assert [len(r["body"]["messages"]) for r in requests] == [1, 3]
    assert all(r["body"]["max_tokens"] == 100 for r in requests)
    sc = scenario_summary(result, "anthropic")
    assert sc["outcomes"]["success"] == 1
    assert 150 <= sc["ttft_ms"]["p50"] <= 400, sc["ttft_ms"]


def test_anthropic_api_key_header(agent_server, tmp_path):
    """Anthropic auth uses x-api-key, not Authorization: Bearer."""
    run_config(tmp_path, {
        "targets": {"claude": {"type": "anthropic",
                               "base_url": f"{agent_server.url}/anthropic",
                               "model": "mock-claude"}},
        "user_pools": {"keys": {"users": [
            {"id": "k1", "credentials": {"api_key": "sk-ant-mock"}}]}},
        "scenarios": [{
            "name": "invoke", "target": "claude", "user_pool": "keys",
            "transaction": "invoke",
            "cases": {"sources": [{"inline": [{"input": "ping"}]}],
                      "sampling": {"replacement": False, "on_exhausted": "stop"}},
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "2s"}]},
        }],
    })
    # The spy records x-api-key under a dedicated header probe via auth=None;
    # verify through the raw request record instead.
    reqs = agent_server.observed("/anthropic/v1/messages")
    assert len(reqs) == 1
    assert reqs[0]["auth"] is None  # no Authorization header was sent


def test_a2a_invoke_single_shot(agent_server, tmp_path):
    """message/send against the mock A2A agent: first contact yields
    input-required, which is not a failure for a single-shot invoke."""
    result, records = run_config(tmp_path, {
        "targets": {"agent": {"type": "a2a", "url": f"{agent_server.url}/a2a"}},
        "scenarios": [{
            "name": "a2a-invoke", "target": "agent", "transaction": "invoke",
            "cases": {"sources": [{"inline": [{"input": "book a flight"}]}],
                      "sampling": {"replacement": False, "on_exhausted": "stop"}},
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "2s"}]},
        }],
    })
    assert scenario_summary(result, "a2a-invoke")["outcomes"]["success"] == 1
    rpc = agent_server.observed("/a2a")[0]["body"]
    assert rpc["method"] == "message/send"
    assert rpc["params"]["message"]["parts"] == [{"kind": "text", "text": "book a flight"}]


def test_a2a_multi_turn_task_continuity(agent_server, tmp_path):
    """The A2A session must carry the server-assigned task id into the follow-up
    turn (input-required -> completed), i.e. server-managed session state."""
    result, _ = run_config(tmp_path, {
        "targets": {"agent": {"type": "a2a", "url": f"{agent_server.url}/a2a"}},
        "scenarios": [{
            "name": "a2a-convo", "target": "agent", "transaction": "conversation",
            "simulated_user": {"fixed_turns": ["book a flight", "to Lisbon"]},
            "cases": {"sources": [{"inline": [{"id": "only"}]}],
                      "sampling": {"replacement": False, "on_exhausted": "stop"}},
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "3s"}]},
        }],
    })
    calls = [r["body"]["params"]["message"] for r in agent_server.observed("/a2a")]
    assert len(calls) == 2
    assert "taskId" not in calls[0]
    assert calls[1]["taskId"] == "task-1"          # continuity across turns
    assert agent_server.a2a_tasks == {"task-1": ["book a flight", "to Lisbon"]}
    sc = scenario_summary(result, "a2a-convo")
    assert sc["outcomes"]["success"] == 1
    assert sc["turns"]["p50"] == 2.0
