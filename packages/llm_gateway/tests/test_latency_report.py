import pytest

from llm_gateway.latency_report import latency_report

RECORDS = (
    [{"model": "fast", "duration_ms": 100}] * 9
    + [{"model": "fast", "duration_ms": 9000}]
    + [{"model": "slow", "duration_ms": 3000}] * 5
    + [{"model": "slow"}]
)


def test_percentiles_and_budget() -> None:
    report = latency_report(RECORDS, budget_ms=5000)
    assert report.requests == 16
    assert report.undated == 1
    fast = next(m for m in report.models if m.model == "fast")
    assert fast.median_ms == pytest.approx(100.0)
    assert fast.past_budget == 1


def test_slowest_tail_model() -> None:
    assert latency_report(RECORDS).slowest_tail_model == "fast"


def test_missing_duration_not_instant() -> None:
    report = latency_report([{"model": "x"}])
    assert report.models == ()
    assert report.undated == 1


def test_bad_budget_rejected() -> None:
    with pytest.raises(ValueError, match="budget"):
        latency_report([], budget_ms=0)


def test_empty_records() -> None:
    report = latency_report([])
    assert report.requests == 0
    assert report.slowest_tail_model is None
