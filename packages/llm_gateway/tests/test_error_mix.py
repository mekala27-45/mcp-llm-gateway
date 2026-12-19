import pytest

from llm_gateway.error_mix import error_mix_report

OUTCOMES = [
    {"status": 200, "caller": "a", "provider": "p1"},
    {"status": 429, "caller": "a", "provider": "p1"},
    {"status": 400, "caller": "b", "provider": "p1"},
    {"status": 503, "caller": "b", "provider": "p2"},
]


def test_mix_counts() -> None:
    report = error_mix_report(OUTCOMES)
    assert report.requests == 4
    assert report.failures == 3
    assert report.by_class == {"2xx": 1, "4xx": 2, "5xx": 1}
    assert report.failure_rate == pytest.approx(0.75)


def test_retryable_share() -> None:
    report = error_mix_report(OUTCOMES)
    assert report.retryable_failures == 2
    assert report.retryable_share == pytest.approx(2 / 3)


def test_ownership_counts() -> None:
    report = error_mix_report(OUTCOMES)
    assert report.failures_by_caller == {"a": 1, "b": 2}
    assert report.failures_by_provider == {"p1": 2, "p2": 1}


def test_no_failures() -> None:
    report = error_mix_report([{"status": 200}])
    assert report.failures == 0
    assert report.retryable_share is None


def test_bad_status_rejected() -> None:
    with pytest.raises(ValueError, match="status"):
        error_mix_report([{"caller": "a"}])


def test_empty_outcomes() -> None:
    report = error_mix_report([])
    assert report.requests == 0
    assert report.failure_rate is None
