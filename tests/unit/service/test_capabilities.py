"""capabilities_get: authorization-aware capability projection (TC-042, TC-043, PC-010, PC-064)."""

from __future__ import annotations

import dataclasses
import json
import logging
from typing import Any

import pytest

from grenslan import __version__
from grenslan.config.provider_config import validate_provider_config
from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.providers.contract import CapabilityDeclaration
from grenslan.providers.registry import Implementation, ImplementationRegistry
from grenslan.providers.runtime import ProviderSet
from grenslan.server.runner import TOOL_REQUIREMENTS, search_retriever
from grenslan.service.browser_sessions import browser_limits, session_limits_note
from grenslan.service.browser_tools import observation_note
from grenslan.service.capabilities import ASYNC_SUPPORTED, CapabilitiesHandler, public_limits
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchKind, Invocation, ToolDispatcher
from grenslan.service.profiles import CHALLENGE_PERMISSION, RENDER_PERMISSION, profile_tools

from fixture_providers import (
    FIXTURE_RETRIEVAL_IMPLEMENTATION,
    FIXTURE_RETRIEVAL_MANIFEST,
    FixtureBehavior,
    FixtureBrowsers,
    FixtureRetrievalProvider,
    FixtureSearchProvider,
    FixtureSet,
    fixture_browser_settings,
    fixture_config,
    with_fixture_browsers,
)

pytestmark = pytest.mark.gate("F-G16")

REGISTRY = ToolRegistry.load()
SEARCH_TOOLS = ("web_search", "image_search")
EVERYTHING = frozenset(REGISTRY.tool_names)


class GrantedPermissions:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


def context(permissions: frozenset[str] = EVERYTHING, profile: str | None = None) -> InvocationContext:
    return InvocationContext(
        application_id="app-a", user_id=None, agent_id=None, instance_id=None, permissions=permissions, profile=profile
    )


async def providers_for(fixtures: FixtureSet, *ids: str, disabled: tuple[str, ...] = ()) -> tuple[ProviderSet, Any]:
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(fixture_config(*ids, disabled=disabled), registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver), config


async def capabilities(
    providers: ProviderSet,
    config: Any,
    *,
    arguments: dict[str, Any] | None = None,
    caller: InvocationContext | None = None,
    profile: str = "full",
    implemented: tuple[str, ...] = SEARCH_TOOLS,
    notes: dict[str, Any] | None = None,
    asynchronous: frozenset[str] = frozenset(),
    retrieval: RetrievalSettings | None = None,
) -> dict[str, Any]:
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements={"capabilities_get": (), **{tool: ("search.query",) for tool in implemented}},
        profile_name=profile,
        profile=profile_tools(profile),
        limits=public_limits(config),
        notes=notes,
        asynchronous=asynchronous,
        retrieval=retrieval,
    )
    handlers: dict[str, Any] = {"capabilities_get": handler}
    for tool in implemented:
        handlers[tool] = handler  # only exposure matters here; search handlers are not exercised
    dispatcher = ToolDispatcher(
        REGISTRY,
        handlers=handlers,
        policy=GrantedPermissions(),
        profile=profile_tools(profile),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=1024, max_array_items=64, max_depth=8),
        cancel_grace_seconds=0.5,
        admission=None,
        max_wait_seconds=1.0,
    )
    body = json.dumps(arguments or {}).encode()
    result = await dispatcher.invoke_body("capabilities_get", body, caller or context())
    assert result.kind is DispatchKind.OUTCOME
    assert result.envelope is not None
    assert result.envelope["status"] == "completed", result.envelope
    return dict(result.envelope["result"])


def by_name(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["name"]: entry for entry in result["capabilities"]}


async def test_reports_service_identity_profile_and_limits() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    result = await capabilities(providers, config)
    assert result["service"] == "grenslan"
    assert result["service_version"] == __version__
    assert result["contract_version"] == "1.0"
    assert result["profile"] == "full"
    limits = config.data["limits"]
    assert result["limits"] == {
        "max_output_bytes": limits["max_output_bytes"],
        "max_download_bytes": limits["max_download_bytes"],
        "max_timeout_ms": limits["timeout_ms"],
        "max_concurrency": limits["max_concurrency"],
        "max_batch_items": 10,
    }


async def test_ready_provider_makes_search_enabled() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    entries = by_name(await capabilities(providers, config))
    assert entries["web_search"]["status"] == "enabled"
    assert entries["capabilities_get"]["status"] == "enabled"


async def test_unimplemented_visible_tools_are_unsupported() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    entries = by_name(await capabilities(providers, config))
    assert entries["document_read"]["status"] == "unsupported"
    assert entries["operation_status"]["status"] == "unsupported"


async def test_failed_provider_makes_its_functions_unavailable_and_not_others() -> None:
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail")})
    providers, config = await providers_for(fixtures, "broken")
    entries = by_name(await capabilities(providers, config))
    assert entries["web_search"]["status"] == "unavailable"
    assert entries["capabilities_get"]["status"] == "enabled"


async def test_one_working_provider_keeps_the_function_enabled() -> None:
    fixtures = FixtureSet(behaviors={"broken": FixtureBehavior(initialize="fail")})
    providers, config = await providers_for(fixtures, "broken", "primary")
    assert by_name(await capabilities(providers, config))["web_search"]["status"] == "enabled"


