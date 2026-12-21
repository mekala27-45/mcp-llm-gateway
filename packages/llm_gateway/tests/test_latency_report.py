import json

import pytest

from llm_gateway.latency_report import latency_report

RECORDS: list[dict[str, object]] = (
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
    assert fast.p90_ms == pytest.approx(100.0)
    assert fast.p99_ms == pytest.approx(9000.0)
    assert fast.past_budget == 1


def test_slowest_tail_model() -> None:
    assert latency_report(RECORDS).slowest_tail_model == "slow"


def test_p90_ties_are_ordered_by_model() -> None:
    rows = [{"model": "z", "duration_ms": 100}, {"model": "a", "duration_ms": 100}]
    report = latency_report(rows)
    assert [m.model for m in report.models] == ["a", "z"]
    assert latency_report(reversed(rows)) == report


def test_missing_duration_not_instant() -> None:
    report = latency_report([{"model": "x"}])
    assert report.undated == 1
    assert report.slowest_tail_model is None
    model = report.models[0]
    assert model.timed_requests == 0
    assert model.attempted_requests == 1
    assert model.median_ms is model.p90_ms is model.p99_ms is None


def test_model_coverage_and_json_export() -> None:
    rows: list[dict[str, object]] = [*RECORDS, {"model": "missing", "duration_ms": None}]
    report = latency_report(rows)
    data = json.loads(json.dumps(report.to_dict(), allow_nan=False))
    assert data["percentile_method"] == "nearest_rank"
    assert data["ranked_by"] == "p90_ms"
    models = {m["model"]: m for m in data["models"]}
    assert models["slow"]["requests"] == 5
    assert models["slow"]["timed_requests"] == 5
    assert models["slow"]["attempted_requests"] == 6
    assert models["missing"]["p90_ms"] is None
    assert models["missing"]["attempted_requests"] == 1
    assert models["missing"]["timed_requests"] == 0
    assert sum(m["attempted_requests"] for m in models.values()) == report.requests
    assert sum(m["missing_requests"] for m in models.values()) == report.undated
    assert "| missing | 0/1 | n/a | n/a | 0 |" in report.to_markdown()


@pytest.mark.parametrize("budget_ms", [0.0, -1.0, float("nan"), float("inf"), -float("inf")])
def test_bad_budget_rejected(budget_ms: float) -> None:
    with pytest.raises(ValueError, match="budget"):
        latency_report([], budget_ms=budget_ms)


def test_empty_records() -> None:
    report = latency_report([])
    assert report.requests == 0
    assert report.slowest_tail_model is None


def test_budget_boundary_and_latency_alias() -> None:
    rows = [{"model": "x", "latency_ms": 0}, {"model": "x", "duration_ms": 5000}]
    model = latency_report(rows).models[0]
    assert model.p90_ms == 5000
    assert model.p99_ms == 5000
    assert model.past_budget == 0
    assert model.attempted_requests == model.timed_requests == 2


@pytest.mark.parametrize("duration", [None, True, -1, float("inf"), float("nan"), "100"])
def test_invalid_duration_stays_out_of_percentiles(duration: object) -> None:
    report = latency_report([{"model": "x", "duration_ms": duration}])
    model = report.models[0]
    assert model.timed_requests == 0
    assert model.missing_requests == 1
    assert model.p90_ms is None
    assert report.undated == 1
