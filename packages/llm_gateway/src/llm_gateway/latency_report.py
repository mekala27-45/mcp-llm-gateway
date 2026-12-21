"""Latency percentile report over gateway request durations.

Mean latency hides the tail callers feel. This report folds request
durations by model into median and tail percentiles, the share past
a latency budget, and the slowest model by tail, so timeout policy
is set from the tail instead of the average.

Durations are milliseconds as recorded. Requests without a duration
count apart, never as instant. P90 and p99 use the nearest-rank
method, while the median averages the two middle observations for an
even sample.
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
    median_ms: float | None
    p90_ms: float | None
    p99_ms: float | None
    past_budget: int
    missing_requests: int = 0

    @property
    def timed_requests(self) -> int:
        return self.requests

    @property
    def attempted_requests(self) -> int:
        return self.requests + self.missing_requests

    def to_dict(self) -> dict[str, object]:
        return {
            "model": self.model,
            "requests": self.requests,
            "timed_requests": self.timed_requests,
            "attempted_requests": self.attempted_requests,
            "missing_requests": self.missing_requests,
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
        return next((model.model for model in self.models if model.p90_ms is not None), None)

    def to_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "undated": self.undated,
            "budget_ms": self.budget_ms,
            "percentile_method": "nearest_rank",
            "ranked_by": "p90_ms",
            "slowest_tail_model": self.slowest_tail_model,
            "models": [model.to_dict() for model in self.models],
        }

    def to_markdown(self) -> str:
        lines = [
            "## Gateway latency",
            "",
            f"Requests: {self.requests}. Without duration: {self.undated}. "
            f"Slowest by p90: {self.slowest_tail_model}.",
            "",
            "| Model | Timed/attempted | P90 (ms) | P99 (ms) | Past budget |",
            "|---|---:|---:|---:|---:|",
        ]
        for model in self.models:
            label = model.model.replace("|", "\\|").replace("\n", " ").replace("\r", " ")
            p90 = "n/a" if model.p90_ms is None else f"{model.p90_ms:g}"
            p99 = "n/a" if model.p99_ms is None else f"{model.p99_ms:g}"
            lines.append(
                f"| {label} | {model.timed_requests}/{model.attempted_requests} "
                f"| {p90} | {p99} | {model.past_budget} |"
            )
        return "\n".join(lines) + "\n"


def _percentile(ordered: list[float], percentile: int) -> float:
    # Nearest rank: ceil(percentile * n / 100), with 1-based ranks.
    rank = (percentile * len(ordered) + 99) // 100
    return ordered[rank - 1]


def latency_report(
    records: Iterable[Mapping[str, Any]],
    *,
    budget_ms: float = 5000.0,
) -> LatencyReport:
    """Fold request durations by model into percentile measures."""
    if not math.isfinite(budget_ms) or budget_ms <= 0:
        raise ValueError("budget_ms must be finite and positive")
    durations: dict[str, list[float]] = {}
    attempts: dict[str, int] = {}
    requests = 0
    undated = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        model = record.get("model")
        label = model.strip() if isinstance(model, str) and model.strip() else "unknown"
        requests += 1
        attempts[label] = attempts.get(label, 0) + 1
        values = durations.setdefault(label, [])
        value = record.get("duration_ms", record.get("latency_ms"))
        if isinstance(value, bool) or not isinstance(value, int | float):
            undated += 1
            continue
        number = float(value)
        if not math.isfinite(number) or number < 0:
            undated += 1
            continue
        values.append(number)
    models = []
    for label, values in durations.items():
        ordered = sorted(values)
        models.append(
            ModelLatency(
                model=label,
                requests=len(values),
                median_ms=statistics.median(values) if values else None,
                p90_ms=_percentile(ordered, 90) if values else None,
                p99_ms=_percentile(ordered, 99) if values else None,
                past_budget=sum(1 for value in values if value > budget_ms),
                missing_requests=attempts[label] - len(values),
            )
        )
    models.sort(key=lambda item: (item.p90_ms is None, -(item.p90_ms or 0.0), item.model))
    return LatencyReport(requests, undated, tuple(models), float(budget_ms))