@pytest.mark.gate("F-G19")
async def test_no_enabled_provider_means_disabled() -> None:
    providers, config = await providers_for(FixtureSet(), "spare", disabled=("spare",))
    assert by_name(await capabilities(providers, config))["web_search"]["status"] == "disabled"
    providers, config = await providers_for(FixtureSet())
    assert by_name(await capabilities(providers, config))["web_search"]["status"] == "disabled"


async def test_degraded_provider_is_enabled_with_a_limitation() -> None:
    fixtures = FixtureSet(behaviors={"partial": FixtureBehavior(initial_state="degraded")})
    providers, config = await providers_for(fixtures, "partial")
    entry = by_name(await capabilities(providers, config))["web_search"]
    assert entry["status"] == "enabled"
    assert entry["limitations"]


async def test_formats_and_limitations_come_from_serving_declarations() -> None:
    declaration = (
        CapabilityDeclaration(
            capability="search.query", formats=("json", "html"), limitations=("results are snippets only",)
        ),
    )
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(describe_overrides={"capabilities": declaration})})
    providers, config = await providers_for(fixtures, "primary")
    entry = by_name(await capabilities(providers, config))["web_search"]
    assert entry["formats"] == ["html", "json"]
    assert entry["limitations"] == ["results are snippets only"]


async def test_limitations_a_provider_declares_after_a_health_check_are_reported() -> None:
    fixtures = FixtureSet()
    providers, config = await providers_for(fixtures, "primary")
    assert "limitations" not in by_name(await capabilities(providers, config))["web_search"]
    changed = (
        CapabilityDeclaration(
            capability="search.query", categories=("general",), limitations=("an upstream source is unavailable",)
        ),
    )
    fixtures.behaviors["primary"].describe_overrides = {"capabilities": changed}
    await providers.check(0.0, 0.0)
    assert by_name(await capabilities(providers, config))["web_search"]["limitations"] == [
        "an upstream source is unavailable"
    ]
    fixtures.behaviors["primary"].describe_overrides = {}
    await providers.check(0.0, 0.0)
    assert "limitations" not in by_name(await capabilities(providers, config))["web_search"]


