import math

from atg.config.schema import GoodputConfig
from atg.metrics.aggregate import Aggregator, percentile
from atg.metrics.records import DROPPED, SUCCESS, TIMEOUT, TxRecord


def test_percentile():
    values = sorted(float(v) for v in range(1, 101))
    assert percentile(values, 50) == 50.5
    assert percentile(values, 99) == 99.01
    assert math.isnan(percentile([], 50))


def _rec(**kwargs) -> TxRecord:
    defaults = dict(scenario="s", stage=0, outcome=SUCCESS, duration_ms=100.0)
    defaults.update(kwargs)
    return TxRecord(**defaults)


def test_aggregator_basic():
    agg = Aggregator()
    for i in range(10):
        agg.add(_rec(duration_ms=float(i * 10), ts=1000.0 + i))
    agg.add(_rec(outcome=TIMEOUT, ts=1010.0))
    agg.add(_rec(outcome=DROPPED, drop_reason="max_vus"))
    summary = agg.summary()
    sc = summary["scenarios"]["s"]
    assert sc["total"] == 12
    assert sc["outcomes"][SUCCESS] == 10
    assert sc["outcomes"][DROPPED] == 1
    assert sc["arrivals_dropped"] == {"max_vus": 1}
    assert sc["latency_ms"]["count"] == 11  # dropped excluded
    assert sc["achieved_tps"] is not None


def test_aggregator_goodput():
    goodput = GoodputConfig(ttft="1s", tx_latency="1s")
    agg = Aggregator(goodput=goodput)
    agg.add(_rec(duration_ms=500.0, ttft_ms=200.0))    # meets both
    agg.add(_rec(duration_ms=5000.0, ttft_ms=200.0))   # misses latency
    agg.add(_rec(duration_ms=500.0, ttft_ms=2000.0))   # misses ttft
    summary = agg.summary()
    assert summary["scenarios"]["s"]["goodput"] == round(1 / 3, 4)


def test_aggregator_dimensions():
    agg = Aggregator()
    agg.add(_rec(user_pool="a", stage=0))
    agg.add(_rec(user_pool="b", stage=1))
    sc = agg.summary()["scenarios"]["s"]
    assert set(sc["stages"].keys()) == {"0", "1"}
    assert set(sc["user_pools"].keys()) == {"a", "b"}


def test_aggregator_termination_reasons():
    agg = Aggregator()
    agg.add(_rec(turns=3, termination_reason="user_stop"))
    agg.add(_rec(turns=5, termination_reason="max_turns"))
    sc = agg.summary()["scenarios"]["s"]
    assert sc["termination_reasons"] == {"user_stop": 1, "max_turns": 1}
    assert sc["turns"]["count"] == 2
