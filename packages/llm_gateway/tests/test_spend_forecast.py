from decimal import Decimal

import pytest

from llm_gateway.spend_forecast import forecast_spend


def test_projection_at_recent_burn() -> None:
    result = forecast_spend(["10"] * 7, days_remaining=23, budget="300")
    assert result.spent == Decimal(70)
    assert result.daily_burn == Decimal(10)
    assert result.projected_total == Decimal(300)
    assert result.within_budget is True
    assert result.days_until_budget == 23


def test_overage_and_early_budget_day() -> None:
    result = forecast_spend(["20"] * 7, days_remaining=23, budget="300")
    assert result.projected_total == Decimal(600)
    assert result.projected_overage == Decimal(300)
    assert result.within_budget is False
    assert result.days_until_budget == 8


def test_recent_window_beats_old_series() -> None:
    result = forecast_spend(["100"] * 7 + ["10"] * 7, days_remaining=10, window=7)
    assert result.daily_burn == Decimal(10)


def test_anomaly_day_named() -> None:
    result = forecast_spend(["10", "11", "9", "10", "200", "10"], days_remaining=5)
    assert result.anomaly_days == (4,)


def test_floats_refused() -> None:
    with pytest.raises(TypeError, match="float"):
        forecast_spend([1.5], days_remaining=1)  # type: ignore[list-item]


def test_negative_and_bad_window_rejected() -> None:
    with pytest.raises(ValueError, match="negative"):
        forecast_spend(["-1"], days_remaining=1)
    with pytest.raises(ValueError, match="window"):
        forecast_spend(["1"], days_remaining=1, window=0)


def test_empty_series_projects_zero() -> None:
    result = forecast_spend([], days_remaining=10, budget="100")
    assert result.projected_total == Decimal(0)
    assert result.days_until_budget is None


def test_budget_already_reached_is_zero_days() -> None:
    result = forecast_spend(["150"], days_remaining=10, budget="100")
    assert result.days_until_budget == 0


def test_dict_form_uses_strings_for_money() -> None:
    payload = forecast_spend(["10"], days_remaining=1, budget="100").to_dict()
    assert payload["spent"] == "10"
    assert payload["within_budget"] is True


def test_repeating_burn_reaches_budget_on_exact_window_boundary() -> None:
    result = forecast_spend(["1", "0", "0", "4"], window=3, days_remaining=3, budget="9")
    assert result.days_until_budget == 3
    assert result.projected_total == Decimal("9")
    assert result.projected_overage == 0
    assert result.within_budget is True


def test_repeating_burn_rounds_partial_budget_day_up() -> None:
    result = forecast_spend(["0", "0", "4"], days_remaining=3, budget="8.01")
    assert result.days_until_budget == 4
    assert result.projected_overage == Decimal("-0.01")
