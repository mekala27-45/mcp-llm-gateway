"""Queue wait report over gateway request timings.

Latency percentiles blend queue wait with model time. Splitting
them decides whether the fix is capacity or a faster model. This
report folds queue wait and service time into wait share, tail wait
by caller, and requests where wait exceeded service.

Times are milliseconds as recorded. A missing split counts apart,
never as zero wait.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class QueueReport:
    """Queue wait shape across gateway requests."""

    requests: int
    unsplit: int
    median_wait_ms: float | None
    wait_share: float | None
    wait_dominant: int
    wait_by_caller: dict[str, float] = field(default_factory=dict)

    @property
    def wait_dominant_share(self) -> float | None:
        split = self.requests - self.unsplit
        if not split:
            return None
        return self.wait_dominant / split

    def to_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "unsplit": self.unsplit,
            "median_wait_ms": self.median_wait_ms,
            "wait_share": self.wait_share,
            "wait_dominant": self.wait_dominant,
            "wait_dominant_share": self.wait_dominant_share,
            "wait_by_caller": self.wait_by_caller,
        }

    def to_markdown(self) -> str:
        share = self.wait_share
        share_text = "n/a" if share is None else f"{share:.1%}"
        return (
            "## Queue wait\n\n"
            f"Requests: {self.requests}. Wait share of latency: "
            f"{share_text}. Wait dominant: {self.wait_dominant}.\n"
        )


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def queue_report(records: Iterable[Mapping[str, Any]]) -> QueueReport:
    """Fold queue wait and service splits into wait measures."""
    waits: list[float] = []
    wait_by_caller: dict[str, float] = {}
    total_wait = 0.0
    total_service = 0.0
    requests = 0
    unsplit = 0
    dominant = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        requests += 1
        wait = _number(record.get("queue_ms", record.get("wait_ms")))
        service = _number(record.get("service_ms", record.get("model_ms")))
        if wait is None or service is None:
            unsplit += 1
            continue
        waits.append(wait)
        total_wait += wait
        total_service += service
        if wait > service:
            dominant += 1
        caller = record.get("caller")
        label = (
            caller.strip() if isinstance(caller, str) and caller.strip() else "unknown"
        )
        wait_by_caller[label] = wait_by_caller.get(label, 0.0) + wait
    total = total_wait + total_service
    return QueueReport(
        requests=requests,
        unsplit=unsplit,
        median_wait_ms=statistics.median(waits) if waits else None,
        wait_share=total_wait / total if total > 0 else None,
        wait_dominant=dominant,
        wait_by_caller=dict(sorted(wait_by_caller.items())),
    )
