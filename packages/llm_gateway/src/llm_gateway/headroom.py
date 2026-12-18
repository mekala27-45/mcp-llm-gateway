"""Rate limit headroom report over observed usage windows.

A rate limiter refuses at the ceiling. Headroom reporting shows how
close normal traffic already runs to that ceiling, so a limit raise
or a caller fix happens before refusals do. This report reads usage
samples per caller against a limit and names peak utilization, time
above a warning share, and callers with no headroom left.

Samples are plain numbers per window. Token counts stay integers and
the limit is shared across callers unless per caller limits are
supplied.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class CallerHeadroom:
    """Peak and warning exposure for one caller."""

    caller: str
    limit: int
    peak: int
    peak_utilization: float
    windows_above_warning: int
    windows: int

    @property
    def headroom(self) -> int:
        return self.limit - self.peak

    def to_dict(self) -> dict[str, object]:
        return {
            "caller": self.caller,
            "limit": self.limit,
            "peak": self.peak,
            "peak_utilization": self.peak_utilization,
            "headroom": self.headroom,
            "windows_above_warning": self.windows_above_warning,
            "windows": self.windows,
        }


@dataclass(frozen=True)
class HeadroomReport:
    """Headroom shape across callers."""

    callers: tuple[CallerHeadroom, ...]
    warning_share: float

    @property
    def at_ceiling(self) -> tuple[str, ...]:
        return tuple(c.caller for c in self.callers if c.headroom <= 0)

    @property
    def near_ceiling(self) -> tuple[str, ...]:
        return tuple(
            c.caller
            for c in self.callers
            if c.headroom > 0 and c.peak_utilization >= self.warning_share
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "warning_share": self.warning_share,
            "at_ceiling": list(self.at_ceiling),
            "near_ceiling": list(self.near_ceiling),
            "callers": [caller.to_dict() for caller in self.callers],
        }

    def to_markdown(self) -> str:
        return (
            "## Rate limit headroom\n\n"
            f"Callers: {len(self.callers)}. At ceiling: {len(self.at_ceiling)}. "
            f"Near ceiling: {len(self.near_ceiling)}.\n"
        )


def headroom_report(
    usage_by_caller: Mapping[str, Sequence[int]],
    *,
    limit: int,
    limits_by_caller: Mapping[str, int] | None = None,
    warning_share: float = 0.8,
) -> HeadroomReport:
    """Fold per caller usage samples into peak headroom measures."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    if not 0.0 < warning_share <= 1.0:
        raise ValueError("warning_share must be within (0, 1]")
    overrides = dict(limits_by_caller or {})
    callers: list[CallerHeadroom] = []
    for caller in sorted(usage_by_caller):
        samples = list(usage_by_caller[caller])
        for sample in samples:
            if isinstance(sample, bool) or not isinstance(sample, int) or sample < 0:
                raise ValueError("usage samples must be non negative integers")
        caller_limit = overrides.get(caller, limit)
        if caller_limit <= 0:
            raise ValueError("caller limits must be positive")
        peak = max(samples, default=0)
        warning_line = warning_share * caller_limit
        callers.append(
            CallerHeadroom(
                caller=str(caller),
                limit=caller_limit,
                peak=peak,
                peak_utilization=peak / caller_limit,
                windows_above_warning=sum(1 for s in samples if s >= warning_line),
                windows=len(samples),
            )
        )
    callers.sort(key=lambda c: (-c.peak_utilization, c.caller))
    return HeadroomReport(tuple(callers), warning_share)
