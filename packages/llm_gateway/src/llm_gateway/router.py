"""Primary first, then the backup. route() hands back one reply or raises. A reply that comes
after its provider was given up on is closed with its connection and never read.

Each provider also has a circuit breaker. After a run of failures that say the provider, not
the request, is at fault, the breaker opens and later requests skip that provider instead of
paying its timeout again. When the cooldown ends, one request probes it. A good probe closes
the breaker. A failed probe opens it again for longer, up to a cap."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from gateway_common.logs import log_event
from llm_gateway.providers import Provider

logger = logging.getLogger("llm_gateway.router")

# Statuses that say the request itself is wrong, so the backup would refuse it too.
CLIENT_ERRORS = frozenset({400, 413, 422})

# How a request was admitted past a breaker: in the normal closed state, or as the one
# half open probe that decides whether an open breaker closes again.
Admission = Literal["closed", "probe"]


class NoProvider(Exception):
    """Every provider failed, timed out, was rate limited or had its breaker open."""

    def __init__(self, attempts: list[str]) -> None:
        super().__init__(", ".join(attempts))
        self.attempts = attempts


class ProviderRejected(Exception):
    """A provider refused the request as invalid."""

    def __init__(self, attempts: list[str]) -> None:
        super().__init__(", ".join(attempts))
        self.attempts = attempts


@dataclass
class Routed:
    """The one reply that will reach the client: a stream that starts with its first chunk,
    or a whole body."""

    provider: Provider
    reply: httpx.Response
    attempts: list[str]
    body: AsyncIterator[bytes] | None = None
    payload: bytes = b""


@dataclass
class _Breaker:
    """Breaker state for one provider. Times are on the router clock, never wall time."""

    base_cooldown_s: float
    consecutive_failures: int = 0
    open_until: float = 0.0
    probe_in_flight: bool = False
    # The cooldown the next opening will use. It grows after each failed probe and
    # returns to the base value when a probe succeeds.
    next_cooldown_s: float = field(init=False)

    def __post_init__(self) -> None:
        self.next_cooldown_s = self.base_cooldown_s


async def _starting_with(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for chunk in rest:
        yield chunk


def _seconds(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None


async def _close(reply: httpx.Response | None) -> None:
    if reply is not None:
        await reply.aclose()


def _counts_toward_breaker(outcome: str) -> bool:
    """True when the outcome blames the provider. A request the provider refused as
    invalid and a 429 say nothing about whether it can serve the next request. The
    429 has its own cooling down order, and a refusal is raised to the client."""
    return outcome not in ("ok", "rate_limited") and not outcome.startswith("rejected")


class Router:
    def __init__(
        self,
        primary: Provider,
        backup: Provider | None,
        clock: Callable[[], float] = time.monotonic,
        failure_threshold: int = 3,
        cooldown_s: float = 30.0,
        max_cooldown_s: float = 300.0,
    ) -> None:
        if type(failure_threshold) is not int or failure_threshold < 1:
            raise ValueError("the breaker failure threshold must be a whole number above zero")
        if cooldown_s <= 0:
            raise ValueError("the breaker cooldown must be above zero seconds")
        if max_cooldown_s < cooldown_s:
            raise ValueError("the breaker maximum cooldown must not be below the cooldown")
        self._providers = [p for p in (primary, backup) if p is not None]
        self._clock = clock
        self._failure_threshold = failure_threshold
        self._max_cooldown_s = max_cooldown_s
        self._cooling_until: dict[str, float] = {}
        self._breakers = {p.name: _Breaker(cooldown_s) for p in self._providers}

    def _order(self) -> list[Provider]:
        """The configured order, with a provider that is cooling down after a 429 moved last.
        It is still tried when nothing else answers."""
        now = self._clock()
        return sorted(self._providers, key=lambda p: self._cooling_until.get(p.name, 0.0) > now)

    def _claim(self, provider: Provider) -> Admission | None:
        """Admit one request past the breaker, or return None to skip the provider.

        Claiming is synchronous, so two requests racing at the end of a cooldown
        cannot both become the probe. The claim is settled in _record, or released
        by route() when the attempt ends in an exception nobody planned for."""
        breaker = self._breakers[provider.name]
        if breaker.open_until == 0.0:
            return "closed"
        if breaker.open_until > self._clock() or breaker.probe_in_flight:
            return None
        breaker.probe_in_flight = True
        return "probe"

    def _record(self, provider: Provider, admission: Admission, outcome: str) -> None:
        """Settle a claim from what the attempt did.

        Only success closes a breaker and only a provider failure opens one. A 429
        or a refused request leaves the state as it was, apart from releasing a
        probe claim, so the next request may probe again."""
        breaker = self._breakers[provider.name]
        if admission == "probe":
            breaker.probe_in_flight = False
        if outcome == "ok":
            if admission == "probe":
                breaker.consecutive_failures = 0
                breaker.open_until = 0.0
                breaker.next_cooldown_s = breaker.base_cooldown_s
                log_event(logger, "circuit breaker closed", provider=provider.name)
            elif breaker.open_until == 0.0:
                # A success that was already in flight when other failures opened
                # the breaker is stale evidence. It does not close it early.
                breaker.consecutive_failures = 0
            return
        if not _counts_toward_breaker(outcome):
            return
        if admission == "closed" and breaker.open_until != 0.0:
            # Likewise, a failure that was in flight when the breaker opened does
            # not push the end of the cooldown further out.
            return
        breaker.consecutive_failures += 1
        if admission == "probe" or breaker.consecutive_failures >= self._failure_threshold:
            cooldown = breaker.next_cooldown_s
            breaker.open_until = self._clock() + cooldown
            breaker.next_cooldown_s = min(cooldown * 2, self._max_cooldown_s)
            log_event(
                logger,
                "circuit breaker opened",
                level=logging.WARNING,
                provider=provider.name,
                outcome=outcome,
                consecutive_failures=breaker.consecutive_failures,
                cooldown_s=cooldown,
            )

    async def route(self, body: dict[str, Any], stream: bool) -> Routed:
        attempts: list[str] = []
        for provider in self._order():
            admission = self._claim(provider)
            if admission is None:
                attempts.append(f"{provider.name}:circuit_open")
                continue
            try:
                outcome, routed = await self._try(provider, body, stream)
            except BaseException:
                # Cancellation or a bug must not leave a probe claimed for good.
                # The state is otherwise unchanged, so a later request can probe.
                self._breakers[provider.name].probe_in_flight = False
                raise
            self._record(provider, admission, outcome)
            attempts.append(f"{provider.name}:{outcome}")
            if routed is not None:
                routed.attempts = attempts
                return routed
            log_event(
                logger,
                "provider failed",
                level=logging.WARNING,
                provider=provider.name,
                outcome=outcome,
            )
            if outcome.startswith("rejected"):
                raise ProviderRejected(attempts)
        raise NoProvider(attempts)

    async def _try(
        self, provider: Provider, body: dict[str, Any], stream: bool
    ) -> tuple[str, Routed | None]:
        reply: httpx.Response | None = None
        try:
            # For a stream the timeout runs to the first byte of the body, because headers
            # alone say nothing about whether tokens are coming. Otherwise it covers the whole
            # reply. When it fires, the request is cancelled and its connection closed.
            async with asyncio.timeout(provider.config.timeout_ms / 1000):
                reply = await provider.open(body)
                if reply.status_code == 200 and stream:
                    chunks = reply.aiter_raw()
                    first = await anext(chunks, b"")
                    return "ok", Routed(provider, reply, [], body=_starting_with(first, chunks))
                if reply.status_code == 200:
                    return "ok", Routed(provider, reply, [], payload=await reply.aread())
                outcome = self._refusal(provider, reply)
        except (TimeoutError, httpx.TimeoutException):
            outcome = "timeout"
        except httpx.HTTPError:
            outcome = "unreachable"
        except BaseException:
            await _close(reply)
            raise
        await _close(reply)
        return outcome, None

    def _refusal(self, provider: Provider, reply: httpx.Response) -> str:
        if reply.status_code == 429:
            pause = _seconds(reply.headers.get("retry-after"))
            if pause:
                self._cooling_until[provider.name] = self._clock() + pause
            return "rate_limited"
        if reply.status_code in CLIENT_ERRORS:
            return f"rejected_{reply.status_code}"
        return f"status_{reply.status_code}"
