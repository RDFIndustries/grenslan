"""``browser_session_create`` and ``browser_session_close`` (TOOL_CONTRACT browser sessions; R-G06, R-G11).

The handlers choose the provider instance and the browser profile, refuse
what the operator's configuration does not offer, and hand the rest to the
core's ``BrowserSessionStore``. The consumer sees only the core's session ID,
state, expiry and identity profile, never the provider's session handle. Issues
from a provider's refusal or failure name the provider instance in their
``provider`` field, as other tools' issues do.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grenslan.browser.profiles import ProfileNotAllowed, profile_from_config, select_profile
from grenslan.config.provider_config import ProviderConfig
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.service.browser_sessions import BrowserSessionStore, SessionAnswer, SessionView
from grenslan.service.dispatch import Invocation, ToolOutcome

__all__ = ["BrowserSessionCloseHandler", "BrowserSessionCreateHandler", "session_result"]

_CAPABILITY = "browser.session"

_PROVIDER_NOT_AVAILABLE = "the browser provider is not available"


def session_result(view: SessionView) -> dict[str, Any]:
    """The public ``BrowserSession`` shape of ``view``."""
    return {
        "browser_session_id": view.session_id,
        "state": view.state,
        "expires_at": view.expires_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "identity_profile": view.profile_id,
    }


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
