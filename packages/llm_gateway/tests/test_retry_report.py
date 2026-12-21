import pytest

from llm_gateway.retry_report import retry_report

ATTEMPTS = [
    {"request_id": "r1", "caller": "a"},
    {"request_id": "r1", "caller": "a"},
    {"request_id": "r1", "caller": "a"},
    {"request_id": "r2", "caller": "a"},
    {"request_id": "r3", "caller": "b"},
]


def test_amplification() -> None:
    report = retry_report(ATTEMPTS)
    assert report.requests == 3
    assert report.attempts == 5
    assert report.amplification == pytest.approx(5 / 3)
    assert report.retry_share == pytest.approx(0.4)


def test_caller_order_worst_first() -> None:
    report = retry_report(ATTEMPTS)
    assert report.callers[0].caller == "a"
    assert report.callers[0].amplification == pytest.approx(2.0)


def test_no_retries() -> None:
    report = retry_report([{"request_id": "x", "caller": "a"}])
    assert report.retry_share == 0.0


def test_missing_request_rejected() -> None:
    with pytest.raises(ValueError, match="request_id"):
        retry_report([{"caller": "a"}])


def test_empty_attempts() -> None:
    report = retry_report([])
    assert report.requests == 0
    assert report.amplification is None
