"""Model mix report over gateway request records.

Routing changes show up in the mix before they show up in the bill.
This report folds requests by model into request share, token
share, and the models carrying a token share far above their
request share, which is where long context traffic concentrates.

Tokens are recorded totals as supplied. Cost needs prices, and this
report does not invent them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ModelSlice:
    """Request and token shape for one model."""

    model: str
    requests: int
    tokens: int

    def to_dict(self) -> dict[str, object]:
        return {
            "model": self.model,
            "requests": self.requests,
            "tokens": self.tokens,
        }


@dataclass(frozen=True)
class ModelMixReport:
    """Model concentration shape across the gateway."""

    requests: int
    tokens: int
    models: tuple[ModelSlice, ...] = field(default_factory=tuple)

    def request_share(self, model: str) -> float | None:
        if not self.requests:
            return None
        for item in self.models:
            if item.model == model:
                return item.requests / self.requests
        return 0.0

    def token_share(self, model: str) -> float | None:
        if not self.tokens:
            return None
        for item in self.models:
            if item.model == model:
                return item.tokens / self.tokens
        return 0.0

    @property
    def token_heavy(self) -> tuple[str, ...]:
        heavy = []
        for item in self.models:
            requests = self.request_share(item.model)
            tokens = self.token_share(item.model)
            if requests and tokens and tokens > 2 * requests:
                heavy.append(item.model)
        return tuple(heavy)

    def to_dict(self) -> dict[str, object]:
        return {
            "requests": self.requests,
            "tokens": self.tokens,
            "token_heavy": list(self.token_heavy),
            "models": [item.to_dict() for item in self.models],
        }

    def to_markdown(self) -> str:
        return (
            "## Model mix\n\n"
            f"Requests: {self.requests}. Tokens: {self.tokens}. "
            f"Models: {len(self.models)}. Token heavy: "
            f"{len(self.token_heavy)}.\n"
        )


def model_mix_report(records: Iterable[Mapping[str, Any]]) -> ModelMixReport:
    """Fold request records by model into mix measures."""
    counts: dict[str, list[int]] = {}
    requests = 0
    tokens_total = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        model = record.get("model")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("records need a model")
        tokens = record.get("tokens", 0)
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise ValueError("tokens must be a non negative integer")
        requests += 1
        tokens_total += tokens
        values = counts.setdefault(model.strip(), [0, 0])
        values[0] += 1
        values[1] += tokens
    models = tuple(
        sorted(
            (ModelSlice(model, values[0], values[1]) for model, values in counts.items()),
            key=lambda item: (-item.tokens, item.model),
        )
    )
    return ModelMixReport(requests, tokens_total, models)
