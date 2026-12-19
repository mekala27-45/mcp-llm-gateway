"""Cache hit report over gateway request outcomes.

Cache hits are the cheapest tokens the gateway serves. A falling
hit rate is a cost regression that looks like traffic growth. This
report folds cache outcomes by caller and model into hit rates,
tokens saved on hits, and callers whose hit rate collapsed against
the fleet.

Saved tokens count only on hits with a recorded token size. A hit
without a size still counts toward the rate.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CacheSlice:
    """Hit shape for one caller or model."""

    label: str
    requests: int
    hits: int
    tokens_saved: int

    @property
    def hit_rate(self) -> float | None:
        if not self.requests:
            return None
        return self.hits / self.requests

    def to_dict(self) -> dict[str, object]:
        return {
            "label": self.label,
            "requests": self.requests,
            "hits": self.hits,
            "hit_rate": self.hit_rate,
            "tokens_saved": self.tokens_saved,
        }


@dataclass(frozen=True)
class CacheReport:
    """Cache hit shape across the gateway."""

    requests: int
    hits: int
    tokens_saved: int
    by_caller: tuple[CacheSlice, ...] = field(default_factory=tuple)
    by_model: tuple[CacheSlice, ...] = field(default_factory=tuple)

    @property
    def hit_rate(self) -> float | None:
        if not self.requests:
            return None
        return self.hits / self.requests

    def to_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "hits": self.hits,
            "hit_rate": self.hit_rate,
            "tokens_saved": self.tokens_saved,
            "by_caller": [item.to_dict() for item in self.by_caller],
            "by_model": [item.to_dict() for item in self.by_model],
        }

    def to_markdown(self) -> str:
        rate = self.hit_rate
        rate_text = "n/a" if rate is None else f"{rate:.1%}"
        return (
            "## Cache hits\n\n"
            f"Requests: {self.requests}. Hits: {self.hits} ({rate_text}). "
            f"Tokens saved: {self.tokens_saved}.\n"
        )


def _slices(
    counts: dict[str, list[int]],
) -> tuple[CacheSlice, ...]:
    return tuple(
        sorted(
            (
                CacheSlice(label, values[0], values[1], values[2])
                for label, values in counts.items()
            ),
            key=lambda item: (item.hit_rate is None, item.hit_rate or 0.0, item.label),
        )
    )


def cache_report(outcomes: Iterable[Mapping[str, Any]]) -> CacheReport:
    """Fold cache outcomes into hit rates and saved tokens."""
    by_caller: dict[str, list[int]] = {}
    by_model: dict[str, list[int]] = {}
    requests = 0
    hits = 0
    saved = 0
    for outcome in outcomes:
        if not isinstance(outcome, Mapping):
            raise ValueError("outcomes must be mappings")
        hit = outcome.get("cache_hit", outcome.get("hit"))
        if not isinstance(hit, bool):
            raise ValueError("outcomes need a boolean cache_hit")
        tokens = outcome.get("tokens", 0)
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise ValueError("tokens must be a non negative integer")
        requests += 1
        if hit:
            hits += 1
            saved += tokens
        for key, bucket in (("caller", by_caller), ("model", by_model)):
            label = outcome.get(key)
            if isinstance(label, str) and label:
                values = bucket.setdefault(label, [0, 0, 0])
                values[0] += 1
                if hit:
                    values[1] += 1
                    values[2] += tokens
    return CacheReport(requests, hits, saved, _slices(by_caller), _slices(by_model))
