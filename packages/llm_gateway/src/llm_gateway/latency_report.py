"""Latency percentile report over gateway request durations.

Mean latency hides the tail callers feel. This report folds request
durations by model into median and tail percentiles, the share past
a latency budget, and the slowest model by tail, so timeout policy
is set from the tail instead of the average.

Durations are milliseconds as recorded. Requests without a duration
count apart, never as instant.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ModelLatency:
    """Duration percentiles for one model."""

    model: str
    requests: int
    median_ms: float
    p90_ms: float
    p99_ms: float
    past_budget: int

    def to_dict(self) -> dict[str, object]:
        return {
            "model": self.model,
            "requests": self.requests,
            "median_ms": self.median_ms,
            "p90_ms": self.p90_ms,
            "p99_ms": self.p99_ms,
            "past_budget": self.past_budget,
        }


@dataclass(frozen=True)
class LatencyReport:
    """Latency shape across models."""

    requests: int
    undated: int
    models: tuple[ModelLatency, ...] = field(default_factory=tuple)
    budget_ms: float = 5000.0

    @property
    def slowest_tail_model(self) -> str | None:
        return self.models[0].model if self.models else None

    def to_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "undated": self.undated,
            "budget_ms": self.budget_ms,
            "slowest_tail_model": self.slowest_tail_model,
            "models": [model.to_dict() for model in self.models],
        }

    def to_markdown(self) -> str:
        return (
            "## Gateway latency\n\n"
            f"Requests: {self.requests}. Without duration: {self.undated}. "
            f"Slowest tail model: {self.slowest_tail_model}.\n"
        )


def _percentile(ordered: list[float], share: float) -> float:
    index = min(int(share * len(ordered)), len(ordered) - 1)
    return ordered[index]


def latency_report(
    records: Iterable[Mapping[str, Any]],
    *,
    budget_ms: float = 5000.0,
) -> LatencyReport:
    """Fold request durations by model into percentile measures."""
    if budget_ms <= 0:
        raise ValueError("budget_ms must be positive")
    durations: dict[str, list[float]] = {}
    requests = 0
    undated = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        model = record.get("model")
        label = model.strip() if isinstance(model, str) and model.strip() else "unknown"
        requests += 1
        value = record.get("duration_ms", record.get("latency_ms"))
        if isinstance(value, bool) or not isinstance(value, int | float):
            undated += 1
            continue
        number = float(value)
        if not math.isfinite(number) or number < 0:
            undated += 1
            continue
        durations.setdefault(label, []).append(number)
    models = []
    for label, values in durations.items():
        ordered = sorted(values)
        models.append(
            ModelLatency(
                model=label,
                requests=len(values),
                median_ms=statistics.median(values),
                p90_ms=_percentile(ordered, 0.9),
                p99_ms=_percentile(ordered, 0.99),
                past_budget=sum(1 for value in values if value > budget_ms),
            )
        )
    models.sort(key=lambda item: -item.p90_ms)
    return LatencyReport(requests, undated, tuple(models), float(budget_ms))
