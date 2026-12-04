"""The provider circuit breaker: opening, skipping, probing and closing.

The unit tests drive the router with a fake provider and a fake clock, so the
cooldowns are exact and nothing sleeps. One test goes through the whole stack
to prove the settings reach the router and the skip lands in the request log."""

import asyncio
from typing import Any

import httpx
import pytest
from llm_stack import chat, post_stream, running_llm_stack, text_of

from llm_gateway.providers import Provider
from llm_gateway.router import NoProvider, ProviderRejected, Router
from llm_gateway.settings import ProviderConfig, Settings
from mock_providers.app import Behavior

# One scripted answer from a fake provider: a status, an exception to raise, or
# a status held back until an event is set, for requests left in flight.
Outcome = int | Exception | tuple[int, asyncio.Event]


class FakeProvider(Provider):
    def __init__(self, name: str, outcomes: list[Outcome]) -> None:
        self.config = ProviderConfig(name, f"https://{name}.test/v1")
        self.outcomes = list(outcomes)
        self.calls = 0
        self.entered = asyncio.Event()

    async def open(self, body: dict[str, Any]) -> httpx.Response:
        self.calls += 1
        self.entered.set()
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, tuple):
            status, gate = outcome
            await gate.wait()
            outcome = status
        if isinstance(outcome, Exception):
            raise outcome
        return httpx.Response(outcome, json={"choices": []})


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_router(
    primary: FakeProvider,
    backup: FakeProvider | None,
    clock: Clock,
    threshold: int = 3,
    cooldown_s: float = 30.0,
    max_cooldown_s: float = 300.0,
) -> Router:
    return Router(
        primary,
        backup,
        clock=clock,
        failure_threshold=threshold,
        cooldown_s=cooldown_s,
        max_cooldown_s=max_cooldown_s,
    )


async def routed(router: Router) -> tuple[str, list[str]]:
    reply = await router.route({}, stream=False)
    await reply.reply.aclose()
    return reply.provider.name, reply.attempts


async def test_the_breaker_opens_after_a_run_of_failures_and_skips_the_provider() -> None:
    primary = FakeProvider("primary", [500, 502, 503])
    backup = FakeProvider("backup", [200, 200, 200, 200])
    router = make_router(primary, backup, Clock())

    for _ in range(3):
        assert (await routed(router))[0] == "backup"
    provider, attempts = await routed(router)

    assert provider == "backup"
    assert attempts == ["primary:circuit_open", "backup:ok"]
    assert primary.calls == 3


async def test_a_success_clears_the_run_of_failures() -> None:
    primary = FakeProvider("primary", [500, 500, 200, 500, 500, 200])
    backup = FakeProvider("backup", [200, 200, 200, 200])
    router = make_router(primary, backup, Clock())

    answers = [(await routed(router))[0] for _ in range(6)]

    assert answers == ["backup", "backup", "primary", "backup", "backup", "primary"]
    assert primary.calls == 6


async def test_a_good_probe_after_the_cooldown_closes_the_breaker() -> None:
    clock = Clock()
    primary = FakeProvider("primary", [500, 200, 200])
    backup = FakeProvider("backup", [200, 200])
    router = make_router(primary, backup, clock, threshold=1, cooldown_s=10.0)

    assert (await routed(router))[0] == "backup"
    assert (await routed(router))[1] == ["primary:circuit_open", "backup:ok"]
    clock.advance(10.0)

    assert await routed(router) == ("primary", ["primary:ok"])
    assert await routed(router) == ("primary", ["primary:ok"])


async def test_a_failed_probe_opens_the_breaker_for_longer() -> None:
    clock = Clock()
    primary = FakeProvider("primary", [500, 500, 200])
    backup = FakeProvider("backup", [200, 200, 200, 200])
    router = make_router(primary, backup, clock, threshold=1, cooldown_s=10.0)

    await routed(router)
    clock.advance(10.0)
    assert (await routed(router))[1] == ["primary:status_500", "backup:ok"]

    # The second wait is doubled, so ten seconds is no longer enough.
    clock.advance(10.0)
    assert (await routed(router))[1] == ["primary:circuit_open", "backup:ok"]
    clock.advance(10.0)
    assert await routed(router) == ("primary", ["primary:ok"])


async def test_only_one_probe_runs_at_a_time() -> None:
    clock = Clock()
    gate = asyncio.Event()
    primary = FakeProvider("primary", [500, (200, gate), 200])
    backup = FakeProvider("backup", [200, 200])
    router = make_router(primary, backup, clock, threshold=1, cooldown_s=10.0)

    await routed(router)
    clock.advance(10.0)
    primary.entered.clear()
    probe = asyncio.create_task(router.route({}, stream=False))
    await primary.entered.wait()

    # While the probe is in flight, another request goes straight to the backup.
    assert (await routed(router))[1] == ["primary:circuit_open", "backup:ok"]
    gate.set()
    reply = await probe
    await reply.reply.aclose()
    assert reply.provider.name == "primary"
    assert (await routed(router))[0] == "primary"


