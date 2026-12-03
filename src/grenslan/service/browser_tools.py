"""``browser_session_create``, ``browser_session_close`` and ``browser_navigate`` (TOOL_CONTRACT browser sessions,
TC-019; R-G06, R-G11).

The handlers choose the provider instance and the browser profile, refuse
what the operator's configuration does not offer, and hand the rest to the
core's ``BrowserSessionStore``. The consumer sees only the core's session ID,
state, expiry and identity profile, never the provider's session handle. Issues
from a provider's refusal or failure name the provider instance in their
``provider`` field, as other tools' issues do.

Before the browser runs, a navigation's URL is refused when the session's
provider network scope refuses it, or when its host is an IP address literal
the scope does not admit. Every other destination, such as a host name that
resolves to a prohibited address, is enforced by the worker's egress proxy,
which checks every connection.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from grenslan.browser.navigation import refused
from grenslan.browser.profiles import ProfileNotAllowed, profile_from_config, select_profile
from grenslan.config.provider_config import ProviderConfig
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.network.policy import NetworkPolicy
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.service.browser_sessions import (
    BrowserSessionStore,
    NavigateAnswer,
    NavigationRequest,
    PageView,
    SessionAnswer,
    SessionView,
)
from grenslan.service.dispatch import Invocation, ToolOutcome

__all__ = [
    "BrowserNavigateHandler",
    "BrowserSessionCloseHandler",
    "BrowserSessionCreateHandler",
    "navigation_note",
    "page_result",
    "session_result",
]

_CAPABILITY = "browser.session"

_PROVIDER_NOT_AVAILABLE = "the browser provider is not available"
_SESSION_NOT_FOUND = "no browser session with this ID is available to this context"
_MAX_SELECTOR_CHARS = 1024
_NAVIGATION_NOTE = (
    "Navigation waits for load unless wait_until says otherwise; selectors are standard CSS matched in the main "
    "frame (at most 1024 characters); each session has one page; navigation is bounded by the request deadline and "
    "the browser's navigation timeout."
)


def _timestamp(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def session_result(view: SessionView) -> dict[str, Any]:
    """The public ``BrowserSession`` shape of ``view``."""
    return {
        "browser_session_id": view.session_id,
        "state": view.state,
        "expires_at": _timestamp(view.expires_at),
        "identity_profile": view.profile_id,
    }


def page_result(view: PageView) -> dict[str, Any]:
    """The public ``PageState`` shape of ``view``; a page without a title has none, and no capture is attached."""
    page: dict[str, Any] = {
        "browser_session_id": view.session_id,
        "page_state_id": view.page_state_id,
        "url": view.url,
        "observed_at": _timestamp(view.observed_at),
        "complete": view.complete,
    }
    if view.title is not None:
        page["title"] = view.title
    return page


def navigation_note() -> str:
    """The capabilities note for ``browser_navigate``: readiness, selectors, the single page and its bounds."""
    return _NAVIGATION_NOTE


def _outcome(answer: SessionAnswer) -> ToolOutcome:
    if answer.outcome == "completed" and answer.session is not None:
        return ToolOutcome(Status.COMPLETED, result={"session": session_result(answer.session)}, issues=answer.issues)
    return ToolOutcome(Status(answer.outcome), issues=answer.issues)


def _refused(code: IssueCode, message: str) -> ToolOutcome:
    return ToolOutcome(Status.FAILED, issues=[Issue(code, message, retryable=False)])


class BrowserSessionCreateHandler:
    def __init__(self, store: BrowserSessionStore, providers: ProviderSet, config: ProviderConfig) -> None:
        self._store = store
        self._providers = providers
        self._config = config

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        if arguments.get("credential_ref") is not None:
            return _refused(
                IssueCode.UNSUPPORTED_CAPABILITY, "browser sessions with credentials are not supported by this service"
            )

        provider_id = self._choose_provider(arguments.get("browser_provider"))
        if isinstance(provider_id, ToolOutcome):
            return provider_id
        settings = self._config.providers[provider_id]["browser"]

        try:
            profile = select_profile(
                allowed=settings["allowed_profiles"],
                default=settings["default_profile"],
                selection=settings["profile_selection"],
                profiles={
                    name: profile_from_config(name, self._config.data["browser_profiles"][name])
                    for name in settings["allowed_profiles"]
                },
                requested=arguments.get("identity_profile"),
            )
        except ProfileNotAllowed:
            return _refused(IssueCode.INVALID_REQUEST, "the identity profile is not allowed for this browser provider")

        viewport = arguments.get("viewport")
        if viewport is not None and (viewport["width"], viewport["height"]) != profile.viewport:
            return _refused(
                IssueCode.UNSUPPORTED_CAPABILITY,
                "viewports come from the operator's browser profiles; a different viewport cannot be requested",
            )

        # The store caps the lifetime at the provider's configured session lifetime.
        requested = arguments.get("lifetime_ms")
        lifetime_ms = int(settings["session_lifetime_ms"] if requested is None else requested)
        request = pc.BrowserSessionRequest(profile, lifetime_ms, transient=False)
        return _outcome(await self._store.create(invocation, provider_id, request))

    def _choose_provider(self, requested: str | None) -> str | ToolOutcome:
        eligible = [
            provider_id
            for provider_id in self._providers.eligible("browser", _CAPABILITY)
            if self._config.providers[provider_id].get("browser") is not None
        ]
        if requested is not None:
            if requested not in eligible:
                return _refused(IssueCode.INVALID_REQUEST, _PROVIDER_NOT_AVAILABLE)
            return requested
        if not eligible:
            return ToolOutcome(
                Status.FAILED, issues=[Issue(IssueCode.PROVIDER_UNAVAILABLE, "no browser provider is available")]
            )
        return eligible[0]


class BrowserSessionCloseHandler:
    def __init__(self, store: BrowserSessionStore) -> None:
        self._store = store

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        return _outcome(await self._store.close(invocation, invocation.arguments["browser_session_id"]))


def _page_outcome(answer: NavigateAnswer) -> ToolOutcome:
    if answer.page is not None and answer.outcome in ("completed", "partial"):
        return ToolOutcome(Status(answer.outcome), result={"page": page_result(answer.page)}, issues=answer.issues)
    return ToolOutcome(Status(answer.outcome), issues=answer.issues)


class BrowserNavigateHandler:
    """``browser_navigate``: the caller's own open session, sent to a URL that passes its provider's scope pre-check."""

    def __init__(self, store: BrowserSessionStore, config: ProviderConfig) -> None:
        self._store = store
        self._config = config
        self._policies: dict[str, NetworkPolicy] = {}

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        selector = arguments.get("selector")
        if selector is None:
            return ()
        if arguments.get("wait_until") != "selector":
            return (Issue(IssueCode.INVALID_REQUEST, "a selector applies only with wait_until selector"),)
        if len(selector) > _MAX_SELECTOR_CHARS:
            return (Issue(IssueCode.INVALID_REQUEST, "the selector is longer than 1024 characters"),)
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        session_id = arguments["browser_session_id"]
        provider_id = self._store.provider_of(invocation, session_id)
        if provider_id is None:
            return _refused(IssueCode.NOT_FOUND, _SESSION_NOT_FOUND)
        url = arguments["url"]
        if refused(self._policy(provider_id), url):
            return _refused(
                IssueCode.ACCESS_RESTRICTED, "the destination is not permitted by the browser's network scope"
            )
        navigation = NavigationRequest(url, arguments.get("wait_until", "load"), arguments.get("selector"))
        return _page_outcome(await self._store.navigate(invocation, session_id, navigation))

    def _policy(self, provider_id: str) -> NetworkPolicy:
        policy = self._policies.get(provider_id)
        if policy is None:
            scope = self._config.data["network_scopes"][self._config.providers[provider_id]["network_scope"]]
            policy = self._policies[provider_id] = NetworkPolicy.from_scope(scope, retrieval=True)
        return policy
