"""Explicit provider registration, declaration checks, lifecycle and eligibility (PC-004, PC-010, PC-056)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from collections.abc import Awaitable
from pathlib import Path

import pytest

from grenslan.config.provider_config import ConfigValidationError, ProviderConfig, validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.contract import CapabilityDeclaration, Provider
from grenslan.providers.registry import (
    ConfigurationProblem,
    Implementation,
    ImplementationRegistry,
    InstanceSettings,
    ProviderRegistrationError,
)
from grenslan.providers.runtime import ProviderSet

from fixture_providers import (
    FAILURE_DETAIL_TEXT,
    FIXTURE_IMPLEMENTATION,
    FIXTURE_MANIFEST,
    FixtureBehavior,
    FixtureSet,
    NoSearchMethod,
    fixture_config,
)

pytestmark = pytest.mark.gate("F-G15")


def config(*provider_ids: str, registry: ImplementationRegistry, **kwargs: object) -> ProviderConfig:
    return validate_provider_config(fixture_config(*provider_ids, **kwargs), registry.specs())  # type: ignore[arg-type]


async def started(fixtures: FixtureSet, *provider_ids: str, **kwargs: object) -> ProviderSet:
    registry = ImplementationRegistry([fixtures.implementation()])
    return await ProviderSet.start(
        config(*provider_ids, registry=registry, **kwargs), registry, resolver=system_resolver
    )


async def bounded[T](call: Awaitable[T]) -> T:
    """Fail, rather than hang, if a lifecycle deadline is not enforced."""
    return await asyncio.wait_for(call, 5)


def test_duplicate_implementation_ids_are_refused() -> None:
    implementation = FixtureSet().implementation()
    with pytest.raises(ValueError, match="duplicate"):
        ImplementationRegistry([implementation, implementation])


def test_configuration_cannot_select_an_unregistered_implementation() -> None:
    with pytest.raises(ConfigValidationError):
        validate_provider_config(fixture_config("primary"), ImplementationRegistry([]).specs())


async def test_ready_providers_are_eligible_in_configured_order() -> None:
    providers = await started(FixtureSet(), "secondary", "primary")
    assert providers.state("primary") == "ready"
    assert providers.eligible("search", "search.query") == ("secondary", "primary")


async def test_disabled_provider_is_never_created_or_eligible() -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary", "spare", disabled=("spare",))
    assert providers.state("spare") == "disabled"
    assert "spare" not in fixtures.calls
    assert providers.eligible("search", "search.query") == ("primary",)


async def test_failed_initialization_leaves_other_providers_usable() -> None:
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "broken", "primary")
    assert providers.state("broken") == "unavailable"
    assert providers.health("broken").issues[0].code == "provider_unavailable"
    assert providers.eligible("search", "search.query") == ("primary",)


async def test_initialization_exception_is_contained_without_its_message(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="raise")})
    providers = await started(fixtures, "broken", "primary")
    assert providers.state("broken") == "unavailable"
    assert providers.health("broken").issues[0].code == "internal_error"
    assert FAILURE_DETAIL_TEXT not in caplog.text
    assert FAILURE_DETAIL_TEXT not in repr(providers.health("broken"))


async def test_the_reason_for_an_unavailable_provider_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="grenslan.providers")
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail")})
    await started(fixtures, "broken", "primary")
    lines = [record.getMessage() for record in caplog.records]
    assert "provider broken: initializing -> unavailable (provider_unavailable: fixture initialization failed)" in lines
    assert "provider primary: initializing -> ready" in lines


async def test_logged_reasons_are_escaped_and_bounded(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="grenslan.providers")
    message = "first line\nFAKE provider other: ready" + "x" * 900  # within the contract's 1000-character limit
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail", failure_message=message)})
    await started(fixtures, "broken")
    (line,) = [r.getMessage() for r in caplog.records if "-> unavailable" in r.getMessage()]
    assert "\n" not in line
    assert "first line\\nFAKE provider" in line
    assert len(line) < 700
    assert line.endswith("…)")


async def test_hung_initialization_is_bounded_by_the_deadline() -> None:
    fixtures = FixtureSet(behaviors={"slow": FixtureBehavior(initialize="hang")})
    begin = time.monotonic()
    providers = await bounded(started(fixtures, "slow", "primary", timeout_ms=200))
    assert time.monotonic() - begin < 2
    assert providers.state("slow") == "unavailable"
    assert providers.health("slow").issues[0].code == "timeout"
    assert providers.state("primary") == "ready"


async def test_initialization_may_take_the_start_up_allowance_the_provider_declares() -> None:
    behavior = FixtureBehavior(initialize_delay=0.6, startup_timeout_seconds=2.0)
    providers = await bounded(started(FixtureSet(behaviors={"slow": behavior}), "slow", timeout_ms=200))
    assert providers.state("slow") == "ready"


async def test_initialization_beyond_the_declared_start_up_allowance_is_a_timeout() -> None:
    behavior = FixtureBehavior(initialize="hang", startup_timeout_seconds=0.5)
    begin = time.monotonic()
    providers = await bounded(started(FixtureSet(behaviors={"slow": behavior}), "slow", timeout_ms=200))
    assert 0.5 <= time.monotonic() - begin < 2
    assert providers.state("slow") == "unavailable"
    assert providers.health("slow").issues[0].code == "timeout"


async def test_a_start_up_allowance_shorter_than_the_deadline_does_not_shorten_it() -> None:
    behavior = FixtureBehavior(initialize_delay=0.4, startup_timeout_seconds=0.1)
    providers = await bounded(started(FixtureSet(behaviors={"slow": behavior}), "slow", timeout_ms=2000))
    assert providers.state("slow") == "ready"


async def test_the_start_up_allowance_does_not_extend_health_checks() -> None:
    behavior = FixtureBehavior(health="hang", startup_timeout_seconds=30.0)
    providers = await bounded(started(FixtureSet(behaviors={"slow": behavior}), "slow", timeout_ms=200))
    begin = time.monotonic()
    await bounded(providers.check(0.0, 0.0))
    assert time.monotonic() - begin < 2
    assert providers.health("slow").issues[0].code == "timeout"


async def test_degraded_provider_remains_eligible() -> None:
    fixtures = FixtureSet(behaviors={"partial": FixtureBehavior(initial_state="degraded")})
    providers = await started(fixtures, "partial")
    assert providers.state("partial") == "degraded"
    assert providers.eligible("search", "search.query") == ("partial",)


async def test_invalid_initial_state_is_treated_as_unavailable() -> None:
    fixtures = FixtureSet(behaviors={"odd": FixtureBehavior(initial_state="stopped")})
    providers = await started(fixtures, "odd")
    assert providers.state("odd") == "unavailable"


async def test_undeclared_capability_is_not_eligible() -> None:
    providers = await started(FixtureSet(), "primary")
    assert providers.eligible("search", "retrieval.http") == ()
    assert providers.eligible("retrieval", "retrieval.http") == ()


async def test_no_configured_provider_means_no_eligible_route() -> None:
    providers = await started(FixtureSet())
    assert providers.eligible("search", "search.query") == ()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param({"implementation_id": "other"}, "implementation", id="implementation-id"),
        pytest.param({"family": "retrieval"}, "family", id="family"),
        pytest.param({"contract_version": "2.0"}, "contract", id="contract-version"),
        pytest.param(
            {"capabilities": (CapabilityDeclaration(capability="retrieval.http"),)},
            "capability",
            id="foreign-capability",
        ),
        pytest.param({"capabilities": ()}, "capabilit", id="no-capabilities"),
    ],
)
async def test_declaration_mismatch_stops_startup(overrides: dict[str, object], message: str) -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(describe_overrides=overrides)})
    with pytest.raises(ProviderRegistrationError, match=message) as excinfo:
        await started(fixtures, "primary")
    assert "primary" in str(excinfo.value)


async def test_declared_capability_needs_its_method() -> None:
    with pytest.raises(ProviderRegistrationError, match="search"):
        await started(FixtureSet(provider_class=NoSearchMethod), "primary")


async def test_factory_failure_stops_startup_without_its_message() -> None:
    def broken(_settings: object) -> object:
        raise RuntimeError(FAILURE_DETAIL_TEXT)

    registry = ImplementationRegistry(
        [Implementation(FIXTURE_IMPLEMENTATION, "search", broken, FIXTURE_MANIFEST)]  # type: ignore[arg-type]
    )
    with pytest.raises(ProviderRegistrationError) as excinfo:
        await ProviderSet.start(config("primary", registry=registry), registry, resolver=system_resolver)
    assert FAILURE_DETAIL_TEXT not in str(excinfo.value)


async def test_health_refresh_follows_provider_state() -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary")
    behavior = fixtures.behaviors["primary"]
    for state in ("degraded", "unavailable", "ready"):
        behavior.health_state = state
        await providers.check(0.0, 0.0)
        assert providers.state("primary") == state


@pytest.mark.parametrize(("behavior", "code"), [("raise", "internal_error"), ("hang", "timeout")])
async def test_failed_health_check_marks_unavailable(behavior: str, code: str) -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary", timeout_ms=200)
    fixtures.behaviors["primary"].health = behavior  # type: ignore[assignment]
    await bounded(providers.check(0.0, 0.0))
    assert providers.state("primary") == "unavailable"
    assert providers.health("primary").issues[0].code == code


async def test_health_refresh_skips_disabled_providers() -> None:
    fixtures = FixtureSet()
    providers = await started(fixtures, "primary", "spare", disabled=("spare",))
    await providers.check(0.0, 0.0)
    assert providers.state("spare") == "disabled"


async def test_shutdown_stops_every_provider_within_the_deadline() -> None:
    fixtures = FixtureSet(
        behaviors={"stuck": FixtureBehavior(shutdown="hang"), "noisy": FixtureBehavior(shutdown="raise")}
    )
    providers = await started(fixtures, "stuck", "noisy", "primary", timeout_ms=200)
    begin = time.monotonic()
    await bounded(providers.shutdown())
    assert time.monotonic() - begin < 2
    assert {providers.state(p) for p in ("stuck", "noisy", "primary")} == {"stopped"}
    assert all(fixtures.calls[p].shut_down == 1 for p in ("stuck", "noisy", "primary"))
    assert providers.eligible("search", "search.query") == ()


async def test_global_timeout_applies_without_an_instance_override() -> None:
    raw = fixture_config("slow")
    raw["providers"]["slow"]["limits"] = {}
    raw["limits"] = {**raw["limits"], "timeout_ms": 200}
    fixtures = FixtureSet(behaviors={"slow": FixtureBehavior(initialize="hang")})
    registry = ImplementationRegistry([fixtures.implementation()])
    begin = time.monotonic()
    providers = await bounded(
        ProviderSet.start(validate_provider_config(raw, registry.specs()), registry, resolver=system_resolver)
    )
    assert time.monotonic() - begin < 2
    assert providers.state("slow") == "unavailable"


async def test_provider_instance_is_available_only_while_eligible() -> None:
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail")})
    providers = await started(fixtures, "broken", "primary")
    assert providers.provider("primary").describe().implementation_id == FIXTURE_IMPLEMENTATION
    with pytest.raises(LookupError):
        providers.provider("broken")


def test_every_contract_capability_has_an_execution_method() -> None:
    from typing import get_args

    from grenslan.providers.contract import Capability
    from grenslan.providers.registry import METHOD_BY_CAPABILITY

    assert set(METHOD_BY_CAPABILITY) == set(get_args(Capability))


async def test_manifest_verification_failure_stops_startup(tmp_path: Path) -> None:
    manifest = tmp_path / "fixture.json"
    data = json.loads(FIXTURE_MANIFEST.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps(data | {"implementation_version": "other"}), encoding="utf-8")
    with pytest.raises(ProviderRegistrationError, match="primary"):
        await started(FixtureSet(manifest=manifest), "primary")


async def test_disabled_provider_implementation_is_not_verified(tmp_path: Path) -> None:
    fixtures = FixtureSet(manifest=tmp_path / "absent.json")
    providers = await started(fixtures, "spare", disabled=("spare",))
    assert providers.state("spare") == "disabled"


def test_check_registers_enabled_instances_without_initializing() -> None:
    fixtures = FixtureSet()
    registry = ImplementationRegistry([fixtures.implementation()])
    registry.check(config("primary", "spare", registry=registry, disabled=("spare",)))
    assert fixtures.calls["primary"].initialized == 0
    assert "spare" not in fixtures.calls


def test_unsupported_platform_stops_registration() -> None:
    fixtures = FixtureSet(
        behaviors={"primary": FixtureBehavior(describe_overrides={"supported_platforms": ("linux-aarch64",)})}
    )
    registry = ImplementationRegistry([fixtures.implementation()], platform="linux-x86_64")
    with pytest.raises(ProviderRegistrationError, match="platform"):
        registry.check(config("primary", registry=registry))


def test_factories_receive_resolved_scopes_and_effective_limits() -> None:
    received: list[InstanceSettings] = []
    fixtures = FixtureSet()
    base = fixtures.implementation()

    def factory(settings: InstanceSettings) -> Provider:
        received.append(settings)
        return base.factory(settings)

    registry = ImplementationRegistry([dataclasses.replace(base, factory=factory)])
    loaded = config("one", registry=registry, timeout_ms=1500)
    registry.check(loaded)
    (settings,) = received
    assert settings.network_scope == loaded.data["network_scopes"]["public_web"]
    assert settings.disclosure_scope == loaded.data["disclosure_scopes"]["search_queries"]
    assert settings.limits["timeout_ms"] == 1500
    assert settings.limits["max_items"] == loaded.data["limits"]["max_items"]


def test_a_configuration_problem_from_a_factory_is_reported_with_its_message() -> None:
    fixtures = FixtureSet()
    base = fixtures.implementation()

    def factory(settings: InstanceSettings) -> Provider:
        raise ConfigurationProblem("adapter_settings/engines", "at least one engine is required")

    registry = ImplementationRegistry([dataclasses.replace(base, factory=factory)])
    with pytest.raises(ProviderRegistrationError, match=r"'one'.*adapter_settings/engines: at least one engine"):
        registry.check(config("one", registry=registry))
