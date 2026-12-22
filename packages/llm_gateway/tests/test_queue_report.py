from typing import Any

import pytest

from llm_gateway.queue_report import queue_report

RECORDS: list[dict[str, Any]] = [
    {"caller": "a", "queue_ms": 100, "service_ms": 900},
    {"caller": "a", "queue_ms": 2000, "service_ms": 1000},
    {"caller": "b", "queue_ms": 300, "service_ms": 700},
    {"caller": "b"},
]


def test_wait_shape() -> None:
    report = queue_report(RECORDS)
    assert report.requests == 4
    assert report.unsplit == 1
    assert report.wait_dominant == 1
    assert report.median_wait_ms == pytest.approx(300.0)


def test_wait_share() -> None:
    report = queue_report(RECORDS)
    assert report.wait_share == pytest.approx(2400 / 5000)


def test_wait_by_caller() -> None:
    report = queue_report(RECORDS)
    assert report.wait_by_caller["a"] == pytest.approx(2100.0)


def test_no_split_records() -> None:
    report = queue_report([{"caller": "a"}])
    assert report.wait_share is None
    assert report.wait_dominant_share is None


def test_empty_records() -> None:
    report = queue_report([])
    assert report.requests == 0