async def test_a_refused_request_and_a_429_do_not_count_toward_the_breaker() -> None:
    primary = FakeProvider("primary", [400, 429, 500, 200])
    backup = FakeProvider("backup", [200, 200])
    router = make_router(primary, backup, Clock(), threshold=2)

    with pytest.raises(ProviderRejected):
        await router.route({}, stream=False)
    assert (await routed(router))[1] == ["primary:rate_limited", "backup:ok"]
    assert (await routed(router))[1] == ["primary:status_500", "backup:ok"]
    # One counted failure so far, so the primary is still tried and answers.
    assert await routed(router) == ("primary", ["primary:ok"])


async def test_both_breakers_open_fails_fast_without_calling_either_provider() -> None:
    primary = FakeProvider("primary", [500])
    backup = FakeProvider("backup", [502])
    router = make_router(primary, backup, Clock(), threshold=1)

    with pytest.raises(NoProvider):
        await router.route({}, stream=False)
    with pytest.raises(NoProvider) as refused:
        await router.route({}, stream=False)

    assert refused.value.attempts == ["primary:circuit_open", "backup:circuit_open"]
    assert (primary.calls, backup.calls) == (1, 1)


async def test_an_unexpected_error_during_a_probe_does_not_claim_it_for_good() -> None:
    clock = Clock()
    primary = FakeProvider("primary", [500, RuntimeError("boom"), 200])
    backup = FakeProvider("backup", [200])
    router = make_router(primary, backup, clock, threshold=1, cooldown_s=10.0)

    await routed(router)
    clock.advance(10.0)
    with pytest.raises(RuntimeError, match="boom"):
        await router.route({}, stream=False)
    assert await routed(router) == ("primary", ["primary:ok"])


async def test_a_stale_success_does_not_close_an_open_breaker_early() -> None:
    gate = asyncio.Event()
    primary = FakeProvider("primary", [(200, gate), 500, 500])
    backup = FakeProvider("backup", [200, 200, 200])
    router = make_router(primary, backup, Clock(), threshold=2)

    early = asyncio.create_task(router.route({}, stream=False))
    await primary.entered.wait()
    await routed(router)
    await routed(router)
    gate.set()
    reply = await early
    await reply.reply.aclose()
    assert reply.provider.name == "primary"

    assert (await routed(router))[1] == ["primary:circuit_open", "backup:ok"]


async def test_a_stale_failure_does_not_extend_the_cooldown() -> None:
    clock = Clock()
    gate = asyncio.Event()
    primary = FakeProvider("primary", [(500, gate), 500, 200])
    backup = FakeProvider("backup", [200, 200, 200])
    router = make_router(primary, backup, clock, threshold=1, cooldown_s=10.0)

    early = asyncio.create_task(router.route({}, stream=False))
    await primary.entered.wait()
    await routed(router)
    clock.advance(9.0)
    gate.set()
    reply = await early
    await reply.reply.aclose()
    assert reply.provider.name == "backup"

    clock.advance(1.0)
    assert await routed(router) == ("primary", ["primary:ok"])


def test_breaker_settings_come_from_the_environment_and_are_checked() -> None:
    settings = Settings.from_env(
        {
            "LLM_GATEWAY_SECRET": "x" * 32,
            "LLM_GATEWAY_BREAKER_FAILURES": "5",
            "LLM_GATEWAY_BREAKER_COOLDOWN_S": "12.5",
            "LLM_GATEWAY_BREAKER_MAX_COOLDOWN_S": "60",
        }
    )
    assert settings.breaker_failure_threshold == 5
    assert settings.breaker_cooldown_s == 12.5
    assert settings.breaker_max_cooldown_s == 60.0

    with pytest.raises(ValueError, match="failure threshold"):
        Settings.from_env({"LLM_GATEWAY_SECRET": "x" * 32, "LLM_GATEWAY_BREAKER_FAILURES": "0"})
    with pytest.raises(ValueError, match="maximum cooldown"):
        Settings.from_env(
            {
                "LLM_GATEWAY_SECRET": "x" * 32,
                "LLM_GATEWAY_BREAKER_COOLDOWN_S": "90",
                "LLM_GATEWAY_BREAKER_MAX_COOLDOWN_S": "60",
            }
        )


def test_the_gateway_skips_a_failing_primary_and_logs_the_skip() -> None:
    plain = "Your refund was approved and should arrive within three days."
    with running_llm_stack(breaker_failure_threshold=2) as stack:
        stack.primary.behavior = Behavior(status=500)
        stack.backup.behavior = Behavior(text=plain)
        replies = [post_stream(stack.url, chat(), stack.headers) for _ in range(3)]
        log = stack.logged(3)
        primary_calls = len(stack.primary.requests)

    assert [text_of(reply) for reply in replies] == [plain, plain, plain]
    assert primary_calls == 2
    assert [row[1] for row in log] == [
        "primary:status_500,backup:ok",
        "primary:status_500,backup:ok",
        "primary:circuit_open,backup:ok",
    ]
