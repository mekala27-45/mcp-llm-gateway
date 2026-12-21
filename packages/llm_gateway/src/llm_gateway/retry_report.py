"""Retry amplification report over gateway request attempts.

Repeated IDs within a caller measure extra attempts. They cannot
establish the cause of a retry or identify retries issued with new IDs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CallerRetries:
    """Attempt shape for one caller."""

    caller: str
    requests: int
    attempts: int

    @property
    def amplification(self) -> float | None:
        if not self.requests:
            return None
        return self.attempts / self.requests

    @property
    def retry_share(self) -> float | None:
        if not self.attempts:
            return None
        return (self.attempts - self.requests) / self.attempts

    def to_dict(self) -> dict[str, object]:
        return {
            "caller": self.caller,
            "requests": self.requests,
            "attempts": self.attempts,
            "amplification": self.amplification,
            "retry_share": self.retry_share,
        }


@dataclass(frozen=True)
class RetryReport:
    """Retry amplification shape across callers."""

    requests: int
    attempts: int
    callers: tuple[CallerRetries, ...] = field(default_factory=tuple)

    @property
    def amplification(self) -> float | None:
        if not self.requests:
            return None
        return self.attempts / self.requests

    @property
    def retry_share(self) -> float | None:
        if not self.attempts:
            return None
        return (self.attempts - self.requests) / self.attempts

    def to_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "attempts": self.attempts,
            "amplification": self.amplification,
            "retry_share": self.retry_share,
            "callers": [caller.to_dict() for caller in self.callers],
        }

    def to_markdown(self) -> str:
        summary = (
            "## Retry amplification\n\n"
            f"Requests: {self.requests}. Attempts: {self.attempts}. "
            f"Amplification: {_ratio(self.amplification)}. "
            f"Retry share: {_share(self.retry_share)}.\n"
        )
        if not self.callers:
            return summary
        rows = [
            summary,
            "| Caller | Requests | Attempts | Amplification | Retry share |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
        for item in self.callers:
            rows.append(
                f"| {_cell(item.caller)} | {item.requests} | {item.attempts} | "
                f"{_ratio(item.amplification)} | {_share(item.retry_share)} |"
            )
        return "\n".join(rows) + "\n"


def _ratio(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}x"


def _share(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _cell(label: str) -> str:
    """Keep punctuation and line breaks from changing the Markdown table."""
    return "".join(
        char if char.isalnum() or char in " .-" else f"&#{ord(char)};"
        for char in " ".join(label.splitlines())
    )


def retry_report(attempts: Iterable[Mapping[str, Any]]) -> RetryReport:
    """Fold attempt records into amplification measures by caller."""
    seen: dict[str, set[str | int]] = {}
    counts: dict[str, int] = {}
    total_attempts = 0
    for attempt in attempts:
        if not isinstance(attempt, Mapping):
            raise ValueError("attempts must be mappings")
        request = attempt.get("request_id", attempt.get("id"))
        if (
            isinstance(request, bool)
            or not isinstance(request, str | int)
            or (isinstance(request, str) and not request.strip())
        ):
            raise ValueError("attempts need a nonblank string or integer request_id")
        caller = attempt.get("caller")
        label = caller.strip() if isinstance(caller, str) and caller.strip() else "unknown"
        total_attempts += 1
        counts[label] = counts.get(label, 0) + 1
        seen.setdefault(label, set()).add(request)
    callers = tuple(
        sorted(
            (CallerRetries(label, len(seen[label]), counts[label]) for label in counts),
            key=lambda item: (-(item.amplification or 0.0), item.caller),
        )
    )
    return RetryReport(
        requests=sum(len(values) for values in seen.values()),
        attempts=total_attempts,
        callers=callers,
    )
