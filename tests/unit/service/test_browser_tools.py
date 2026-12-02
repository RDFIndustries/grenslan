"""The public browser session tools, through the dispatcher and the canonical output schemas (R-G06, R-G11)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from browser_session_support import (
    PROVIDER,
    FakeBrowser,
    browser_config,
    browser_settings,
    registry,
    validated,
)

from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.providers.runtime import ProviderSet
from grenslan.service.browser_sessions import BrowserSessionStore, browser_limits
from grenslan.service.browser_tools import BrowserSessionCloseHandler, BrowserSessionCreateHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, ToolDispatcher
from grenslan.service.profiles import profile_tools

CONTEXT = InvocationContext(
    application_id="app",
    user_id="user",
    agent_id="agent",
    instance_id="i-1",
    permissions=frozenset({"browser_session_create", "browser_session_close"}),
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
    settings: dict[str, Any] | None = None, *, with_mobile: bool = False, disable: bool = False, ready: bool = True
) -> Any:
    fake = FakeBrowser()
    if not ready:
        fake.state = "unavailable"
    raw = browser_config({PROVIDER: settings or browser_settings()}, disabled=(PROVIDER,) if disable else ())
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