async def test_a_description_that_fails_after_a_health_check_keeps_the_stored_one_and_logs_the_error_type(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fixtures = FixtureSet()
    providers, config = await providers_for(fixtures, "primary")
    limited = (
        CapabilityDeclaration(
            capability="search.query", categories=("general",), limitations=("an upstream source is unavailable",)
        ),
    )
    fixtures.behaviors["primary"].describe_overrides = {"capabilities": limited}
    await providers.check(0.0, 0.0)

    def failing(self: FixtureSearchProvider) -> None:
        raise ValueError("describe secret detail")

    monkeypatch.setattr(FixtureSearchProvider, "describe", failing)
    with caplog.at_level(logging.WARNING, logger="grenslan.providers"):
        await providers.check(0.0, 0.0)
    assert by_name(await capabilities(providers, config))["web_search"]["limitations"] == [
        "an upstream source is unavailable"
    ]
    messages = [record.getMessage() for record in caplog.records]
    assert any("describe failed (ValueError)" in message for message in messages)
    assert not any("describe secret detail" in message for message in messages)


async def test_a_declaration_that_changes_more_than_its_limitations_is_not_adopted() -> None:
    fixtures = FixtureSet()
    providers, config = await providers_for(fixtures, "primary")
    widened = (
        CapabilityDeclaration(capability="search.query", categories=("general", "images"), limitations=("changed",)),
    )
    fixtures.behaviors["primary"].describe_overrides = {"capabilities": widened}
    await providers.check(0.0, 0.0)
    assert "limitations" not in by_name(await capabilities(providers, config))["web_search"]
    description = providers.description("primary")
    assert description is not None
    assert description.capabilities[0].categories == ("general",)


async def test_service_notes_are_added_to_enabled_tools_and_read_at_each_call() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    statement = ["Tracking parameters are removed."]
    notes = {"web_search": lambda: statement[0]}
    assert by_name(await capabilities(providers, config, notes=notes))["web_search"]["limitations"] == statement
    statement[0] = "Now from another rules file."
    assert by_name(await capabilities(providers, config, notes=notes))["web_search"]["limitations"] == statement
    disabled, config = await providers_for(FixtureSet(), "spare", disabled=("spare",))
    assert "limitations" not in by_name(await capabilities(disabled, config, notes=notes))["web_search"]


async def test_an_empty_service_note_adds_no_limitation() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    entry = by_name(await capabilities(providers, config, notes={"web_search": lambda: ""}))["web_search"]
    assert "limitations" not in entry


async def test_asynchronous_support_is_stated_for_enabled_work_tools() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    entries = by_name(await capabilities(providers, config, asynchronous=frozenset({"web_search"})))
    assert ASYNC_SUPPORTED in entries["web_search"]["limitations"]
    assert ASYNC_SUPPORTED not in entries.get("image_search", {}).get("limitations", [])
    disabled, config = await providers_for(FixtureSet(), "spare", disabled=("spare",))
    entry = by_name(await capabilities(disabled, config, asynchronous=frozenset({"web_search"})))["web_search"]
    assert "limitations" not in entry


async def test_provider_identities_and_health_details_are_never_reported() -> None:
    fixtures = FixtureSet(behaviors={"secret_instance": FixtureBehavior(initialize="fail")})
    providers, config = await providers_for(fixtures, "secret_instance")
    text = json.dumps(await capabilities(providers, config))
    assert "secret_instance" not in text
    assert "fixture" not in text


async def test_unauthorized_tools_are_omitted() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    caller = context(frozenset({"capabilities_get", "web_search"}))
    entries = by_name(await capabilities(providers, config, caller=caller))
    assert set(entries) == {"capabilities_get", "web_search", "web_search.retrieve"}


async def test_tools_outside_the_profile_are_omitted() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    entries = by_name(await capabilities(providers, config, profile="basic"))
    assert "document_read" not in entries
    assert "web_search" in entries
    assert {name for name in entries if "." not in name} <= profile_tools("basic")
    assert {entries[name]["status"] for name in entries if "." in name and name != "web_search.retrieve"} <= {
        "disabled"
    }
    # This deployment does not retrieve over HTTP, whatever the caller's profile.
    assert entries["web_search.retrieve"]["status"] == "unavailable"


async def test_requested_tools_are_reported_in_order_without_revealing_authorization() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    caller = context(frozenset({"capabilities_get", "web_search"}))
    result = await capabilities(
        providers,
        config,
        caller=caller,
        arguments={"tools": ["image_search", "web_search", "no_such_tool", "web_search"]},
    )
    assert [(entry["name"], entry["status"]) for entry in result["capabilities"]] == [
        ("image_search", "disabled"),
        ("web_search", "enabled"),
        ("no_such_tool", "unsupported"),
    ]
    assert set(result["capabilities"][0]) == {"name", "status"}


async def test_credential_profile_name_is_reported() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    result = await capabilities(providers, config, caller=context(profile="search_only"))
    assert result["profile"] == "search_only"


async def test_health_changes_are_reflected() -> None:
    fixtures = FixtureSet()
    providers, config = await providers_for(fixtures, "primary")
    fixtures.behaviors["primary"].health_state = "unavailable"
    await providers.check(0.0, 0.0)
    assert by_name(await capabilities(providers, config))["web_search"]["status"] == "unavailable"


def test_every_handler_needs_declared_requirements() -> None:
    with pytest.raises(ValueError, match="capabilities_get"):
        CapabilitiesHandler(
            registry=REGISTRY,
            providers=None,  # type: ignore[arg-type]
            requirements={},
            profile_name="full",
            profile=profile_tools("full"),
            limits={},
        )


async def browsers_for(
    browsers: dict[str, dict[str, Any]],
    *,
    disabled: tuple[str, ...] = (),
    navigating: bool = False,
    observing: bool = False,
    screenshotting: bool = False,
) -> tuple[ProviderSet, Any]:
    fixtures = FixtureSet()
    browser_implementation = FixtureBrowsers(
        navigating=navigating, observing=observing, screenshotting=screenshotting
    ).implementation()
    registry = ImplementationRegistry([fixtures.implementation(), browser_implementation])
    raw = with_fixture_browsers(fixture_config("primary"), browsers, disabled=disabled)
    config = validate_provider_config(raw, registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver), config


@pytest.mark.gate("F-G16", "R-G06")
async def test_browser_session_limits_are_stated_for_each_eligible_provider() -> None:
    providers, config = await browsers_for(
        {
            "browser_a": fixture_browser_settings(
                max_sessions=16, max_sessions_per_application=8, max_sessions_per_context=4, session_lifetime_ms=600_000
            ),
            "browser_b": fixture_browser_settings(max_sessions=2),
            "browser_c": fixture_browser_settings(max_sessions=5),
        },
        disabled=("browser_c",),
    )
    note = session_limits_note(providers, browser_limits(config))
    assert note() == (
        "depending on the browser provider: "
        "sessions last at most 600000 ms; at most 4 open sessions per context, 8 per application, 16 in all; or "
        "sessions last at most 300000 ms; at most 2 open sessions in all"
    )
    await providers.shutdown()


@pytest.mark.gate("F-G16", "R-G06")
async def test_identical_browser_session_limits_are_stated_once() -> None:
    settings = fixture_browser_settings(max_sessions=6, max_sessions_per_application=3)
    providers, config = await browsers_for({"browser_a": settings, "browser_b": dict(settings)})
    note = session_limits_note(providers, browser_limits(config))
    assert note() == "sessions last at most 300000 ms; at most 3 open sessions per application, 6 in all"
    await providers.shutdown()


@pytest.mark.gate("F-G16", "R-G24")
async def test_advertised_leaves_out_only_tools_no_enabled_provider_declares() -> None:
    fixtures = FixtureSet(behaviors={"primary": FixtureBehavior(initial_state="unavailable")})
    providers, config = await providers_for(fixtures, "primary")
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements={
            "capabilities_get": (),
            "web_search": ("search.query",),
            "image_search": ("search.query#images",),
        },
        profile_name="full",
        profile=profile_tools("full"),
        limits=public_limits(config),
    )
    reported = await capabilities(providers, config, implemented=("web_search",))
    assert by_name(reported)["web_search"]["status"] == "unavailable"
    assert handler.advertised("capabilities_get")
    assert handler.advertised("web_search")
    assert not handler.advertised("image_search")
    assert not handler.advertised("web_open")


