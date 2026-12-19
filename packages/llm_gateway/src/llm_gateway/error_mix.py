"""Error mix report over gateway request outcomes.

An error rate says requests fail. The mix says whether the fix is a
caller fix, a provider fix, or a capacity fix. This report folds
outcome records into status class counts, retryable share, and the
callers and providers carrying the failures, so the first fix is
argued from the mix instead of the loudest incident.

Outcomes are status codes as recorded. A retried request that later
succeeded still counts its failed attempt here, because the attempt
cost capacity either way.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

RETRYABLE = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class ErrorMixReport:
    """Status class and ownership shape over request outcomes."""

    requests: int
    failures: int
    by_class: dict[str, int] = field(default_factory=dict)
    retryable_failures: int = 0
    failures_by_caller: dict[str, int] = field(default_factory=dict)
    failures_by_provider: dict[str, int] = field(default_factory=dict)

    @property
    def failure_rate(self) -> float | None:
        if not self.requests:
            return None
        return self.failures / self.requests

    @property
    def retryable_share(self) -> float | None:
        if not self.failures:
            return None
        return self.retryable_failures / self.failures

    def to_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "failures": self.failures,
            "failure_rate": self.failure_rate,
            "by_class": self.by_class,
            "retryable_failures": self.retryable_failures,
            "retryable_share": self.retryable_share,
            "failures_by_caller": self.failures_by_caller,
            "failures_by_provider": self.failures_by_provider,
        }

    def to_markdown(self) -> str:
        rate = self.failure_rate
        rate_text = "n/a" if rate is None else f"{rate:.1%}"
        return (
            "## Error mix\n\n"
            f"Requests: {self.requests}. Failures: {self.failures} "
            f"({rate_text}). Retryable failures: {self.retryable_failures}.\n"
        )


def error_mix_report(outcomes: Iterable[Mapping[str, Any]]) -> ErrorMixReport:
    """Fold outcome records into status class and ownership counts."""
    by_class: dict[str, int] = {}
    by_caller: dict[str, int] = {}
    by_provider: dict[str, int] = {}
    requests = 0
    failures = 0
    retryable = 0
    for outcome in outcomes:
        if not isinstance(outcome, Mapping):
            raise ValueError("outcomes must be mappings")
        status = outcome.get("status", outcome.get("status_code"))
        if isinstance(status, bool) or not isinstance(status, int):
            raise ValueError("outcomes need an integer status")
        requests += 1
        label = f"{status // 100}xx" if 100 <= status <= 599 else "other"
        by_class[label] = by_class.get(label, 0) + 1
        if status >= 400:
            failures += 1
            if status in RETRYABLE:
                retryable += 1
            caller = outcome.get("caller")
            if isinstance(caller, str) and caller:
                by_caller[caller] = by_caller.get(caller, 0) + 1
            provider = outcome.get("provider")
            if isinstance(provider, str) and provider:
                by_provider[provider] = by_provider.get(provider, 0) + 1
    return ErrorMixReport(
        requests=requests,
        failures=failures,
        by_class=dict(sorted(by_class.items())),
        retryable_failures=retryable,
        failures_by_caller=dict(sorted(by_caller.items())),
        failures_by_provider=dict(sorted(by_provider.items())),
    )
