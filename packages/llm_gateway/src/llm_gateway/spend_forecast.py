"""Spend forecast from a daily cost series.

Budgets refuse requests after the money is committed. A forecast
warns before that: given daily spend so far, project the rest of the
period at the recent burn rate, name the day the budget runs out at
that rate, and flag single days that look nothing like the rest.
Cost inputs and outputs use Decimal and floats are refused, the same rule
the budget guardrail follows, so a forecast can be compared against a
budget without rounding surprises.

The projection uses the mean of the most recent window rather than
the whole series, because last week predicts next week better than
last month does. Anomaly days are named with their spend so a person
can tell a launch spike from a runaway caller.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import ceil
from statistics import median

CostInput = Decimal | str | int


def _to_decimal(value: CostInput, name: str) -> Decimal:
    if isinstance(value, bool | float):
        raise TypeError(f"{name} must be a Decimal, string, or int, not float")
    try:
        result = value if isinstance(value, Decimal) else Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} is not a valid cost: {value!r}") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    if result < 0:
        raise ValueError(f"{name} must not be negative")
    return result


@dataclass(frozen=True)
class SpendForecast:
    """Projected period spend at the recent burn rate."""

    days_observed: int
    days_remaining: int
    spent: Decimal
    daily_burn: Decimal
    projected_total: Decimal
    budget: Decimal | None
    projected_overage: Decimal | None
    days_until_budget: int | None
    anomaly_days: tuple[int, ...]

    @property
    def within_budget(self) -> bool | None:
        if self.budget is None:
            return None
        return self.projected_total <= self.budget

    def to_dict(self) -> dict[str, object]:
        return {
            "days_observed": self.days_observed,
            "days_remaining": self.days_remaining,
            "spent": str(self.spent),
            "daily_burn": str(self.daily_burn),
            "projected_total": str(self.projected_total),
            "budget": str(self.budget) if self.budget is not None else None,
            "projected_overage": (
                str(self.projected_overage) if self.projected_overage is not None else None
            ),
            "days_until_budget": self.days_until_budget,
            "anomaly_days": list(self.anomaly_days),
            "within_budget": self.within_budget,
        }


def forecast_spend(
    daily_spend: Sequence[CostInput] | Iterable[CostInput],
    *,
    days_remaining: int,
    budget: CostInput | None = None,
    window: int = 7,
    anomaly_multiple: float = 3.0,
) -> SpendForecast:
    """Project period spend from recent daily burn.

    ``days_until_budget`` counts whole days from now until cumulative
    spend reaches the budget at the current burn rate. It is 0 when
    the budget is already reached and ``None`` when no budget is set
    or the burn rate is zero.
    """
    series = [_to_decimal(value, "daily_spend") for value in daily_spend]
    if days_remaining < 0:
        raise ValueError("days_remaining must not be negative")
    if window <= 0:
        raise ValueError("window must be positive")
    if anomaly_multiple <= 1:
        raise ValueError("anomaly_multiple must be above 1")
    budget_value = _to_decimal(budget, "budget") if budget is not None else None

    spent = sum(series, Decimal(0))
    recent = series[-window:] if series else []
    recent_total = sum(recent, Decimal(0))
    days = len(recent) or 1
    daily_burn = recent_total / days
    # Scale before dividing so a repeating daily mean cannot shift the budget boundary.
    projected_total = spent + recent_total * days_remaining / days

    days_until_budget: int | None = None
    if budget_value is not None:
        if spent >= budget_value:
            days_until_budget = 0
        elif recent_total > 0:
            remaining = Fraction(budget_value) - Fraction(spent)
            days_until_budget = ceil(remaining * days / Fraction(recent_total))

    anomaly_days: tuple[int, ...] = ()
    if len(series) >= 3:
        center = median(series)
        if center > 0:
            threshold = center * Decimal(str(anomaly_multiple))
            anomaly_days = tuple(index for index, value in enumerate(series) if value > threshold)

    return SpendForecast(
        days_observed=len(series),
        days_remaining=days_remaining,
        spent=spent,
        daily_burn=daily_burn,
        projected_total=projected_total,
        budget=budget_value,
        projected_overage=(projected_total - budget_value if budget_value is not None else None),
        days_until_budget=days_until_budget,
        anomaly_days=anomaly_days,
    )
