import pytest

from atg.config.parsing import compile_stages, parse_duration, parse_rate


def test_parse_rate():
    assert parse_rate(5) == 5.0
    assert parse_rate("5/s") == 5.0
    assert parse_rate("300/m") == 5.0
    assert parse_rate("7200/h") == 2.0
    assert parse_rate("0.5/s") == 0.5
    assert parse_rate("3") == 3.0
    with pytest.raises(ValueError):
        parse_rate("fast")


def test_parse_duration():
    assert parse_duration(90) == 90.0
    assert parse_duration("90s") == 90.0
    assert parse_duration("10m") == 600.0
    assert parse_duration("1h") == 3600.0
    assert parse_duration("1500ms") == 1.5
    with pytest.raises(ValueError):
        parse_duration("later")


def test_compile_constant_stages():
    stages = compile_stages(
        [{"rate": "5/s", "duration": "10m"}, {"rate": "10/s", "duration": "5m"}], "open"
    )
    assert [s.duration for s in stages] == [600.0, 300.0]
    assert stages[0].rate_at(0) == 5.0
    assert stages[0].rate_at(599) == 5.0
    assert stages[1].end_rate == 10.0


def test_compile_ramp_uses_previous_rate():
    stages = compile_stages(
        [{"rate": "5/s", "duration": "1m"}, {"rate": "15/s", "ramp": "1m"}], "open"
    )
    ramp = stages[1]
    assert ramp.start_rate == 5.0
    assert ramp.end_rate == 15.0
    assert ramp.rate_at(30.0) == pytest.approx(10.0)


def test_compile_staircase_sugar():
    stages = compile_stages(
        [{"staircase": {"start": "5/s", "step": "5/s", "levels": 3,
                        "level_duration": "10s", "ramp": "2s"}}],
        "open",
    )
    # 3 levels + 2 connecting ramps
    assert len(stages) == 5
    assert stages[0].end_rate == 5.0
    assert stages[-1].end_rate == 15.0
    ramp = stages[1]
    assert (ramp.start_rate, ramp.end_rate, ramp.duration) == (5.0, 10.0, 2.0)


def test_compile_closed_stages():
    stages = compile_stages([{"concurrency": 8, "duration": "30s"}], "closed")
    assert stages[0].concurrency == 8
    with pytest.raises(ValueError):
        compile_stages([{"rate": "5/s", "duration": "30s"}], "closed")


def test_zero_rate_stage_allowed():
    stages = compile_stages([{"rate": "0/s", "duration": "10s"}], "open")
    assert stages[0].rate_at(5) == 0.0
