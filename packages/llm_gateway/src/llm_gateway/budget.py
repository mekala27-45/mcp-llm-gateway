"""Per caller cost budgets with reserve then settle accounting.

The sliding window limiter bounds tokens per minute. This guardrail bounds
spend per caller per day, in tokens and in money, which is the limit a
tenant actually gets billed against. A request first reserves its estimated
tokens and cost, then settles with the usage the provider reported, or
releases the reservation when the call used nothing. Reservations count
against the daily budget while they are open, so parallel requests from
one caller cannot each pass against the same remaining budget.

Thresholds are fractions of the daily budgets. Crossing the warn
threshold lets the request through with a warning on the reservation.
Crossing the hard stop threshold refuses it. Setting the hard stop
threshold to ``None`` gives a warn only budget that tracks and warns but
never refuses on daily totals. Per request budgets always refuse, since a
single request above its own ceiling has no smaller form to fall back to.

The clock is supplied by the caller and must return a timezone aware
datetime. The budget day is the calendar date in that clock timezone, so
pass a clock in the billing timezone. A reservation settled after
midnight still counts against the day it was reserved on.

Costs are ``Decimal`` so money math stays exact. Floats are refused for
cost inputs; pass a string, int, or Decimal. State is in memory per
process, like the circuit breaker, and guarded by a lock so concurrent
requests in one process reserve atomically.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

__all__ = [
    "BudgetDecision",
    "BudgetExceeded",
    "BudgetPolicy",
    "CostBudgetGuardrail",
    "Reservation",
    "UsageSummary",
]

CostInput = Decimal | str | int


def _to_decimal(value: CostInput, name: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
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


def _check_tokens(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < 0:
        raise ValueError(f"{name} must not be negative")
    return value


@dataclass(frozen=True)
class BudgetPolicy:
    """Budgets and thresholds for one caller. ``None`` means no limit."""

    daily_token_budget: int | None = None
    daily_cost_budget: Decimal | None = None
    per_request_token_budget: int | None = None
    per_request_cost_budget: Decimal | None = None
    warn_threshold: float = 0.8
    hard_stop_threshold: float | None = 1.0

    def __post_init__(self) -> None:
        for name in ("daily_token_budget", "per_request_token_budget"):
            value = getattr(self, name)
            if value is not None and _check_tokens(value, name) == 0:
                raise ValueError(f"{name} must be positive when set")
        for name in ("daily_cost_budget", "per_request_cost_budget"):
            value = getattr(self, name)
            if value is not None:
                converted = _to_decimal(value, name)
                if converted == 0:
                    raise ValueError(f"{name} must be positive when set")
                object.__setattr__(self, name, converted)
        if not 0.0 < self.warn_threshold:
            raise ValueError("warn_threshold must be positive")
        if self.hard_stop_threshold is not None:
            if self.hard_stop_threshold <= 0:
                raise ValueError("hard_stop_threshold must be positive or None")
            if self.warn_threshold > self.hard_stop_threshold:
                raise ValueError("warn_threshold must not pass hard_stop_threshold")


@dataclass(frozen=True)
class BudgetDecision:
    """Outcome of a dry run check, before anything is reserved."""

    caller: str
    day: date
    allowed: bool
    warnings: tuple[str, ...]
    reasons: tuple[str, ...]
    projected_tokens: int
    projected_cost: Decimal


@dataclass
class Reservation:
    """One open or closed budget reservation."""

    reservation_id: str
    caller: str
    day: date
    reserved_tokens: int
    reserved_cost: Decimal
    warnings: tuple[str, ...]
    created_at: datetime
    status: str = "reserved"
    settled_tokens: int | None = None
    settled_cost: Decimal | None = None


class BudgetExceeded(Exception):
    """A reservation was refused. Carries the decision that refused it."""

    def __init__(self, decision: BudgetDecision) -> None:
        super().__init__("; ".join(decision.reasons) or "budget exceeded")
        self.decision = decision


@dataclass(frozen=True)
class UsageSummary:
    """Daily usage for one caller, settled and reserved split out."""

    caller: str
    day: date
    settled_tokens: int
    reserved_tokens: int
    settled_cost: Decimal
    reserved_cost: Decimal
    settled_requests: int
    open_reservations: int
    released_requests: int
    daily_token_budget: int | None
    daily_cost_budget: Decimal | None

    @property
    def total_tokens(self) -> int:
        return self.settled_tokens + self.reserved_tokens

    @property
    def total_cost(self) -> Decimal:
        return self.settled_cost + self.reserved_cost

    @property
    def remaining_tokens(self) -> int | None:
        if self.daily_token_budget is None:
            return None
        return self.daily_token_budget - self.total_tokens

    @property
    def remaining_cost(self) -> Decimal | None:
        if self.daily_cost_budget is None:
            return None
        return self.daily_cost_budget - self.total_cost

    @property
    def token_fraction(self) -> float | None:
        if not self.daily_token_budget:
            return None
        return self.total_tokens / self.daily_token_budget

    @property
    def cost_fraction(self) -> float | None:
        if not self.daily_cost_budget:
            return None
        return float(self.total_cost / self.daily_cost_budget)

    def to_dict(self) -> dict[str, Any]:
        return {
            "caller": self.caller,
            "day": self.day.isoformat(),
            "settled_tokens": self.settled_tokens,
            "reserved_tokens": self.reserved_tokens,
            "total_tokens": self.total_tokens,
            "settled_cost": str(self.settled_cost),
            "reserved_cost": str(self.reserved_cost),
            "total_cost": str(self.total_cost),
            "settled_requests": self.settled_requests,
            "open_reservations": self.open_reservations,
            "released_requests": self.released_requests,
            "daily_token_budget": self.daily_token_budget,
            "daily_cost_budget": (
                str(self.daily_cost_budget)
                if self.daily_cost_budget is not None
                else None
            ),
            "remaining_tokens": self.remaining_tokens,
            "remaining_cost": (
                str(self.remaining_cost) if self.remaining_cost is not None else None
            ),
            "token_fraction": self.token_fraction,
            "cost_fraction": self.cost_fraction,
        }


@dataclass
class _DayUsage:
    settled_tokens: int = 0
    reserved_tokens: int = 0
    settled_cost: Decimal = field(default_factory=lambda: Decimal(0))
    reserved_cost: Decimal = field(default_factory=lambda: Decimal(0))
    settled_requests: int = 0
    open_reservations: int = 0
    released_requests: int = 0


class CostBudgetGuardrail:
    """Daily token and cost budgets per caller, reserve then settle."""

    def __init__(
        self,
        clock: Callable[[], datetime],
        default_policy: BudgetPolicy | None = None,
        policies: Mapping[str, BudgetPolicy] | None = None,
    ) -> None:
        self._clock = clock
        self._default_policy = default_policy
        self._policies: dict[str, BudgetPolicy] = dict(policies or {})
        self._usage: dict[tuple[str, date], _DayUsage] = {}
        self._reservations: dict[str, Reservation] = {}
        self._next_id = 1
        self._lock = threading.Lock()

    def set_policy(self, caller: str, policy: BudgetPolicy) -> None:
        with self._lock:
            self._policies[caller] = policy

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone aware datetime")
        return now

    def _policy_for(self, caller: str) -> BudgetPolicy:
        policy = self._policies.get(caller, self._default_policy)
        if policy is None:
            raise LookupError(f"no budget policy for caller {caller!r}")
        return policy

    def _day_usage(self, caller: str, day: date) -> _DayUsage:
        return self._usage.setdefault((caller, day), _DayUsage())

    def _decide(
        self, caller: str, tokens: int, cost: Decimal, now: datetime
    ) -> BudgetDecision:
        policy = self._policy_for(caller)
        day = now.date()
        usage = self._day_usage(caller, day)
        projected_tokens = usage.settled_tokens + usage.reserved_tokens + tokens
        projected_cost = usage.settled_cost + usage.reserved_cost + cost
        warnings: list[str] = []
        reasons: list[str] = []

        if (
            policy.per_request_token_budget is not None
            and tokens > policy.per_request_token_budget
        ):
            reasons.append(
                f"request tokens {tokens} pass per request budget "
                f"{policy.per_request_token_budget}"
            )
        if (
            policy.per_request_cost_budget is not None
            and cost > policy.per_request_cost_budget
        ):
            reasons.append(
                f"request cost {cost} passes per request budget "
                f"{policy.per_request_cost_budget}"
            )

        checks = (
            ("daily token", projected_tokens, policy.daily_token_budget),
            ("daily cost", projected_cost, policy.daily_cost_budget),
        )
        for label, projected, budget in checks:
            if budget is None:
                continue
            warn_at = Decimal(str(policy.warn_threshold)) * Decimal(budget)
            if Decimal(projected) >= warn_at:
                warnings.append(f"{label} usage at or past warn threshold")
            if policy.hard_stop_threshold is not None:
                stop_at = Decimal(str(policy.hard_stop_threshold)) * Decimal(budget)
                if Decimal(projected) > stop_at:
                    reasons.append(f"{label} budget exceeded")

        return BudgetDecision(
            caller=caller,
            day=day,
            allowed=not reasons,
            warnings=tuple(warnings),
            reasons=tuple(reasons),
            projected_tokens=projected_tokens,
            projected_cost=projected_cost,
        )

    def check(
        self, caller: str, tokens: int, cost: CostInput = Decimal(0)
    ) -> BudgetDecision:
        """Dry run: would this request fit right now. Reserves nothing."""
        tokens = _check_tokens(tokens, "tokens")
        cost = _to_decimal(cost, "cost")
        with self._lock:
            return self._decide(caller, tokens, cost, self._now())

    def reserve(
        self, caller: str, tokens: int, cost: CostInput = Decimal(0)
    ) -> Reservation:
        """Reserve estimated tokens and cost, or raise ``BudgetExceeded``."""
        tokens = _check_tokens(tokens, "tokens")
        cost = _to_decimal(cost, "cost")
        with self._lock:
            now = self._now()
            decision = self._decide(caller, tokens, cost, now)
            if not decision.allowed:
                raise BudgetExceeded(decision)
            reservation = Reservation(
                reservation_id=f"res-{self._next_id}",
                caller=caller,
                day=decision.day,
                reserved_tokens=tokens,
                reserved_cost=cost,
                warnings=decision.warnings,
                created_at=now,
            )
            self._next_id += 1
            usage = self._day_usage(caller, decision.day)
            usage.reserved_tokens += tokens
            usage.reserved_cost += cost
            usage.open_reservations += 1
            self._reservations[reservation.reservation_id] = reservation
            return reservation

    def _open_reservation(self, reservation_id: str) -> Reservation:
        reservation = self._reservations.get(reservation_id)
        if reservation is None:
            raise LookupError(f"unknown reservation {reservation_id!r}")
        if reservation.status != "reserved":
            raise ValueError(
                f"reservation {reservation_id!r} is already {reservation.status}"
            )
        return reservation

    def settle(
        self,
        reservation_id: str,
        actual_tokens: int,
        actual_cost: CostInput = Decimal(0),
    ) -> Reservation:
        """Replace a reservation with actual usage.

        Actual usage above the reservation is recorded as is, so the
        caller pays for it in the daily total instead of the guardrail
        under counting. The charge lands on the reservation day.
        """
        actual_tokens = _check_tokens(actual_tokens, "actual_tokens")
        actual_cost = _to_decimal(actual_cost, "actual_cost")
        with self._lock:
            reservation = self._open_reservation(reservation_id)
            usage = self._day_usage(reservation.caller, reservation.day)
            usage.reserved_tokens -= reservation.reserved_tokens
            usage.reserved_cost -= reservation.reserved_cost
            usage.settled_tokens += actual_tokens
            usage.settled_cost += actual_cost
            usage.open_reservations -= 1
            usage.settled_requests += 1
            reservation.status = "settled"
            reservation.settled_tokens = actual_tokens
            reservation.settled_cost = actual_cost
            return reservation

    def release(self, reservation_id: str) -> Reservation:
        """Give back a reservation for a request that used nothing."""
        with self._lock:
            reservation = self._open_reservation(reservation_id)
            usage = self._day_usage(reservation.caller, reservation.day)
            usage.reserved_tokens -= reservation.reserved_tokens
            usage.reserved_cost -= reservation.reserved_cost
            usage.open_reservations -= 1
            usage.released_requests += 1
            reservation.status = "released"
            return reservation

    def summary(self, caller: str, day: date | None = None) -> UsageSummary:
        """Usage for one caller on one day, today by the clock by default."""
        with self._lock:
            policy = self._policy_for(caller)
            target_day = day if day is not None else self._now().date()
            usage = self._usage.get((caller, target_day), _DayUsage())
            return UsageSummary(
                caller=caller,
                day=target_day,
                settled_tokens=usage.settled_tokens,
                reserved_tokens=usage.reserved_tokens,
                settled_cost=usage.settled_cost,
                reserved_cost=usage.reserved_cost,
                settled_requests=usage.settled_requests,
                open_reservations=usage.open_reservations,
                released_requests=usage.released_requests,
                daily_token_budget=policy.daily_token_budget,
                daily_cost_budget=policy.daily_cost_budget,
            )
