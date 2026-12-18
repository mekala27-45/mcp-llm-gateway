"""Tenant spend fairness report with concentration measures.

Per caller budgets bound each tenant alone. They do not show whether
spend across tenants is concentrating until one caller is the budget.
This report folds per tenant spend into shares, the top tenant share,
a Gini coefficient over tenant spend, and tenants above a share
ceiling. Costs stay Decimal and floats are refused, matching the
budget guardrail and the spend forecast.

Gini near zero means spend is spread evenly. Gini near one means one
tenant carries nearly everything, which is the shape that turns a
single runaway caller into an outage for everyone else.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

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
class TenantShare:
    """One tenant spend share of the total."""

    tenant: str
    spend: Decimal
    share: float

    def to_dict(self) -> dict[str, object]:
        return {"tenant": self.tenant, "spend": str(self.spend), "share": self.share}


@dataclass(frozen=True)
class FairnessReport:
    """Spend concentration across tenants."""

    tenants: tuple[TenantShare, ...]
    total: Decimal
    gini: float | None
    share_ceiling: float

    @property
    def top_tenant(self) -> TenantShare | None:
        return self.tenants[0] if self.tenants else None

    @property
    def above_ceiling(self) -> tuple[str, ...]:
        return tuple(t.tenant for t in self.tenants if t.share > self.share_ceiling)

    def to_dict(self) -> dict[str, object]:
        return {
            "total": str(self.total),
            "gini": self.gini,
            "share_ceiling": self.share_ceiling,
            "above_ceiling": list(self.above_ceiling),
            "tenants": [tenant.to_dict() for tenant in self.tenants],
        }

    def to_markdown(self) -> str:
        gini_text = "n/a" if self.gini is None else f"{self.gini:.3f}"
        lines = [
            "## Tenant spend fairness",
            "",
            f"Tenants: {len(self.tenants)}. Total spend: {self.total}. "
            f"Gini: {gini_text}. Above share ceiling: {len(self.above_ceiling)}.",
        ]
        return "\n".join(lines) + "\n"


def _gini(values: list[Decimal]) -> float | None:
    if len(values) < 2:
        return None
    ordered = sorted(values)
    total = sum(ordered, Decimal(0))
    if total == 0:
        return 0.0
    weighted = sum((index + 1) * value for index, value in enumerate(ordered))
    count = len(ordered)
    gini = (2 * weighted) / (count * total) - Decimal(count + 1) / Decimal(count)
    return float(gini)


def tenant_fairness_report(
    spend_by_tenant: Mapping[str, CostInput],
    *,
    share_ceiling: float = 0.5,
) -> FairnessReport:
    """Fold per tenant spend into shares and concentration measures."""
    if not 0.0 < share_ceiling <= 1.0:
        raise ValueError("share_ceiling must be within (0, 1]")
    spends = {
        str(tenant): _to_decimal(value, f"spend for {tenant}")
        for tenant, value in spend_by_tenant.items()
    }
    total = sum(spends.values(), Decimal(0))
    tenants = tuple(
        sorted(
            (
                TenantShare(tenant, spend, float(spend / total) if total else 0.0)
                for tenant, spend in spends.items()
            ),
            key=lambda item: (-item.spend, item.tenant),
        )
    )
    return FairnessReport(
        tenants=tenants,
        total=total,
        gini=_gini(list(spends.values())),
        share_ceiling=share_ceiling,
    )
