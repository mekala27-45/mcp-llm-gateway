import pytest

from llm_gateway.headroom import headroom_report


def test_peak_and_headroom() -> None:
    report = headroom_report({"a": [100, 900, 400], "b": [100, 200]}, limit=1000)
    top = report.callers[0]
    assert top.caller == "a"
    assert top.peak == 900
    assert top.headroom == 100
    assert report.near_ceiling == ("a",)


def test_at_ceiling_named() -> None:
    report = headroom_report({"a": [1000], "b": [10]}, limit=1000)
    assert report.at_ceiling == ("a",)
    assert report.near_ceiling == ()


def test_windows_above_warning_counted() -> None:
    report = headroom_report({"a": [850, 900, 100]}, limit=1000)
    assert report.callers[0].windows_above_warning == 2


def test_per_caller_limit_override() -> None:
    report = headroom_report({"a": [450]}, limit=1000, limits_by_caller={"a": 500})
    assert report.callers[0].peak_utilization == pytest.approx(0.9)


def test_bad_inputs_rejected() -> None:
    with pytest.raises(ValueError, match="limit"):
        headroom_report({"a": [1]}, limit=0)
    with pytest.raises(ValueError, match="samples"):
        headroom_report({"a": [-1]}, limit=10)


def test_empty_usage() -> None:
    report = headroom_report({"a": []}, limit=100)
    assert report.callers[0].peak == 0
    assert report.at_ceiling == ()
