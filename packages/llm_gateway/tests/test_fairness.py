from decimal import Decimal

import pytest

from llm_gateway.fairness import tenant_fairness_report


def test_equal_spend_gini_zero() -> None:
    report = tenant_fairness_report({"a": "100", "b": "100", "c": "100"})
    assert report.gini == pytest.approx(0.0)
    assert report.above_ceiling == ()


def test_concentrated_spend_flagged() -> None:
    report = tenant_fairness_report({"big": "900", "small": "50", "tiny": "50"})
    assert report.top_tenant is not None
    assert report.top_tenant.tenant == "big"
    assert report.above_ceiling == ("big",)
    assert report.gini is not None
    assert report.gini > 0.5


def test_shares_sum_to_one() -> None:
    report = tenant_fairness_report({"a": "30", "b": "70"})
    assert sum(t.share for t in report.tenants) == pytest.approx(1.0)
    assert report.total == Decimal(100)


def test_floats_refused() -> None:
    with pytest.raises(TypeError, match="float"):
        tenant_fairness_report({"a": 1.5})  # type: ignore[dict-item]


def test_single_tenant_gini_unknown() -> None:
    report = tenant_fairness_report({"only": "10"})
    assert report.gini is None
    assert report.above_ceiling == ("only",)


def test_empty_report() -> None:
    report = tenant_fairness_report({})
    assert report.tenants == ()
    assert report.total == Decimal(0)


def test_bad_ceiling_rejected() -> None:
    with pytest.raises(ValueError, match="ceiling"):
        tenant_fairness_report({"a": "1"}, share_ceiling=0)
