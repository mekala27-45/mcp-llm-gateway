import pytest

from llm_gateway.cache_report import cache_report

OUTCOMES = [
    {"cache_hit": True, "tokens": 500, "caller": "a", "model": "m1"},
    {"cache_hit": False, "tokens": 500, "caller": "a", "model": "m1"},
    {"cache_hit": True, "tokens": 300, "caller": "b", "model": "m2"},
    {"cache_hit": True, "caller": "b", "model": "m2"},
]


def test_hit_rate_and_saved() -> None:
    report = cache_report(OUTCOMES)
    assert report.requests == 4
    assert report.hits == 3
    assert report.hit_rate == pytest.approx(0.75)
    assert report.tokens_saved == 800


def test_slices_sorted_worst_first() -> None:
    report = cache_report(OUTCOMES)
    assert report.by_caller[0].label == "a"
    assert report.by_caller[0].hit_rate == pytest.approx(0.5)


def test_model_slice() -> None:
    report = cache_report(OUTCOMES)
    rates = {item.label: item.hit_rate for item in report.by_model}
    assert rates["m2"] == pytest.approx(1.0)


def test_bad_hit_rejected() -> None:
    with pytest.raises(ValueError, match="cache_hit"):
        cache_report([{"tokens": 10}])


def test_empty_outcomes() -> None:
    report = cache_report([])
    assert report.requests == 0
    assert report.hit_rate is None