@pytest.mark.gate("F-G16", "R-G24")
@pytest.mark.parametrize("navigating", [False, True])
async def test_browser_navigate_is_advertised_only_with_a_navigating_provider(navigating: bool) -> None:
    providers, config = await browsers_for({"browser_a": fixture_browser_settings()}, navigating=navigating)
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements=TOOL_REQUIREMENTS,
        profile_name="full",
        profile=profile_tools("full"),
        limits=public_limits(config),
    )
    assert handler.advertised("browser_session_create")
    assert handler.advertised("browser_navigate") is navigating
    await providers.shutdown()


@pytest.mark.gate("F-G16", "R-G06", "R-G24")
@pytest.mark.parametrize("observing", [False, True])
async def test_browser_observe_is_advertised_only_with_an_observing_provider(observing: bool) -> None:
    providers, config = await browsers_for(
        {"browser_a": fixture_browser_settings()}, navigating=True, observing=observing
    )
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements=TOOL_REQUIREMENTS,
        profile_name="full",
        profile=profile_tools("full"),
        limits=public_limits(config),
    )
    assert handler.advertised("browser_navigate")
    assert handler.advertised("browser_observe") is observing
    await providers.shutdown()


@pytest.mark.gate("F-G16", "R-G09", "R-G24")
@pytest.mark.parametrize("screenshotting", [False, True])
async def test_browser_screenshot_is_advertised_only_with_a_screenshotting_provider(screenshotting: bool) -> None:
    providers, config = await browsers_for(
        {"browser_a": fixture_browser_settings()}, navigating=True, screenshotting=screenshotting
    )
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements=TOOL_REQUIREMENTS,
        profile_name="full",
        profile=profile_tools("full"),
        limits=public_limits(config),
    )
    assert handler.advertised("browser_screenshot") is screenshotting
    await providers.shutdown()


@pytest.mark.gate("F-G16", "R-G06")
def test_the_observation_note_states_its_bounds() -> None:
    assert observation_note() == (
        "Observation returns at most 200 headings, links and elements each and max_chars characters of text "
        "(default 16000); names and texts are cut to 512 characters and longer URLs are dropped; open shadow roots "
        "are read as part of the page, and up to 16 rendered child frames are returned in frames, sharing those "
        "bounds after the page; dom and screenshot are published as artifacts of one browser capture, each frame's "
        "dom as its own, the screenshot full page and clipped to the browser's limits; continuation is not "
        "supported."
    )


async def test_capabilities_report_browser_authenticate_for_the_caller() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    holder = context(EVERYTHING | {"browser_authenticate"})
    entries = by_name(await capabilities(providers, config, caller=holder))
    assert entries["browser.authenticate"] == {"name": "browser.authenticate", "status": "enabled"}
    entries = by_name(await capabilities(providers, config))
    assert entries["browser.authenticate"] == {"name": "browser.authenticate", "status": "disabled"}


async def test_browser_authenticate_is_reported_only_beside_browser_interact() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    caller = context(frozenset(SEARCH_TOOLS) | {"capabilities_get", "browser_authenticate"})
    entries = by_name(await capabilities(providers, config, caller=caller))
    assert "browser.authenticate" not in entries


async def test_the_advanced_profile_reports_browser_authenticate_enabled() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    holder = context(EVERYTHING | {"browser_authenticate"})
    entries = by_name(await capabilities(providers, config, caller=holder, profile="advanced"))
    assert entries["browser.authenticate"]["status"] == "enabled"


async def test_browser_authenticate_can_be_requested_by_name() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    holder = context(EVERYTHING | {"browser_authenticate"})
    arguments = {"tools": ["browser.authenticate"]}
    entries = by_name(await capabilities(providers, config, caller=holder, arguments=arguments))
    assert entries == {"browser.authenticate": {"name": "browser.authenticate", "status": "enabled"}}


async def test_intelligence_capability_follows_the_permission() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    holder = context(EVERYTHING | {"intelligence"})
    entries = by_name(await capabilities(providers, config, caller=holder))
    assert entries["intelligence"] == {"name": "intelligence", "status": "enabled"}
    entries = by_name(await capabilities(providers, config))
    assert entries["intelligence"] == {"name": "intelligence", "status": "disabled"}
    entries = by_name(await capabilities(providers, config, caller=holder, profile="technical"))
    assert "intelligence" not in entries or entries["intelligence"]["status"] == "disabled"


async def test_intelligence_is_reported_only_beside_a_tool_that_uses_it() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    caller = context(frozenset(SEARCH_TOOLS) | {"capabilities_get", "intelligence"})
    entries = by_name(await capabilities(providers, config, caller=caller))
    assert "intelligence" not in entries
    arguments = {"tools": ["intelligence"]}
    holder = context(EVERYTHING | {"intelligence"})
    entries = by_name(await capabilities(providers, config, caller=holder, arguments=arguments))
    assert entries == {"intelligence": {"name": "intelligence", "status": "enabled"}}


