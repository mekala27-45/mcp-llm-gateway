"""Tests for the per caller cost budget guardrail."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from llm_gateway.budget import (
    BudgetExceeded,
    BudgetPolicy,
    CostBudgetGuardrail,
)

START = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


def make_guardrail(clock: FakeClock, **policy_kwargs: object) -> CostBudgetGuardrail:
    policy = BudgetPolicy(**policy_kwargs)  # type: ignore[arg-type]
    return CostBudgetGuardrail(clock=clock, default_policy=policy)


def test_reserve_and_settle_counts_actual_usage() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=1000, daily_cost_budget="5.00")
    reservation = guardrail.reserve("tenant-a", 400, "1.20")
    summary = guardrail.summary("tenant-a")
    assert summary.reserved_tokens == 400
    assert summary.reserved_cost == Decimal("1.20")
    assert summary.open_reservations == 1

    guardrail.settle(reservation.reservation_id, 350, "1.05")
    summary = guardrail.summary("tenant-a")
    assert summary.settled_tokens == 350
    assert summary.reserved_tokens == 0
    assert summary.total_cost == Decimal("1.05")
    assert summary.remaining_tokens == 650
    assert summary.remaining_cost == Decimal("3.95")
    assert summary.settled_requests == 1


def test_open_reservations_count_against_daily_budget() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=1000)
    guardrail.reserve("tenant-a", 700)
    with pytest.raises(BudgetExceeded):
        guardrail.reserve("tenant-a", 400)
    guardrail.reserve("tenant-a", 300)


def test_exact_daily_budget_is_allowed_but_one_more_is_not() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_cost_budget="2.00")
    guardrail.reserve("tenant-a", 10, "2.00")
    with pytest.raises(BudgetExceeded) as caught:
        guardrail.reserve("tenant-a", 1, "0.01")
    assert "daily cost budget exceeded" in caught.value.decision.reasons


def test_warn_threshold_warns_without_refusing() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(
        clock, daily_token_budget=1000, warn_threshold=0.8, hard_stop_threshold=1.0
    )
    quiet = guardrail.reserve("tenant-a", 500)
    assert quiet.warnings == ()
    warned = guardrail.reserve("tenant-a", 300)
    assert warned.warnings == ("daily token usage at or past warn threshold",)


def test_hard_stop_threshold_below_full_budget_refuses_early() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(
        clock, daily_token_budget=1000, warn_threshold=0.5, hard_stop_threshold=0.9
    )
    guardrail.reserve("tenant-a", 900)
    with pytest.raises(BudgetExceeded):
        guardrail.reserve("tenant-a", 1)


def test_warn_only_policy_never_refuses_on_daily_totals() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(
        clock, daily_token_budget=100, warn_threshold=0.8, hard_stop_threshold=None
    )
    reservation = guardrail.reserve("tenant-a", 500)
    assert reservation.warnings
    assert guardrail.summary("tenant-a").token_fraction == 5.0


def test_per_request_budgets_refuse_even_with_daily_room() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(
        clock,
        daily_token_budget=100_000,
        daily_cost_budget="100",
        per_request_token_budget=1000,
        per_request_cost_budget="0.50",
    )
    with pytest.raises(BudgetExceeded):
        guardrail.reserve("tenant-a", 1001, "0.10")
    with pytest.raises(BudgetExceeded):
        guardrail.reserve("tenant-a", 10, "0.51")
    guardrail.reserve("tenant-a", 1000, "0.50")


def test_callers_are_isolated_and_can_have_own_policies() -> None:
    clock = FakeClock()
    guardrail = CostBudgetGuardrail(
        clock=clock,
        default_policy=BudgetPolicy(daily_token_budget=100),
        policies={"tenant-big": BudgetPolicy(daily_token_budget=10_000)},
    )
    guardrail.reserve("tenant-a", 100)
    with pytest.raises(BudgetExceeded):
        guardrail.reserve("tenant-a", 1)
    guardrail.reserve("tenant-b", 100)
    guardrail.reserve("tenant-big", 5000)
    assert guardrail.summary("tenant-big").remaining_tokens == 5000


def test_day_rollover_resets_daily_usage() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=100)
    first = guardrail.reserve("tenant-a", 100)
    guardrail.settle(first.reservation_id, 100)
    with pytest.raises(BudgetExceeded):
        guardrail.reserve("tenant-a", 1)
    clock.advance(days=1)
    guardrail.reserve("tenant-a", 100)
    assert guardrail.summary("tenant-a").day.isoformat() == "2026-12-19"
    assert guardrail.summary("tenant-a", day=START.date()).settled_tokens == 100


def test_settle_after_midnight_charges_reservation_day() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=1000)
    reservation = guardrail.reserve("tenant-a", 400)
    clock.advance(days=1)
    guardrail.settle(reservation.reservation_id, 380)
    assert guardrail.summary("tenant-a", day=START.date()).settled_tokens == 380
    assert guardrail.summary("tenant-a").total_tokens == 0


def test_release_frees_the_reservation() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=100)
    reservation = guardrail.reserve("tenant-a", 100)
    guardrail.release(reservation.reservation_id)
    guardrail.reserve("tenant-a", 100)
    summary = guardrail.summary("tenant-a")
    assert summary.released_requests == 1
    assert summary.open_reservations == 1


def test_settled_usage_above_reservation_is_recorded_as_is() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=100)
    reservation = guardrail.reserve("tenant-a", 60)
    guardrail.settle(reservation.reservation_id, 130)
    summary = guardrail.summary("tenant-a")
    assert summary.total_tokens == 130
    assert summary.remaining_tokens == -30


def test_double_settle_release_and_unknown_reservation_raise() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=100)
    reservation = guardrail.reserve("tenant-a", 10)
    guardrail.settle(reservation.reservation_id, 10)
    with pytest.raises(ValueError, match="already settled"):
        guardrail.settle(reservation.reservation_id, 10)
    with pytest.raises(ValueError, match="already settled"):
        guardrail.release(reservation.reservation_id)
    with pytest.raises(LookupError):
        guardrail.release("res-999")


def test_check_is_a_dry_run() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=100)
    decision = guardrail.check("tenant-a", 150)
    assert not decision.allowed
    assert decision.projected_tokens == 150
    assert guardrail.summary("tenant-a").total_tokens == 0
    assert guardrail.check("tenant-a", 100).allowed


def test_invalid_inputs_and_policies_raise() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=100)
    with pytest.raises(ValueError, match="must not be negative"):
        guardrail.reserve("tenant-a", -1)
    with pytest.raises(TypeError):
        guardrail.reserve("tenant-a", 1, 0.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must be positive"):
        BudgetPolicy(daily_token_budget=0)
    with pytest.raises(ValueError, match="must not pass"):
        BudgetPolicy(warn_threshold=0.9, hard_stop_threshold=0.8)
    with pytest.raises(LookupError):
        CostBudgetGuardrail(clock=clock).summary("tenant-a")


def test_naive_clock_is_refused() -> None:
    guardrail = CostBudgetGuardrail(
        clock=lambda: datetime(2026, 12, 18, 9, 0),
        default_policy=BudgetPolicy(daily_token_budget=100),
    )
    with pytest.raises(ValueError, match="timezone aware"):
        guardrail.reserve("tenant-a", 1)


def test_summary_to_dict_uses_strings_for_money() -> None:
    clock = FakeClock()
    guardrail = make_guardrail(clock, daily_token_budget=1000, daily_cost_budget="5")
    reservation = guardrail.reserve("tenant-a", 250, "1.25")
    guardrail.settle(reservation.reservation_id, 250, "1.25")
    payload = guardrail.summary("tenant-a").to_dict()
    assert payload["day"] == "2026-12-18"
    assert payload["total_cost"] == "1.25"
    assert payload["remaining_cost"] == "3.75"
    assert payload["token_fraction"] == 0.25
    assert payload["cost_fraction"] == 0.25
