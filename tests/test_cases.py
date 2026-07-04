import json

import pytest

from atg.cases.sources import CaseExhausted, CaseFeed
from atg.config.schema import CasesConfig


def _feed(cfg: dict, tmp_path, **kwargs) -> CaseFeed:
    return CaseFeed(CasesConfig.model_validate(cfg), tmp_path, seed=42, **kwargs)


def test_inline_cases(tmp_path):
    feed = _feed({"sources": [{"inline": [{"input": "a"}, {"input": "b"}]}]}, tmp_path)
    got = [feed.next().input for _ in range(4)]
    assert got == ["a", "b", "a", "b"]  # sequential with replacement cycles


def test_jsonl_dataset_with_mapping(tmp_path):
    path = tmp_path / "cases.jsonl"
    rows = [{"situation": f"scenario {i}", "meta": {"persona": f"p{i}"}} for i in range(3)]
    path.write_text("\n".join(json.dumps(r) for r in rows))
    feed = _feed(
        {"sources": [{"dataset": {"path": "cases.jsonl"},
                      "map": {"scenario": "$.situation", "vars.persona": "$.meta.persona"}}]},
        tmp_path,
    )
    case = feed.next()
    assert case.scenario == "scenario 0"
    assert case.vars["persona"] == "p0"


def test_csv_dataset(tmp_path):
    path = tmp_path / "cases.csv"
    path.write_text("input,label\nhello,greeting\nbye,farewell\n")
    feed = _feed({"sources": [{"dataset": {"path": "cases.csv"}}]}, tmp_path)
    case = feed.next()
    assert case.input == "hello"
    assert case.vars["label"] == "greeting"


def test_no_replacement_exhausts(tmp_path):
    feed = _feed(
        {"sources": [{"inline": [{"input": 1}, {"input": 2}]}],
         "sampling": {"replacement": False}},
        tmp_path,
    )
    assert feed.next().input == 1
    assert feed.next().input == 2
    with pytest.raises(CaseExhausted):
        feed.next()


def test_trials_expand_cases(tmp_path):
    feed = _feed(
        {"sources": [{"inline": [{"id": "c1", "input": "x"}]}],
         "sampling": {"replacement": False}, "trials": 3},
        tmp_path,
    )
    ids = [feed.next().id for _ in range(3)]
    assert ids == ["c1#t0", "c1#t1", "c1#t2"]
    with pytest.raises(CaseExhausted):
        feed.next()


def test_shuffle_is_deterministic(tmp_path):
    cfg = {"sources": [{"inline": [{"input": i} for i in range(20)]}],
           "sampling": {"order": "shuffle", "replacement": False}}
    first = [_feed(cfg, tmp_path).next().input for _ in range(1)]
    second = [_feed(cfg, tmp_path).next().input for _ in range(1)]
    assert first == second  # same seed -> same order


def test_weighted_sources(tmp_path):
    feed = _feed(
        {"sources": [
            {"name": "heavy", "weight": 9, "inline": [{"input": "h"}]},
            {"name": "light", "weight": 1, "inline": [{"input": "l"}]},
        ]},
        tmp_path,
    )
    picks = [feed.next().source for _ in range(200)]
    heavy = picks.count("heavy")
    assert heavy > 140, heavy  # ~180 expected


def test_worker_partition_no_replacement(tmp_path):
    cfg = {"sources": [{"inline": [{"input": i} for i in range(6)]}],
           "sampling": {"replacement": False}}
    seen: list[int] = []
    for worker in range(2):
        feed = _feed(cfg, tmp_path, worker_index=worker, worker_count=2)
        try:
            while True:
                seen.append(feed.next().input)
        except CaseExhausted:
            pass
    assert sorted(seen) == list(range(6))