def retrieval_with(**changes: Any) -> RetrievalSettings:
    return dataclasses.replace(RetrievalSettings(), **changes)


async def test_limits_report_max_batch_items() -> None:
    providers, _ = await providers_for(FixtureSet(), "primary")
    data = fixture_config("primary")
    data["retrieval"] = {"max_batch_urls": 4}
    registry = ImplementationRegistry([FixtureSet().implementation()])
    config = validate_provider_config(data, registry.specs())
    result = await capabilities(providers, config)
    assert result["limits"]["max_batch_items"] == 4


WEB_OPEN_TOOLS = (*SEARCH_TOOLS, "web_open")
RETRIEVAL_ENTRIES = ("browser.render", "browser.challenge", "web_open.auto_render")


async def rendering(
    caller: InvocationContext,
    *,
    retrieval: RetrievalSettings | None = None,
    profile: str = "advanced",
    implemented: tuple[str, ...] = WEB_OPEN_TOOLS,
    with_browser: bool = True,
    arguments: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Capabilities as one caller sees them, with or without a browser provider."""
    if with_browser:
        providers, config = await browsers_for({"browser_a": fixture_browser_settings()})
    else:
        providers, config = await providers_for(FixtureSet(), "primary")
    try:
        result = await capabilities(
            providers,
            config,
            caller=caller,
            profile=profile,
            implemented=implemented,
            retrieval=retrieval,
            arguments=arguments,
        )
    finally:
        await providers.shutdown()
    return by_name(result)


def statuses(entries: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {name: entries[name]["status"] for name in RETRIEVAL_ENTRIES}


async def test_capabilities_report_render_challenge_and_auto_render() -> None:
    basic = context(frozenset({"web_open", "capabilities_get"}))
    entries = await rendering(basic, profile="basic")
    assert statuses(entries) == dict.fromkeys(RETRIEVAL_ENTRIES, "disabled")
    holder = context(EVERYTHING | {RENDER_PERMISSION, CHALLENGE_PERMISSION})
    passive = retrieval_with(challenges="allow_passive")
    entries = await rendering(holder, retrieval=passive)
    assert statuses(entries) == dict.fromkeys(RETRIEVAL_ENTRIES, "enabled")
    assert entries["browser.render"] == {"name": "browser.render", "status": "enabled"}


async def test_browser_challenge_is_disabled_while_the_operator_policy_refuses_challenges() -> None:
    holder = context(EVERYTHING | {RENDER_PERMISSION, CHALLENGE_PERMISSION})
    entries = await rendering(holder)
    assert entries["browser.challenge"]["status"] == "disabled"
    assert entries["browser.render"]["status"] == "enabled"


async def test_auto_render_needs_the_setting_and_render_for_the_caller() -> None:
    holder = context(EVERYTHING | {RENDER_PERMISSION})
    entries = await rendering(holder, retrieval=retrieval_with(auto_render=False))
    assert entries["web_open.auto_render"]["status"] == "disabled"
    assert entries["browser.render"]["status"] == "enabled"
    entries = await rendering(context(EVERYTHING))
    assert entries["web_open.auto_render"]["status"] == "disabled"


async def test_render_entries_can_be_requested_by_name() -> None:
    holder = context(EVERYTHING | {RENDER_PERMISSION})
    entries = await rendering(holder, arguments={"tools": ["browser.render"]})
    assert entries == {"browser.render": {"name": "browser.render", "status": "enabled"}}


async def test_render_entries_are_disabled_while_web_open_is_not_implemented() -> None:
    holder = context(EVERYTHING | {RENDER_PERMISSION, CHALLENGE_PERMISSION})
    passive = retrieval_with(challenges="allow_passive")
    entries = await rendering(holder, retrieval=passive, implemented=SEARCH_TOOLS)
    assert entries["web_open"]["status"] == "unsupported"
    assert statuses(entries) == dict.fromkeys(RETRIEVAL_ENTRIES, "disabled")


async def test_render_entries_are_disabled_without_an_eligible_browser_provider() -> None:
    holder = context(EVERYTHING | {RENDER_PERMISSION, CHALLENGE_PERMISSION})
    passive = retrieval_with(challenges="allow_passive")
    entries = await rendering(holder, retrieval=passive, with_browser=False)
    assert entries["web_open"]["status"] == "enabled"
    assert statuses(entries) == dict.fromkeys(RETRIEVAL_ENTRIES, "disabled")


async def test_render_entries_requested_by_name_are_disabled_for_a_caller_without_web_open() -> None:
    holder = context((EVERYTHING - {"web_open"}) | {RENDER_PERMISSION, CHALLENGE_PERMISSION})
    passive = retrieval_with(challenges="allow_passive")
    entries = await rendering(holder, retrieval=passive, arguments={"tools": list(RETRIEVAL_ENTRIES)})
    assert statuses(entries) == dict.fromkeys(RETRIEVAL_ENTRIES, "disabled")


async def test_render_entries_enabled_once_web_open_is_registered() -> None:
    """The deployment's own requirements advertise web_open with a direct HTTP provider, and with it rendering."""

    async def unused(request: Any, provider_context: Any) -> Any:
        raise AssertionError("capability discovery retrieves nothing")

    retrieval = Implementation(
        implementation_id=FIXTURE_RETRIEVAL_IMPLEMENTATION,
        family="retrieval",
        factory=lambda settings: FixtureRetrievalProvider(settings.provider_id, unused),
        manifest=FIXTURE_RETRIEVAL_MANIFEST,
    )
    fixtures = FixtureSet()
    registry = ImplementationRegistry([fixtures.implementation(), FixtureBrowsers().implementation(), retrieval])
    raw = with_fixture_browsers(fixture_config("primary"), {"browser_a": fixture_browser_settings()})
    raw["providers"]["direct"] = {
        "family": "retrieval",
        "implementation": FIXTURE_RETRIEVAL_IMPLEMENTATION,
        "enabled": True,
        "network_scope": "public_web",
        "disclosure_scope": "search_queries",
        "limits": {},
    }
    raw["routing"]["retrieval"] = ["direct"]
    config = validate_provider_config(raw, registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    try:
        handler = CapabilitiesHandler(
            registry=REGISTRY,
            providers=providers,
            requirements=TOOL_REQUIREMENTS,
            profile_name="full",
            profile=profile_tools("full"),
            limits=public_limits(config),
            retrieval=retrieval_with(challenges="allow_passive"),
        )
        holder = context(EVERYTHING | {RENDER_PERMISSION, CHALLENGE_PERMISSION})
        outcome = await handler(Invocation(request_id="req_1", tool="capabilities_get", arguments={}, context=holder))
    finally:
        await providers.shutdown()
    assert outcome.result is not None
    entries = by_name(dict(outcome.result))
    assert handler.advertised("web_open")
    assert entries["web_open"]["status"] == "enabled"
    assert statuses(entries) == dict.fromkeys(RETRIEVAL_ENTRIES, "enabled")


async def test_web_open_cache_follows_the_operator_setting() -> None:
    caller = context(EVERYTHING)
    assert (await rendering(caller))["web_open.cache"] == {"name": "web_open.cache", "status": "enabled"}
    off = await rendering(caller, retrieval=retrieval_with(cache_max_entries=0))
    assert off["web_open.cache"]["status"] == "disabled"
    unimplemented = await rendering(caller, implemented=SEARCH_TOOLS)
    assert unimplemented["web_open.cache"]["status"] == "disabled"
    named = await rendering(caller, arguments={"tools": ["web_open.cache"]})
    assert named == {"web_open.cache": {"name": "web_open.cache", "status": "enabled"}}


async def test_web_open_cache_is_not_listed_without_web_open() -> None:
    caller = context(frozenset({"capabilities_get", "web_search"}))
    assert "web_open.cache" not in await rendering(caller)


async def test_web_search_retrieve_follows_web_open() -> None:
    both = context(EVERYTHING)
    assert (await rendering(both))["web_search.retrieve"] == {"name": "web_search.retrieve", "status": "enabled"}
    search_only = context(frozenset({"capabilities_get", "web_search"}))
    assert (await rendering(search_only))["web_search.retrieve"]["status"] == "disabled"
    unimplemented = await rendering(both, implemented=SEARCH_TOOLS)
    assert unimplemented["web_search.retrieve"]["status"] == "unavailable"
    named = await rendering(both, arguments={"tools": ["web_search.retrieve"]})
    assert named == {"web_search.retrieve": {"name": "web_search.retrieve", "status": "enabled"}}


async def test_web_search_retrieve_is_disabled_without_artifact_get() -> None:
    caller = context(EVERYTHING - {"artifact_get"})
    assert (await rendering(caller))["web_search.retrieve"]["status"] == "disabled"


async def test_web_search_retrieve_is_not_listed_without_web_search() -> None:
    caller = context(frozenset({"capabilities_get", "web_open"}))
    assert "web_search.retrieve" not in await rendering(caller)


class _Retrieving:
    """A provider set whose direct HTTP provider is declared but not yet serving."""

    def __init__(self, declared: tuple[str, ...]) -> None:
        self._declared = declared

    def declaring(self, family: str, capability: str) -> tuple[str, ...]:
        return self._declared if (family, capability) == ("retrieval", "retrieval.http") else ()

    def eligible(self, family: str, capability: str) -> tuple[str, ...]:
        return ()


def test_search_retrieves_whenever_direct_http_is_declared() -> None:
    # A provider not ready at startup still answers per item later, so capabilities_get and web_search agree.
    web_open = object()
    assert search_retriever(_Retrieving(("direct",)), web_open) is web_open  # type: ignore[arg-type]
    assert search_retriever(_Retrieving(()), web_open) is None  # type: ignore[arg-type]


INSPECTION_TOOLS = ("web_read", "web_find", "web_links")


def test_the_web_inspection_tools_need_content_read() -> None:
    assert {tool: TOOL_REQUIREMENTS[tool] for tool in INSPECTION_TOOLS} == dict.fromkeys(
        INSPECTION_TOOLS, ("content.read",)
    )


async def test_inspection_tools_are_not_advertised_without_a_content_provider() -> None:
    providers, config = await providers_for(FixtureSet(), "primary")
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements=TOOL_REQUIREMENTS,
        profile_name="full",
        profile=profile_tools("full"),
        limits=public_limits(config),
    )
    assert handler.advertised("web_search")
    assert [tool for tool in INSPECTION_TOOLS if handler.advertised(tool)] == []
    await providers.shutdown()


TEXT_FORMATS = ["html", "xhtml", "text", "markdown", "json", "xml", "csv", "tsv"]
DOCUMENT_TOOLS = ("document_open", "document_inspect", "document_read", "document_find", "document_tables")


async def native_capabilities(
    monkeypatch: pytest.MonkeyPatch,
    *,
    pdf: bool,
    caller: InvocationContext | None = None,
    upload_problem: Any = None,
    tools: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """``capabilities_get`` over the built-in native text processor, and the PDF processor with ``pdf``."""
    from document_support import providers as document_providers

    from grenslan.extraction import families
    from grenslan.extraction import provider as native_text

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", confined)
    monkeypatch.setattr(families, "confinement_problem", confined)
    providers = await document_providers(pdf=pdf)
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements=TOOL_REQUIREMENTS,
        profile_name="full",
        profile=profile_tools("full"),
        limits={},
        upload_problem=upload_problem if upload_problem is not None else lambda: None,
    )
    arguments = {} if tools is None else {"tools": tools}
    invocation = Invocation(
        request_id="req_1", tool="capabilities_get", arguments=arguments, context=caller or context(), principal="p"
    )
    outcome = await handler(invocation)
    assert outcome.result is not None
    return by_name(dict(outcome.result))


@pytest.mark.gate("D-G02")
async def test_document_tools_are_enabled_with_native_text(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = await native_capabilities(monkeypatch, pdf=False)
    for tool in DOCUMENT_TOOLS:
        assert entries[tool]["status"] == "enabled", tool
    assert entries["document_open"]["formats"] == TEXT_FORMATS
    assert entries["document_inspect"]["formats"] == TEXT_FORMATS
    assert entries["document_read"]["formats"] == TEXT_FORMATS
    assert entries["document_find"]["formats"] == TEXT_FORMATS
    assert entries["document_tables"]["formats"] == ["html", "xhtml", "markdown", "csv", "tsv"]
    assert entries["document_render"]["status"] == entries["document_media"]["status"] == "disabled"
    with_pdf = await native_capabilities(monkeypatch, pdf=True)
    assert set(with_pdf["document_inspect"]["formats"]) == {*TEXT_FORMATS, "pdf"}
    assert set(with_pdf["document_open"]["formats"]) == {*TEXT_FORMATS, "pdf"}
    for name in ("document_read", "document_find", "document_tables"):
        assert "pdf" in with_pdf[name]["formats"]
    for name in ("document_render", "document_media"):
        assert with_pdf[name]["status"] == "enabled"
        assert with_pdf[name]["formats"] == ["pdf"]


@pytest.mark.gate("D-G02")
def test_implemented_tools() -> None:
    assert len(TOOL_REQUIREMENTS) == 33
    assert set(DOCUMENT_TOOLS) <= set(TOOL_REQUIREMENTS)
    assert set(IMAGE_TOOLS) <= set(TOOL_REQUIREMENTS)


IMAGE_TOOLS = ("image_open", "image_inspect", "image_transform", "image_ocr")
IMAGE_FORMATS = ["png", "jpeg", "webp", "tiff", "gif", "svg"]


async def image_capabilities(
    monkeypatch: pytest.MonkeyPatch, *, image: bool, ocr: bool, problem: str | None = None
) -> dict[str, dict[str, Any]]:
    """``capabilities_get`` over native text and the PDF processor, with ``image`` the image processor and with
    ``ocr`` the Tesseract OCR processor; ``problem`` is why the PDF and image processors' workers cannot be
    confined, so those instances cannot serve."""
    from document_support import provider_data, started

    from grenslan.extraction import families, ocr_provider
    from grenslan.extraction import provider as native_text
    from grenslan.server.runner import TOOL_FORMATS, TOOL_NOTES

    async def confined(*args: object) -> None:
        return None

    async def unconfinable(*args: object) -> str | None:
        return problem

    for module in (native_text, families, ocr_provider):
        monkeypatch.setattr(module, "confinement_problem", confined)
    monkeypatch.setattr(families, "confinement_problem", unconfinable)
    data = provider_data(pdf=True)
    if image:
        data["providers"]["image"] = {"family": "content", "implementation": "image", "enabled": True, "limits": {}}
        data["routing"]["content"] = [*data["routing"]["content"], "image"]
    if ocr:
        data["providers"]["reader"] = {
            "family": "ocr",
            "implementation": "tesseract",
            "enabled": True,
            "limits": {},
            "ocr": {"model_assisted": False, "languages": ["eng"]},
        }
        data["routing"]["ocr"] = ["reader"]
    providers = await started(data)
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providers,
        requirements=TOOL_REQUIREMENTS,
        profile_name="full",
        profile=profile_tools("full"),
        limits={},
        notes=TOOL_NOTES,
        formats=TOOL_FORMATS,
    )
    invocation = Invocation(request_id="req_1", tool="capabilities_get", arguments={}, context=context(), principal="p")
    outcome = await handler(invocation)
    assert outcome.result is not None
    await providers.shutdown()
    return by_name(dict(outcome.result))


async def test_image_tools_are_enabled_with_an_image_processor(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = await image_capabilities(monkeypatch, image=True, ocr=False)
    for tool in ("image_open", "image_inspect", "image_transform"):
        assert entries[tool]["status"] == "enabled", tool
        assert entries[tool]["formats"] == IMAGE_FORMATS, tool
        assert any("without its stylesheets" in item for item in entries[tool]["limitations"]), tool
    assert entries["image_ocr"]["status"] == "disabled"
    assert not any("a model's reading" in item for item in entries["image_inspect"]["limitations"])
    assert any("one frame at a time" in item for item in entries["image_transform"]["limitations"])
    with_ocr = await image_capabilities(monkeypatch, image=True, ocr=True)
    assert with_ocr["image_ocr"]["status"] == "enabled"
    assert with_ocr["image_ocr"]["formats"] == IMAGE_FORMATS


async def test_image_tools_need_an_image_processor_not_a_pdf_one(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = await image_capabilities(monkeypatch, image=False, ocr=True)
    for tool in IMAGE_TOOLS:
        assert entries[tool]["status"] == "disabled", tool
    assert entries["document_read"]["status"] == "enabled"
    assert "svg" not in entries["document_read"]["formats"]


async def test_capabilities_report_upload_for_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    holder = context(EVERYTHING | {"upload"})
    entries = await native_capabilities(monkeypatch, pdf=False, caller=holder)
    assert entries["upload"] == {"name": "upload", "status": "enabled"}
    entries = await native_capabilities(monkeypatch, pdf=False)
    assert entries["upload"] == {"name": "upload", "status": "disabled"}
    unconfined = await native_capabilities(
        monkeypatch, pdf=False, caller=holder, upload_problem=lambda: "the worker cannot be confined"
    )
    assert unconfined["upload"]["status"] == "unavailable"
    assert "the worker cannot be confined" not in str(unconfined["upload"])
    named = await native_capabilities(monkeypatch, pdf=False, caller=holder, tools=["upload"])
    assert named == {"upload": {"name": "upload", "status": "enabled"}}
    searcher = context(frozenset({"capabilities_get", "web_search", "upload"}))
    assert "upload" not in await native_capabilities(monkeypatch, pdf=False, caller=searcher)


async def test_web_tools_do_not_advertise_svg(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = await image_capabilities(monkeypatch, image=True, ocr=False)
    for tool in ("web_read", "web_find", "web_links"):
        assert "svg" not in entries[tool]["formats"], tool
        assert not any("SVG" in item for item in entries[tool]["limitations"]), tool


async def test_image_limitations_go_with_the_capability_they_describe(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = await image_capabilities(monkeypatch, image=True, ocr=False)
    for tool in ("document_inspect", "image_inspect", "image_open"):
        assert not any("Transformed images" in item for item in entries[tool]["limitations"]), tool
    assert any("Transformed images" in item for item in entries["image_transform"]["limitations"])
    assert not any("reported from what its headers say" in item for item in entries["image_transform"]["limitations"])


VERIFICATION_MODES = (
    "source_verify.fresh",
    "source_verify.compare",
    "source_verify.integrity",
    "quotation_verify.normalized",
)


@pytest.mark.gate("A-G04")
async def test_verification_modes_are_reported() -> None:
    implemented = (*WEB_OPEN_TOOLS, "source_verify", "quotation_verify")
    everything = await rendering(context(EVERYTHING), implemented=implemented)
    assert {name: everything[name]["status"] for name in VERIFICATION_MODES} == dict.fromkeys(
        VERIFICATION_MODES, "enabled"
    )
    unreceived = await rendering(
        context(frozenset({"capabilities_get", "source_verify", "web_open"})), implemented=implemented
    )
    assert {name: unreceived[name]["status"] for name in VERIFICATION_MODES[:3]} == dict.fromkeys(
        VERIFICATION_MODES[:3], "disabled"
    )
    assert "quotation_verify.normalized" not in unreceived
    without_open = await rendering(context(EVERYTHING), implemented=("source_verify", "quotation_verify"))
    assert without_open["source_verify.fresh"]["status"] == "unavailable"
    assert without_open["source_verify.integrity"]["status"] == "enabled"
    hidden = await rendering(context(frozenset({"capabilities_get"})), implemented=implemented)
    assert not set(VERIFICATION_MODES) & set(hidden)
    named = await rendering(
        context(frozenset({"capabilities_get"})), implemented=implemented, arguments={"tools": ["source_verify.fresh"]}
    )
    assert named == {"source_verify.fresh": {"name": "source_verify.fresh", "status": "disabled"}}


@pytest.mark.gate("I-G02")
async def test_document_and_image_tools_are_unavailable_while_their_processor_cannot_serve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configured PDF and image processors whose workers cannot be confined make the tools only they serve
    ``unavailable``, unlike ``disabled`` where none is configured; tools native text still serves stay enabled
    (T-386)."""
    failed = await image_capabilities(monkeypatch, image=True, ocr=False, problem="the private root failed")
    for tool in ("document_render", "document_media", "image_open", "image_inspect", "image_transform"):
        assert failed[tool]["status"] == "unavailable", (tool, failed[tool])
    assert failed["image_ocr"]["status"] == "disabled"
    assert failed["document_read"]["status"] == "enabled"
