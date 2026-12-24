"""The recovery cycle: health re-checks, repeated initialization, pacing and shutdown (PC-010, T-525)."""

from __future__ import annotations

import asyncio
import logging

import pytest

from grenslan.config.provider_config import validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.registry import ImplementationRegistry
from grenslan.providers.runtime import ProviderSet

from fixture_providers import FixtureBehavior, FixtureSet, fixture_config

pytestmark = [pytest.mark.gate("F-G15"), pytest.mark.gate("I-G03")]

NO_WAIT = (0.0, 0.0)


async def started(fixtures: FixtureSet, *provider_ids: str, timeout_ms: int = 2000) -> ProviderSet:
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(fixture_config(*provider_ids, timeout_ms=timeout_ms), registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver)


async def test_a_failed_initialization_is_repeated_until_the_provider_serves() -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "primary")
    assert providers.state("primary") == "unavailable"
    await providers.check(*NO_WAIT)
    assert providers.state("primary") == "unavailable"
    assert fixtures.calls["primary"].initialized == 2
    fixtures.behaviors["primary"].initialize = "ok"
    await providers.check(*NO_WAIT)
    assert providers.state("primary") == "ready"
    assert providers.eligible("search", "search.query") == ("primary",)
    assert fixtures.calls["primary"].initialized == 3
    assert fixtures.calls["primary"].health == 0


@pytest.mark.parametrize("behavior", ["raise", "hang"])
async def test_a_repeated_initialization_that_fails_or_overruns_is_contained(behavior: str) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "primary", "spare", timeout_ms=200)
    fixtures.behaviors["primary"].initialize = behavior  # type: ignore[assignment]
    await asyncio.wait_for(providers.check(*NO_WAIT), 5)
    assert providers.state("primary") == "unavailable"
    assert providers.state("spare") == "ready"


async def test_a_serving_provider_is_asked_for_its_health_and_not_initialized_again() -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary")
    fixtures.behaviors["primary"].health_state = "degraded"
    await providers.check(*NO_WAIT)
    assert providers.state("primary") == "degraded"
    assert fixtures.calls["primary"].initialized == 1


async def test_a_provider_that_stops_serving_gets_one_more_health_check_before_initialization() -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary")
    calls, behavior = fixtures.calls["primary"], fixtures.behaviors["primary"]
    behavior.health_state = "unavailable"
    await providers.check(*NO_WAIT)
    assert providers.state("primary") == "unavailable"
    await providers.check(*NO_WAIT)
    assert (calls.health, calls.initialized) == (2, 1)
    await providers.check(*NO_WAIT)
    assert (calls.health, calls.initialized) == (2, 2)
    assert providers.state("primary") == "ready"


async def test_a_momentary_health_failure_recovers_without_initialization() -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary")
    behavior = fixtures.behaviors["primary"]
    behavior.health_state = "unavailable"
    await providers.check(*NO_WAIT)
    behavior.health_state = "ready"
    await providers.check(*NO_WAIT)
    assert providers.state("primary") == "ready"
    assert fixtures.calls["primary"].initialized == 1


async def test_the_wait_between_initializations_doubles_up_to_the_longest_wait() -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "primary")
    calls = fixtures.calls["primary"]
    interval, longest = 0.1, 0.3
    await providers.check(interval, longest)
    assert calls.initialized == 2  # the next attempt waits 0.2 s
    await providers.check(interval, longest)
    assert calls.initialized == 2
    await asyncio.sleep(0.22)
    await providers.check(interval, longest)
    assert calls.initialized == 3  # 0.4 s is beyond the longest wait, so the next attempt waits 0.3 s
    await asyncio.sleep(0.22)
    await providers.check(interval, longest)
    assert calls.initialized == 3
    await asyncio.sleep(0.1)
    await providers.check(interval, longest)
    assert calls.initialized == 4


async def test_the_wait_starts_over_once_the_provider_has_served() -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "primary")
    calls, behavior = fixtures.calls["primary"], fixtures.behaviors["primary"]
    await providers.check(0.0, 3600.0)
    behavior.initialize = "ok"
    await providers.check(0.0, 3600.0)
    assert providers.state("primary") == "ready"
    behavior.initialize, behavior.health_state = "fail", "unavailable"
    await providers.check(3600.0, 3600.0)
    await providers.check(3600.0, 3600.0)
    await providers.check(3600.0, 3600.0)
    assert calls.initialized == 4


async def test_disabled_providers_are_left_alone() -> None:
    fixtures = FixtureSet()
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(fixture_config("primary", "spare", disabled=("spare",)), registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    await providers.check(*NO_WAIT)
    assert providers.state("spare") == "disabled"
    assert "spare" not in fixtures.calls


async def test_a_lasting_failure_is_logged_once_and_recovery_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "primary")
    caplog.set_level(logging.INFO, logger="grenslan.providers")
    caplog.clear()
    await providers.check(*NO_WAIT)
    await providers.check(*NO_WAIT)
    assert caplog.records == []
    fixtures.behaviors["primary"].failure_message = "another cause"
    await providers.check(*NO_WAIT)
    assert [record.getMessage() for record in caplog.records] == [
        "provider primary: initializing -> unavailable (provider_unavailable: another cause)"
    ]
    caplog.clear()
    fixtures.behaviors["primary"].initialize = "ok"
    await providers.check(*NO_WAIT)
    assert "provider primary: initializing -> ready" in [record.getMessage() for record in caplog.records]


async def test_the_loop_runs_cycles_until_it_is_canceled() -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "primary")
    fixtures.behaviors["primary"].initialize = "ok"
    loop = asyncio.create_task(providers.keep_checking(0.02, 0.02))
    try:
        async with asyncio.timeout(5):
            while providers.state("primary") != "ready":
                await asyncio.sleep(0.01)
            while fixtures.calls["primary"].health < 2:
                await asyncio.sleep(0.01)
    finally:
        loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop


async def test_canceling_the_loop_ends_a_running_call_and_shutdown_still_stops_the_provider() -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "primary")
    fixtures.behaviors["primary"].initialize = "hang"
    loop = asyncio.create_task(providers.keep_checking(0.01, 0.01))
    async with asyncio.timeout(5):
        while providers.state("primary") != "initializing":
            await asyncio.sleep(0.01)
        loop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop
        await providers.shutdown()
    assert providers.state("primary") == "stopped"
    assert fixtures.calls["primary"].shut_down == 1


async def test_no_cycle_makes_a_call_after_shutdown() -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary")
    await providers.shutdown()
    await providers.check(*NO_WAIT)
    assert providers.state("primary") == "stopped"
    assert fixtures.calls["primary"].health == 0
