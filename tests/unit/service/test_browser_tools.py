"""The public browser session tools, through the dispatcher and the canonical output schemas (R-G06, R-G11)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
from browser_session_support import (
    OBSERVED_AT,
    PAGE_STATE,
    PROVIDER,
    FakeBrowser,
    browser_config,
    browser_settings,
    default_observation,
    registry,
    validated,
)

from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.service.browser_sessions import BrowserSessionStore, browser_limits
from grenslan.service.browser_tools import (
    BrowserNavigateHandler,
    BrowserObserveHandler,
    BrowserSessionCloseHandler,
    BrowserSessionCreateHandler,
)
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchKind, ToolDispatcher
from grenslan.service.profiles import profile_tools

from config_fixtures import connected_config

CONTEXT = InvocationContext(
    application_id="app",
    user_id="user",
    agent_id="agent",
    instance_id="i-1",
    permissions=frozenset({"browser_session_create", "browser_session_close", "browser_navigate", "browser_observe"}),
)


class Setup:
    def __init__(self, fake: FakeBrowser, dispatcher: ToolDispatcher) -> None:
        self.fake = fake
        self.dispatcher = dispatcher

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self.dispatcher.invoke(tool, arguments, CONTEXT)
        assert result.envelope is not None
        errors = ToolRegistry.load().output_errors(tool, result.envelope)
        assert errors == []
        return result.envelope


async def build(
    settings: dict[str, Any] | None = None,
    *,
    with_mobile: bool = False,
    disable: bool = False,
    ready: bool = True,
    more: dict[str, str] | None = None,
) -> Any:
    """``more`` adds browser instances after the first, by ID and network scope."""
    fake = FakeBrowser()
    if not ready:
        fake.state = "unavailable"
    browsers = {PROVIDER: settings or browser_settings()}
    browsers.update({provider_id: browser_settings() for provider_id in more or {}})
    raw = browser_config(browsers, disabled=(PROVIDER,) if disable else ())
    for provider_id, scope in (more or {}).items():
        raw["providers"][provider_id]["network_scope"] = scope
    if with_mobile:
        raw["browser_profiles"]["mobile"] = {"engine": "chromium", "viewport": {"width": 390, "height": 844}}
    config = validated(raw, fake)
    providers = await ProviderSet.start(config, registry(fake), resolver=system_resolver)
    store = BrowserSessionStore(providers, browser_limits(config))
    dispatcher = ToolDispatcher(
        ToolRegistry.load(),
        handlers={
            "browser_session_create": BrowserSessionCreateHandler(store, providers, config),
            "browser_session_close": BrowserSessionCloseHandler(store),
            "browser_navigate": BrowserNavigateHandler(store, config),
            "browser_observe": BrowserObserveHandler(store, config.data["limits"]),
        },
        policy=type("Allow", (), {"permits": lambda self, context, tool: True})(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.5,
        admission=None,
        max_wait_seconds=5.0,
    )
    return providers, Setup(fake, dispatcher)


@pytest.fixture
async def tools() -> AsyncIterator[Setup]:
    providers, setup = await build()
    try:
        yield setup
    finally:
        await providers.shutdown()


@pytest.fixture
async def two_profiles() -> AsyncIterator[Setup]:
    settings = browser_settings(allowed_profiles=["desktop", "mobile"])
    providers, setup = await build(settings, with_mobile=True)
    try:
        yield setup
    finally:
        await providers.shutdown()


def issue_codes(envelope: dict[str, Any]) -> list[str]:
    return [issue["code"] for issue in envelope.get("issues", [])]


async def test_create_returns_the_canonical_session_shape(tools: Setup) -> None:
    envelope = await tools.call("browser_session_create", {})
    assert envelope["status"] == "completed"
    session = envelope["result"]["session"]
    assert session["state"] == "open"
    assert session["identity_profile"] == "desktop"
    assert session["expires_at"].endswith("Z")
    assert session["browser_session_id"].startswith("bs_")
    assert tools.fake.handles[0] not in str(envelope)
    assert PROVIDER not in str(envelope)


async def test_credential_ref_is_refused_as_unsupported_before_any_session_starts(tools: Setup) -> None:
    envelope = await tools.call("browser_session_create", {"credential_ref": "cred", "browser_provider": "nope"})
    assert envelope["status"] == "failed"
    assert issue_codes(envelope) == ["unsupported_capability"]
    assert tools.fake.created == []


async def test_identity_profile_outside_allowed_profiles_is_invalid_request(two_profiles: Setup) -> None:
    envelope = await two_profiles.call("browser_session_create", {"identity_profile": "tablet"})
    assert envelope["status"] == "failed"
    assert issue_codes(envelope) == ["invalid_request"]
    assert two_profiles.fake.created == []


async def test_identity_profile_defined_but_not_allowed_for_the_provider_is_invalid_request() -> None:
    providers, setup = await build(with_mobile=True)
    try:
        envelope = await setup.call("browser_session_create", {"identity_profile": "mobile"})
        assert envelope["status"] == "failed"
        assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
            ("invalid_request", "the identity profile is not allowed for this browser provider")
        ]
        assert setup.fake.created == []
    finally:
        await providers.shutdown()


async def test_matching_viewport_is_accepted(tools: Setup) -> None:
    envelope = await tools.call("browser_session_create", {"viewport": {"width": 1280, "height": 800}})
    assert envelope["status"] == "completed"


async def test_other_viewport_is_refused_as_unsupported_capability(tools: Setup) -> None:
    envelope = await tools.call("browser_session_create", {"viewport": {"width": 800, "height": 600}})
    assert envelope["status"] == "failed"
    assert issue_codes(envelope) == ["unsupported_capability"]
    assert tools.fake.created == []


async def test_randomized_selection_uses_every_allowed_profile() -> None:
    settings = browser_settings(allowed_profiles=["desktop", "mobile"], profile_selection="randomized")
    providers, setup = await build(settings, with_mobile=True)
    seen: set[str] = set()
    try:
        # Each create picks either profile with probability 1/2, so missing one in 64 tries has odds of 2**-63.
        for _ in range(64):
            created = await setup.call("browser_session_create", {})
            session = created["result"]["session"]
            seen.add(session["identity_profile"])
            await setup.call("browser_session_close", {"browser_session_id": session["browser_session_id"]})
            if seen == {"desktop", "mobile"}:
                break
        assert seen == {"desktop", "mobile"}
    finally:
        await providers.shutdown()


async def test_randomized_selection_picks_from_allowed_profiles_once() -> None:
    settings = browser_settings(allowed_profiles=["desktop", "mobile"], profile_selection="randomized")
    providers, setup = await build(settings, with_mobile=True)
    try:
        envelope = await setup.call("browser_session_create", {})
        assert envelope["status"] == "completed"
        assert len(setup.fake.created) == 1
        chosen = setup.fake.created[0][0].profile.profile_id
        assert chosen in {"desktop", "mobile"}
        assert envelope["result"]["session"]["identity_profile"] == chosen
    finally:
        await providers.shutdown()


async def test_requested_lifetime_is_passed_and_capped_by_the_store(tools: Setup) -> None:
    await tools.call("browser_session_create", {"lifetime_ms": 60_000})
    await tools.call("browser_session_create", {"lifetime_ms": 99_999_999})
    assert [request.lifetime_ms for request, _ in tools.fake.created] == [60_000, 300_000]


async def test_unknown_browser_provider_is_invalid_request_without_naming_instances(tools: Setup) -> None:
    envelope = await tools.call("browser_session_create", {"browser_provider": "missing"})
    assert envelope["status"] == "failed"
    assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
        ("invalid_request", "the browser provider is not available")
    ]
    assert tools.fake.created == []


@pytest.mark.parametrize("case", ["disabled", "not_ready"])
async def test_named_browser_provider_that_is_not_eligible_is_invalid_request(case: str) -> None:
    providers, setup = await build(disable=case == "disabled", ready=case != "not_ready")
    try:
        envelope = await setup.call("browser_session_create", {"browser_provider": PROVIDER})
        assert envelope["status"] == "failed"
        assert [(i["code"], i["message"], i["retryable"]) for i in envelope["issues"]] == [
            ("invalid_request", "the browser provider is not available", False)
        ]
        assert setup.fake.created == []
    finally:
        await providers.shutdown()


async def test_named_browser_provider_is_used(tools: Setup) -> None:
    envelope = await tools.call("browser_session_create", {"browser_provider": PROVIDER})
    assert envelope["status"] == "completed"


async def test_close_of_an_interrupted_session_is_completed_with_an_interrupted_issue(tools: Setup) -> None:
    created = await tools.call("browser_session_create", {})
    session_id = created["result"]["session"]["browser_session_id"]
    tools.fake.lost.add(tools.fake.handles[0])
    closed = await tools.call("browser_session_close", {"browser_session_id": session_id})
    assert closed["status"] == "completed"
    assert closed["result"]["session"]["state"] == "closed"
    assert issue_codes(closed) == ["interrupted"]


async def test_close_of_an_unknown_session_is_not_found(tools: Setup) -> None:
    envelope = await tools.call("browser_session_close", {"browser_session_id": "bs_unknown"})
    assert envelope["status"] == "failed"
    assert issue_codes(envelope) == ["not_found"]


async def test_no_browser_provider_is_provider_unavailable() -> None:
    providers, setup = await build(disable=True)
    try:
        envelope = await setup.call("browser_session_create", {})
        assert envelope["status"] == "failed"
        assert issue_codes(envelope) == ["provider_unavailable"]
    finally:
        await providers.shutdown()


# browser_navigate


async def open_session(setup: Setup) -> str:
    created = await setup.call("browser_session_create", {})
    return str(created["result"]["session"]["browser_session_id"])


async def test_navigate_returns_the_canonical_page_shape(tools: Setup) -> None:
    session_id = await open_session(tools)
    envelope = await tools.call("browser_navigate", {"browser_session_id": session_id, "url": "https://example.com/a"})
    assert envelope["status"] == "completed"
    page = envelope["result"]["page"]
    assert page["browser_session_id"] == session_id
    assert page["url"] == "https://example.com/a"
    assert page["title"] == "Fixture page"
    assert page["observed_at"] == OBSERVED_AT.replace("Z", ".000Z")
    assert page["complete"] is True
    assert page["page_state_id"].startswith("ps_")
    assert page["page_state_id"] != PAGE_STATE
    assert "capture" not in page
    assert tools.fake.handles[0] not in str(envelope)


async def test_the_page_result_omits_an_empty_title(tools: Setup) -> None:
    tools.fake.page_title = None
    session_id = await open_session(tools)
    envelope = await tools.call("browser_navigate", {"browser_session_id": session_id, "url": "https://example.com/"})
    assert envelope["status"] == "completed"
    assert "title" not in envelope["result"]["page"]


async def test_wait_until_defaults_to_load(tools: Setup) -> None:
    session_id = await open_session(tools)
    await tools.call("browser_navigate", {"browser_session_id": session_id, "url": "https://example.com/"})
    await tools.call(
        "browser_navigate",
        {"browser_session_id": session_id, "url": "https://example.com/", "wait_until": "selector", "selector": "#a"},
    )
    assert [(request.wait_until, request.selector) for request, _ in tools.fake.navigations] == [
        ("load", None),
        ("selector", "#a"),
    ]


@pytest.mark.parametrize("wait_until", [None, "load", "dom_ready"])
async def test_a_selector_without_selector_readiness_is_invalid(tools: Setup, wait_until: str | None) -> None:
    session_id = await open_session(tools)
    arguments: dict[str, Any] = {"browser_session_id": session_id, "url": "https://example.com/", "selector": "#a"}
    if wait_until is not None:
        arguments["wait_until"] = wait_until
    envelope = await tools.call("browser_navigate", arguments)
    assert envelope["status"] == "failed"
    assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
        ("invalid_request", "a selector applies only with wait_until selector")
    ]
    assert tools.fake.navigations == []


async def test_a_selector_over_1024_characters_is_invalid(tools: Setup) -> None:
    session_id = await open_session(tools)

    def arguments(selector: str) -> dict[str, Any]:
        return {
            "browser_session_id": session_id,
            "url": "https://example.com/",
            "wait_until": "selector",
            "selector": selector,
        }

    accepted = await tools.call("browser_navigate", arguments("a" * 1024))
    assert accepted["status"] == "completed"
    refused = await tools.call("browser_navigate", arguments("a" * 1025))
    assert refused["status"] == "failed"
    assert [(i["code"], i["message"]) for i in refused["issues"]] == [
        ("invalid_request", "the selector is longer than 1024 characters")
    ]
    assert len(tools.fake.navigations) == 1


@pytest.mark.parametrize("url", ["https://example.com:8443/", "https://127.0.0.1/", "https://[::ffff:127.0.0.1]/"])
async def test_a_url_outside_the_network_scope_is_refused_before_the_browser(tools: Setup, url: str) -> None:
    session_id = await open_session(tools)
    envelope = await tools.call("browser_navigate", {"browser_session_id": session_id, "url": url})
    assert envelope["status"] == "failed"
    assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
        ("access_restricted", "the destination is not permitted by the browser's network scope")
    ]
    assert tools.fake.navigations == []


async def test_navigate_of_an_unknown_session_is_not_found(tools: Setup) -> None:
    result = await tools.dispatcher.invoke(
        "browser_navigate", {"browser_session_id": "bs_unknown", "url": "https://example.com/"}, CONTEXT
    )
    assert result.kind is DispatchKind.NOT_FOUND
    assert result.envelope is not None
    closed = await tools.call("browser_session_close", {"browser_session_id": "bs_unknown"})
    assert result.envelope["issues"] == closed["issues"]
    assert issue_codes(result.envelope) == ["not_found"]
    assert tools.fake.navigations == []


async def test_a_navigation_during_another_is_a_conflict(tools: Setup) -> None:
    session_id = await open_session(tools)
    tools.fake.navigate_gate = asyncio.Event()
    arguments = {"browser_session_id": session_id, "url": "https://example.com/"}
    first = asyncio.ensure_future(tools.dispatcher.invoke("browser_navigate", arguments, CONTEXT))
    while not tools.fake.navigations:
        await asyncio.sleep(0)
    second = await tools.dispatcher.invoke("browser_navigate", arguments, CONTEXT)
    tools.fake.navigate_gate.set()
    finished = await first
    assert second.kind is DispatchKind.CONFLICT
    assert second.envelope is not None
    assert second.envelope["status"] == "failed"
    assert issue_codes(second.envelope) == ["conflict"]
    assert ToolRegistry.load().output_errors("browser_navigate", second.envelope) == []
    assert finished.kind is DispatchKind.OUTCOME
    assert len(tools.fake.navigations) == 1


# Observation

OBSERVE = "browser_observe"


async def navigated_session(setup: Setup, url: str = "https://example.test/a") -> str:
    session_id = await open_session(setup)
    navigated = await setup.call("browser_navigate", {"browser_session_id": session_id, "url": url})
    assert navigated["status"] == "completed"
    return session_id


@pytest.mark.gate("R-G06")
async def test_observe_returns_the_canonical_observation_shape(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    envelope = await tools.call(OBSERVE, {"browser_session_id": session_id})
    assert envelope["status"] == "completed"
    result = envelope["result"]
    assert set(result) == {"page", "text", "headings", "links", "elements"}
    assert result["page"]["page_state_id"].startswith("ps_")
    assert result["page"]["complete"] is True
    assert "capture" not in result["page"]
    assert result["text"] == "Fixture text"
    assert result["headings"] == [{"text": "Fixture heading", "level": 1}]
    assert result["links"] == [
        {
            "original_url": "/next",
            "resolved_url": "https://example.test/next",
            "anchor_text": "Next",
            "relation": "internal",
        },
        {
            "original_url": "https://other.test/",
            "resolved_url": "https://other.test/",
            "anchor_text": "Elsewhere",
            "relation": "external",
        },
    ]
    first, second = result["elements"]
    assert first["element_id"].startswith("el_")
    assert {key: value for key, value in first.items() if key != "element_id"} == {
        "role": "link",
        "name": "Next",
        "text": "Next",
        "actions": ["click"],
    }
    assert {key: value for key, value in second.items() if key != "element_id"} == {
        "role": "textbox",
        "name": "Query",
        "actions": ["fill", "press"],
    }
    assert tools.fake.handles[0] not in str(envelope)
    assert ":e1" not in str(envelope)


@pytest.mark.gate("R-G06")
async def test_include_defaults_and_duplicates_are_ignored(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    await tools.call(OBSERVE, {"browser_session_id": session_id})
    envelope = await tools.call(OBSERVE, {"browser_session_id": session_id, "include": ["links", "links"]})
    assert set(envelope["result"]) == {"page", "links"}
    assert len(envelope["result"]["links"]) == 2
    await tools.call(OBSERVE, {"browser_session_id": session_id, "include": ["elements", "text", "elements"]})
    assert [(request.include, request.max_chars) for request, _ in tools.fake.observations] == [
        (("text", "headings", "links", "elements"), 16_000),
        (("links",), 16_000),
        (("elements", "text"), 16_000),
    ]


@pytest.mark.gate("R-G06")
async def test_continuation_is_unsupported(tools: Setup) -> None:
    envelope = await tools.call(OBSERVE, {"browser_session_id": "bs_unknown", "continuation": "c_1"})
    assert envelope["status"] == "failed"
    assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
        ("unsupported_capability", "observation continuation is not supported")
    ]
    assert tools.fake.observations == []


@pytest.mark.gate("R-G06")
async def test_observe_of_an_unknown_session_is_not_found(tools: Setup) -> None:
    result = await tools.dispatcher.invoke(OBSERVE, {"browser_session_id": "bs_unknown"}, CONTEXT)
    assert result.kind is DispatchKind.NOT_FOUND
    assert result.envelope is not None
    closed = await tools.call("browser_session_close", {"browser_session_id": "bs_unknown"})
    assert result.envelope["issues"] == closed["issues"]


@pytest.mark.gate("R-G06")
async def test_an_observe_during_a_navigate_is_a_conflict(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    tools.fake.navigate_gate = asyncio.Event()
    first = asyncio.ensure_future(
        tools.dispatcher.invoke(
            "browser_navigate", {"browser_session_id": session_id, "url": "https://example.test/"}, CONTEXT
        )
    )
    while len(tools.fake.navigations) < 2:
        await asyncio.sleep(0)
    second = await tools.dispatcher.invoke(OBSERVE, {"browser_session_id": session_id}, CONTEXT)
    tools.fake.navigate_gate.set()
    await first
    assert second.kind is DispatchKind.CONFLICT
    assert second.envelope is not None
    assert issue_codes(second.envelope) == ["conflict"]
    assert ToolRegistry.load().output_errors(OBSERVE, second.envelope) == []
    assert tools.fake.observations == []


def big_observation(url: str, text_chars: int = 1_000_000) -> pc.Observation:
    return replace(
        default_observation(url),
        text="x" * text_chars,
        links=tuple(pc.Link(f"/l{i}", f"https://example.test/l{i}", "unknown", f"link {i}") for i in range(500)),
    )


@pytest.mark.gate("R-G06")
async def test_the_result_fits_the_output_limit_and_says_what_was_cut(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    tools.fake.observation = big_observation("https://example.test/a")
    limit = 8192
    arguments = {"browser_session_id": session_id, "max_chars": 2_000_000, "execution": {"max_output_bytes": limit}}
    envelope = await tools.call(OBSERVE, arguments)
    assert envelope["status"] == "partial"
    result = envelope["result"]
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= limit
    assert result["omitted"] is True
    assert result["page"]["complete"] is False
    assert result["elements"] == []
    assert result["links"] == []
    assert 0 < len(result["text"]) < 1_000_000
    assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
        ("resource_limit", "the observation was cut to stay within its limits: links beyond 200"),
        (
            "resource_limit",
            "the observation was cut to stay within the output limit: elements; links; headings; text",
        ),
    ]


@pytest.mark.gate("R-G06")
async def test_the_operator_output_limit_bounds_a_larger_request(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    limit = int(connected_config()["limits"]["max_output_bytes"])
    tools.fake.observation = big_observation("https://example.test/a", text_chars=limit + 1)
    arguments = {"browser_session_id": session_id, "max_chars": 2 * limit, "execution": {"max_output_bytes": 4 * limit}}
    envelope = await tools.call(OBSERVE, arguments)
    assert len(json.dumps(envelope["result"], ensure_ascii=False).encode()) <= limit
    assert envelope["result"]["omitted"] is True
    assert issue_codes(envelope) == ["resource_limit", "resource_limit"]


@pytest.mark.gate("R-G06")
async def test_observe_envelopes_match_the_adopted_schema(tools: Setup) -> None:
    registry = ToolRegistry.load()
    session_id = await open_session(tools)
    failed = await tools.dispatcher.invoke(OBSERVE, {"browser_session_id": session_id}, CONTEXT)
    assert failed.envelope is not None
    assert failed.envelope["status"] == "failed"
    assert [(i["code"], i["message"]) for i in failed.envelope["issues"]] == [
        ("invalid_request", "the session has no page")
    ]
    navigated = await tools.call("browser_navigate", {"browser_session_id": session_id, "url": "https://example.test/"})
    assert navigated["status"] == "completed"
    completed = await tools.dispatcher.invoke(OBSERVE, {"browser_session_id": session_id}, CONTEXT)
    partial = await tools.dispatcher.invoke(
        OBSERVE, {"browser_session_id": session_id, "include": ["text", "screenshot"]}, CONTEXT
    )
    tools.fake.observation = replace(
        default_observation("https://example.test/"),
        text="",
        headings=(),
        links=(pc.Link("javascript:void(0)", "javascript:void(0)", "unknown", ""),),
        elements=(pc.Element("p2:e1", "button", "", "", ("click",)),),
    )
    sparse = await tools.dispatcher.invoke(OBSERVE, {"browser_session_id": session_id}, CONTEXT)
    for dispatched, status in (
        (failed, "failed"),
        (completed, "completed"),
        (partial, "partial"),
        (sparse, "completed"),
    ):
        assert dispatched.envelope is not None
        assert dispatched.envelope["status"] == status
        assert registry.output_errors(OBSERVE, dispatched.envelope) == []
    assert partial.envelope is not None
    assert issue_codes(partial.envelope) == ["extraction_failed"]
    assert sparse.envelope is not None
    assert sparse.envelope["result"]["text"] == ""
    assert sparse.envelope["result"]["headings"] == []
    assert sparse.envelope["result"]["links"] == [{"original_url": "javascript:void(0)", "relation": "unknown"}]
    [element] = sparse.envelope["result"]["elements"]
    assert set(element) == {"element_id", "role", "actions"}


@pytest.mark.gate("R-G06")
async def test_requested_empty_parts_are_present_and_empty(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    tools.fake.observation = replace(
        default_observation("https://example.test/a"), text="", headings=(), links=(), elements=()
    )
    envelope = await tools.call(OBSERVE, {"browser_session_id": session_id})
    assert envelope["status"] == "completed"
    assert envelope["issues"] == []
    result = envelope["result"]
    assert (result["text"], result["headings"], result["links"], result["elements"]) == ("", [], [], [])
    assert "omitted" not in result


@pytest.mark.gate("R-G06")
async def test_parts_not_requested_are_absent(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    envelope = await tools.call(OBSERVE, {"browser_session_id": session_id, "include": []})
    assert envelope["status"] == "completed"
    assert set(envelope["result"]) == {"page"}


@pytest.mark.gate("R-G06")
async def test_a_requested_part_the_provider_did_not_return_is_reported(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    tools.fake.observation = replace(default_observation("https://example.test/a"), text=None)
    envelope = await tools.call(OBSERVE, {"browser_session_id": session_id, "include": ["text", "links"]})
    assert envelope["status"] == "partial"
    assert envelope["result"]["text"] == ""
    assert envelope["result"]["page"]["complete"] is False
    assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
        ("extraction_failed", "the text was requested but the browser did not return it")
    ]


@pytest.mark.gate("R-G06")
async def test_a_page_state_alone_over_the_output_limit_fails(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    arguments = {"browser_session_id": session_id, "execution": {"max_output_bytes": 64}}
    envelope = await tools.call(OBSERVE, arguments)
    assert envelope["status"] == "failed"
    assert "result" not in envelope
    assert [(i["code"], i["message"]) for i in envelope["issues"]] == [
        ("resource_limit", "the observation does not fit the output limit even with every part removed")
    ]


@pytest.mark.gate("R-G06")
async def test_lone_surrogates_anywhere_in_the_page_are_answered_as_replacement_characters(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    tools.fake.observation = pc.Observation(
        page=pc.BrowserPage("handle", "p1", "https://example.test/a", OBSERVED_AT, True, "Ti\ud800tle"),
        text="Body \udc00 text",
        headings=(pc.Heading("Head\udbffing", pc.Locator(type="element"), 1),),
        links=(pc.Link("/n\ud800ext", "https://example.test/next", "unknown", "Ne\udfffxt"),),
        elements=(pc.Element("p1:e1", "button", "Na\ud800me", "Te\udc00xt", ("click",)),),
    )
    envelope = await tools.call(OBSERVE, {"browser_session_id": session_id})
    assert envelope["status"] == "completed", envelope
    result = envelope["result"]
    assert result["page"]["title"] == "Ti\ufffdtle"
    assert result["text"] == "Body \ufffd text"
    assert result["headings"] == [{"text": "Head\ufffding", "level": 1}]
    assert [(link["original_url"], link["anchor_text"]) for link in result["links"]] == [("/n\ufffdext", "Ne\ufffdxt")]
    assert [(element["name"], element["text"]) for element in result["elements"]] == [("Na\ufffdme", "Te\ufffdxt")]
    json.dumps(envelope, ensure_ascii=False).encode()


@pytest.mark.gate("R-G06")
async def test_a_lone_surrogate_in_a_navigated_page_s_title_is_answered_as_a_replacement_character(
    tools: Setup,
) -> None:
    session_id = await open_session(tools)
    tools.fake.page_title = "Ti\udfff"
    envelope = await tools.call("browser_navigate", {"browser_session_id": session_id, "url": "https://example.test/"})
    assert envelope["status"] == "completed", envelope
    assert envelope["result"]["page"]["title"] == "Ti\ufffd"


@pytest.mark.gate("R-G06")
async def test_the_provider_is_asked_for_no_more_text_than_the_output_limit_can_carry(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    limit = int(connected_config()["limits"]["max_output_bytes"])
    await tools.call(OBSERVE, {"browser_session_id": session_id, "max_chars": 2**40})
    await tools.call(
        OBSERVE, {"browser_session_id": session_id, "max_chars": 2**40, "execution": {"max_output_bytes": 4096}}
    )
    await tools.call(
        OBSERVE, {"browser_session_id": session_id, "max_chars": 100, "execution": {"max_output_bytes": 4096}}
    )
    assert [request.max_chars for request, _ in tools.fake.observations] == [limit, 4096, 100]


@pytest.mark.gate("R-G06")
async def test_observe_lists_frames_with_the_requested_parts_after_the_page(tools: Setup) -> None:
    registry = ToolRegistry.load()
    session_id = await navigated_session(tools)
    tools.fake.observation = replace(
        default_observation("https://example.test/a"),
        frames=(
            pc.FrameContent(
                "https://consent.test/c",
                False,
                "We use cookies",
                (pc.Heading("Consent", pc.Locator(type="element"), 2),),
                (pc.Link("/p", "https://consent.test/p", "unknown", "Policy"),),
            ),
            pc.FrameContent("https://example.test/a", True, "Inline words"),
        ),
    )
    dispatched = await tools.dispatcher.invoke(
        OBSERVE, {"browser_session_id": session_id, "include": ["text", "links"]}, CONTEXT
    )
    assert dispatched.envelope is not None
    assert registry.output_errors(OBSERVE, dispatched.envelope) == []
    assert dispatched.envelope["result"]["frames"] == [
        {
            "url": "https://consent.test/c",
            "inline": False,
            "text": "We use cookies",
            "links": [
                {
                    "original_url": "/p",
                    "resolved_url": "https://consent.test/p",
                    "anchor_text": "Policy",
                    "relation": "external",
                }
            ],
        },
        {"url": "https://example.test/a", "inline": True, "text": "Inline words", "links": []},
    ]


async def test_an_observation_without_frames_has_no_frames_part(tools: Setup) -> None:
    session_id = await navigated_session(tools)
    envelope = await tools.call(OBSERVE, {"browser_session_id": session_id})
    assert "frames" not in envelope["result"]


# Fallback at session creation (TC-062 Provider fallback, PC-038)


@pytest.mark.gate("I-G02")
async def test_a_session_the_first_instance_cannot_open_is_opened_by_the_next() -> None:
    providers, setup = await build(more={"browser_b": "public_web"})
    try:
        setup.fake.fail_create_for.add(PROVIDER)
        envelope = await setup.call("browser_session_create", {})
    finally:
        await providers.shutdown()
    assert envelope["status"] == "completed"
    assert [context.provider_id for _, context in setup.fake.created] == [PROVIDER, "browser_b"]
    assert [(issue["code"], issue.get("provider")) for issue in envelope["issues"]] == [("informational", PROVIDER)]


@pytest.mark.gate("I-G02")
async def test_a_named_browser_provider_is_never_replaced() -> None:
    providers, setup = await build(more={"browser_b": "public_web"})
    try:
        setup.fake.fail_create_for.add(PROVIDER)
        envelope = await setup.call("browser_session_create", {"browser_provider": PROVIDER})
    finally:
        await providers.shutdown()
    assert envelope["status"] == "failed"
    assert [context.provider_id for _, context in setup.fake.created] == [PROVIDER]
    assert issue_codes(envelope) == ["internal_error"]


@pytest.mark.gate("I-G02")
async def test_session_creation_never_falls_back_to_another_network_scope() -> None:
    providers, setup = await build(more={"browser_b": "academic_api"})
    try:
        setup.fake.fail_create_for.add(PROVIDER)
        envelope = await setup.call("browser_session_create", {})
    finally:
        await providers.shutdown()
    assert envelope["status"] == "failed"
    assert [context.provider_id for _, context in setup.fake.created] == [PROVIDER]


@pytest.mark.gate("I-G02")
@pytest.mark.parametrize("url", ["http://inference.internal:11434/v1", "https://127.0.0.1:11434/v1"])
async def test_a_configured_model_endpoint_is_refused_to_the_browser(url: str) -> None:
    """A model endpoint the deployment's ``local_inference`` scope admits, private addresses included, is outside
    the browser's own network scope: one scope's destinations never widen another's."""
    inference = NetworkPolicy.from_scope(connected_config()["network_scopes"]["local_inference"])
    inference.check_url("http://inference.internal:11434/v1")
    providers, setup = await build()
    try:
        session_id = await open_session(setup)
        envelope = await setup.call("browser_navigate", {"browser_session_id": session_id, "url": url})
    finally:
        await providers.shutdown()
    assert envelope["status"] == "failed"
    assert [i["code"] for i in envelope["issues"]] == ["access_restricted"]
    assert setup.fake.navigations == []
