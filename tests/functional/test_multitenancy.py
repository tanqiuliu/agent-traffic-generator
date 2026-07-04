"""F5/F6: tenant credentials on the wire, and per-tenant traffic patterns."""

import pytest

from tests.functional.conftest import run_config, scenario_summary

pytestmark = pytest.mark.functional


def test_tenant_credentials_reach_the_wire(agent_server, tmp_path):
    """Two pools with different API keys: every request must carry its own tenant's
    key, users within a pool must rotate round-robin, and per-pool metrics must
    match what the server saw."""
    result, records = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "user_pools": {
            "tenant_a": {"users": [
                {"id": "alice", "credentials": {"api_key": "key-A"}},
                {"id": "bob", "credentials": {"api_key": "key-A"}},
            ]},
            "tenant_b": {"users": [
                {"id": "carol", "credentials": {"api_key": "key-B"}},
            ]},
        },
        "scenarios": [
            {"name": "a", "target": "api", "user_pool": "tenant_a", "transaction": "invoke",
             "cases": {"sources": [{"inline": [{"input": "from-a"}]}]},
             "load": {"mode": "open", "stages": [{"rate": "8/s", "duration": "1.5s"}]}},
            {"name": "b", "target": "api", "user_pool": "tenant_b", "transaction": "invoke",
             "cases": {"sources": [{"inline": [{"input": "from-b"}]}]},
             "load": {"mode": "open", "stages": [{"rate": "8/s", "duration": "1.5s"}]}},
        ],
    })
    seen = agent_server.observed("/api/answer")
    a_reqs = [r for r in seen if r["body"] == "from-a"]
    b_reqs = [r for r in seen if r["body"] == "from-b"]
    assert a_reqs and b_reqs
    assert {r["auth"] for r in a_reqs} == {"Bearer key-A"}
    assert {r["auth"] for r in b_reqs} == {"Bearer key-B"}
    # Per-pool metrics agree with what the server observed.
    a_pool = scenario_summary(result, "a")["user_pools"]["tenant_a"]
    assert a_pool["total"] == len(a_reqs)
    # Both tenant_a users participated (round-robin lease).
    a_users = {r["user_id"] for r in records if r["scenario"] == "a"}
    assert a_users == {"alice", "bob"}


def test_round_robin_user_share(agent_server, tmp_path):
    """Users in a pool alternate; verified via per-user x-user headers server-side."""
    _, records = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "user_pools": {
            "pool": {"users": [
                {"id": "u1", "credentials": {"headers": {"x-user": "u1"}}},
                {"id": "u2", "credentials": {"headers": {"x-user": "u2"}}},
            ]},
        },
        "scenarios": [{
            "name": "rr", "target": "api", "user_pool": "pool", "transaction": "invoke",
            "load": {"mode": "open", "stages": [{"rate": "10/s", "duration": "1.5s"}]},
        }],
    })
    seen = [r["x_user"] for r in agent_server.observed("/api/answer")]
    assert len(seen) >= 10
    counts = {u: seen.count(u) for u in ("u1", "u2")}
    assert counts["u1"] >= 4 and counts["u2"] >= 4, counts
    assert abs(counts["u1"] - counts["u2"]) <= 2, counts  # strict alternation ±edge


def test_noisy_neighbor_burst_window(agent_server, tmp_path):
    """The aggressor's burst must land inside its scheduled middle stage while the
    victim's traffic spans the whole run — per-tenant load shapes are independent."""
    result, _ = run_config(tmp_path, {
        "targets": {"api": {"type": "http", "url": f"{agent_server.url}/api/answer"}},
        "scenarios": [
            {"name": "victim", "target": "api", "transaction": "invoke",
             "cases": {"sources": [{"inline": [{"input": "victim"}]}]},
             "load": {"mode": "open", "stages": [{"rate": "4/s", "duration": "3s"}]}},
            {"name": "aggressor", "target": "api", "transaction": "invoke",
             "cases": {"sources": [{"inline": [{"input": "agg"}]}]},
             "load": {"mode": "open", "stages": [
                 {"rate": "0/s", "duration": "1s"},
                 {"rate": "15/s", "duration": "1s"},
                 {"rate": "0/s", "duration": "1s"},
             ]}},
        ],
    })
    seen = agent_server.observed("/api/answer")
    victim_ts = sorted(r["t"] for r in seen if r["body"] == "victim")
    agg_ts = sorted(r["t"] for r in seen if r["body"] == "agg")
    assert len(victim_ts) >= 8
    assert 10 <= len(agg_ts) <= 20, len(agg_ts)
    t0 = victim_ts[0]
    # Victim covers (almost) the full 3s window.
    assert victim_ts[-1] - t0 >= 2.2
    # Every aggressor arrival falls inside its middle stage (±0.5s tolerance).
    assert all(t0 + 0.5 <= t <= t0 + 2.5 for t in agg_ts), (min(agg_ts) - t0,
                                                            max(agg_ts) - t0)
    assert scenario_summary(result, "aggressor")["stages"]["1"]["outcomes"]["success"] \
        == len(agg_ts)
