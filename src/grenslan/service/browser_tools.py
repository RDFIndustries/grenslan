"""``browser_session_create``, ``browser_session_close``, ``browser_navigate``, ``browser_observe`` and
``browser_interact`` (TOOL_CONTRACT browser sessions, TC-019, TC-020, TC-021, TC-059; R-G06, R-G07, R-G08, R-G11).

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

An observation reports every requested part, empty when the page had none of
it, and leaves out every part that was not requested. It is bounded twice: the core's observation rules cut each part
(``browser_observation``), and the whole result is then cut to the effective
output limit, the lower of the request's ``execution.max_output_bytes`` and
the operator's. Either cut marks the result ``omitted``, its page state
incomplete and the answer ``partial``, with a ``resource_limit`` issue naming
what was cut. A result that stays over the limit with every part removed, which
only its page state can cause, fails with ``resource_limit``. Observation
continuation is not supported.

An interaction is classified by the core before the browser is called, from
the facts the last observation recorded for its element; a denied action never
reaches the browser. Its result is the page the action left, whether its
effect was observed, and whether it was irreversible.
"""

from __future__ import annotations

import dataclasses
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
from grenslan.service.artifact_tools import InlineBase64, inline_payload, may_fit_inline
from grenslan.service.artifacts import ArtifactRefused, ArtifactStore
from grenslan.service.browser_observation import (
    DEFAULT_INCLUDE,
    DEFAULT_MAX_CHARS,
    FrameView,
    LinkView,
    bound_output,
    output_size,
)
from grenslan.service.browser_sessions import (
    BrowserSessionStore,
    InteractAnswer,
    InteractRequest,
    NavigateAnswer,
    NavigationRequest,
    ObserveAnswer,
    ObserveRequest,
    PageView,
    ScreenshotAnswer,
    ScreenshotOrder,
    SessionAnswer,
    SessionView,
)
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.fallback import fallback_issues, fallback_order, provider_failed

__all__ = [
    "BrowserInteractHandler",
    "BrowserNavigateHandler",
    "BrowserObserveHandler",
    "BrowserScopes",
    "BrowserScreenshotHandler",
    "BrowserSessionCloseHandler",
    "BrowserSessionCreateHandler",
    "downloads_result",
    "interaction_note",
    "interaction_result",
    "navigation_note",
    "navigation_result",
    "observation_note",
    "observation_result",
    "page_result",
    "screenshot_note",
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
_OBSERVATION_NOTE = (
    "Observation returns at most 200 headings, links and elements each and max_chars characters of text "
    "(default 16000); names and texts are cut to 512 characters and longer URLs are dropped; open shadow roots "
    "are read as part of the page, and up to 16 rendered child frames are returned in frames, sharing those "
    "bounds after the page; dom and screenshot are published as artifacts of one browser capture, each frame's "
    "dom as its own, the screenshot full page and clipped to the browser's limits; continuation is not "
    "supported."
)
_SCREENSHOT_NOTE = (
    "Captures the current page state as a PNG without scrolling it: viewport, full page, a region (points are CSS "
    "pixels of the page, pixels are image pixels, normalized are fractions of the page) or an element; clipped to "
    "the browser's screenshot limits; each screenshot is the original of its own capture; reference delivery by "
    "default, inline only within the output limit, download returns the reference for artifact_get."
)
_INLINE_OVER_LIMIT = Issue(
    IssueCode.RESOURCE_LIMIT,
    "the screenshot is larger than the inline output limit; fetch its artifact with artifact_get",
    retryable=False,
)
_INTERACTION_NOTE = (
    "One typed action per call on the current page state; element IDs come from that page state's observation and "
    "become stale when an action or navigation gives a new one; fill_login types a held login and its form's "
    "submission is then allowed; requests that would change server data are refused outside the running action's "
    "allowance; actions are never retried."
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
    """The public ``PageState`` shape of ``view``; a page without a title or a capture has none."""
    page: dict[str, Any] = {
        "browser_session_id": view.session_id,
        "page_state_id": view.page_state_id,
        "url": view.url,
        "observed_at": _timestamp(view.observed_at),
        "complete": view.complete,
    }
    if view.title is not None:
        page["title"] = view.title
    if view.capture is not None:
        page["capture"] = dict(view.capture)
    return page


def _links_result(links: Sequence[LinkView]) -> list[dict[str, Any]]:
    """Public ``Link`` items, leaving out an empty anchor text and a missing resolved URL."""
    items: list[dict[str, Any]] = []
    for link in links:
        item: dict[str, Any] = {"original_url": link.original_url}
        if link.resolved_url:
            item["resolved_url"] = link.resolved_url
        if link.anchor_text:
            item["anchor_text"] = link.anchor_text
        item["relation"] = link.relation
        items.append(item)
    return items


def _frame_result(frame: FrameView) -> dict[str, Any]:
    """A public ``FrameContent``: its address and the parts that were requested."""
    entry: dict[str, Any] = {"url": frame.url, "inline": frame.inline}
    if frame.text is not None:
        entry["text"] = frame.text
    if frame.headings is not None:
        entry["headings"] = [{"text": heading.text, "level": heading.level} for heading in frame.headings]
    if frame.links is not None:
        entry["links"] = _links_result(frame.links)
    return entry


def observation_result(answer: ObserveAnswer) -> dict[str, Any]:
    """The public ``browser_observe_result`` shape of an answer that carries a page.

    Every requested part is present, as ``""`` or ``[]`` when the page had none of it, and every part that was
    not requested is absent. Empty element names and texts, empty anchor texts and missing resolved URLs are
    left out, as are locators; ``artifacts`` appears only when there are some, and ``omitted`` only when true.
    """
    if answer.page is None:
        raise ValueError("an observation result needs a page")
    result: dict[str, Any] = {"page": page_result(answer.page)}
    content = answer.content
    if content is not None:
        if content.text is not None:
            result["text"] = content.text
        if content.headings is not None:
            result["headings"] = [{"text": heading.text, "level": heading.level} for heading in content.headings]
        if content.links is not None:
            result["links"] = _links_result(content.links)
        if content.elements is not None:
            elements: list[dict[str, Any]] = []
            for element in content.elements:
                entry: dict[str, Any] = {"element_id": element.element_id, "role": element.role}
                if element.name:
                    entry["name"] = element.name
                if element.text:
                    entry["text"] = element.text
                entry["actions"] = list(element.actions)
                elements.append(entry)
            result["elements"] = elements
        if content.frames:
            result["frames"] = [_frame_result(frame) for frame in content.frames]
    if answer.artifacts:
        result["artifacts"] = [dict(artifact) for artifact in answer.artifacts]
    if answer.omitted:
        result["omitted"] = True
    return result


def downloads_result(downloads: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The public ``BrowserDownload`` items of an answer's downloads, in order."""
    return [{"artifact": dict(item["artifact"]), "capture": dict(item["capture"])} for item in downloads]


def navigation_result(answer: NavigateAnswer) -> dict[str, Any]:
    """The public ``browser_navigate_result`` shape of an answer that carries a page, downloads or both.

    ``page`` is absent only for a first navigation that only downloaded; ``downloads`` appears only when there are
    some.
    """
    if answer.page is None and not answer.downloads:
        raise ValueError("a navigation result needs a page or downloads")
    result: dict[str, Any] = {}
    if answer.page is not None:
        result["page"] = page_result(answer.page)
    if answer.downloads:
        result["downloads"] = downloads_result(answer.downloads)
    return result


def interaction_result(answer: InteractAnswer) -> dict[str, Any]:
    """The public ``browser_interact_result`` shape of an answer that carries a page; ``downloads`` appears only
    when there are some."""
    if answer.page is None or answer.effect is None:
        raise ValueError("an interaction result needs a page and an effect")
    result: dict[str, Any] = {
        "page": page_result(answer.page),
        "effect": answer.effect,
        "irreversible": answer.irreversible,
    }
    if answer.downloads:
        result["downloads"] = downloads_result(answer.downloads)
    return result


def interaction_note() -> str:
    """The capabilities note for ``browser_interact``: one action per page state, logins and the write guard."""
    return _INTERACTION_NOTE


def screenshot_note() -> str:
    """The capabilities note for ``browser_screenshot``: its targets, coordinate spaces, limits and delivery."""
    return _SCREENSHOT_NOTE


def navigation_note() -> str:
    """The capabilities note for ``browser_navigate``: readiness, selectors, the single page and its bounds."""
    return _NAVIGATION_NOTE


def observation_note() -> str:
    """The capabilities note for ``browser_observe``: its bounds, what it does not enter and its artifacts."""
    return _OBSERVATION_NOTE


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

        chosen = self._choose_provider(arguments.get("browser_provider"))
        if isinstance(chosen, ToolOutcome):
            return chosen
        first = self._request(chosen[0], arguments)
        if isinstance(first, ToolOutcome):
            return first
        tries = [(chosen[0], first)]
        for provider_id in chosen[1:]:
            # The fallbacks end at the first instance that cannot give the requested session.
            request = self._request(provider_id, arguments)
            if isinstance(request, ToolOutcome):
                break
            tries.append((provider_id, request))
        failures: list[Issue] = []
        for position, (provider_id, request) in enumerate(tries):
            answer = await self._store.create(invocation, provider_id, request)
            failed = answer.session is None and provider_failed(answer.outcome, answer.issues)
            if not failed or position + 1 == len(tries):
                break
            failures.extend(answer.issues)
        outcome = _outcome(answer)
        if failures:
            extra = fallback_issues(failures) if not failed else failures
            outcome = dataclasses.replace(outcome, issues=[*extra, *outcome.issues])
        return outcome

    def _request(self, provider_id: str, arguments: Mapping[str, Any]) -> pc.BrowserSessionRequest | ToolOutcome:
        """The session ``provider_id`` would open for ``arguments``, or why it cannot."""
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
        return pc.BrowserSessionRequest(profile, lifetime_ms, transient=False)

    def _choose_provider(self, requested: str | None) -> tuple[str, ...] | ToolOutcome:
        """The instances to try in order: an explicit selection alone, otherwise the route with its fallbacks."""
        eligible = [
            provider_id
            for provider_id in self._providers.eligible("browser", _CAPABILITY)
            if self._config.providers[provider_id].get("browser") is not None
        ]
        if requested is not None:
            if requested not in eligible:
                return _refused(IssueCode.INVALID_REQUEST, _PROVIDER_NOT_AVAILABLE)
            return (requested,)
        if not eligible:
            return ToolOutcome(
                Status.FAILED, issues=[Issue(IssueCode.PROVIDER_UNAVAILABLE, "no browser provider is available")]
            )
        return fallback_order(self._config, eligible)


class BrowserSessionCloseHandler:
    def __init__(self, store: BrowserSessionStore) -> None:
        self._store = store

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        return _outcome(await self._store.close(invocation, invocation.arguments["browser_session_id"]))


def _page_outcome(answer: NavigateAnswer) -> ToolOutcome:
    if (answer.page is not None or answer.downloads) and answer.outcome in ("completed", "partial"):
        return ToolOutcome(Status(answer.outcome), result=navigation_result(answer), issues=answer.issues)
    return ToolOutcome(Status(answer.outcome), issues=answer.issues)


class BrowserScopes:
    """Each browser provider's network scope, built once."""

    def __init__(self, config: ProviderConfig) -> None:
        self._config = config
        self._policies: dict[str, NetworkPolicy] = {}

    def get(self, provider_id: str) -> NetworkPolicy:
        policy = self._policies.get(provider_id)
        if policy is None:
            scope = self._config.data["network_scopes"][self._config.providers[provider_id]["network_scope"]]
            policy = self._policies[provider_id] = NetworkPolicy.from_scope(scope, retrieval=True)
        return policy


class BrowserNavigateHandler:
    """``browser_navigate``: the caller's own open session, sent to a URL that passes its provider's scope pre-check."""

    def __init__(self, store: BrowserSessionStore, config: ProviderConfig) -> None:
        self._store = store
        self._policies = BrowserScopes(config)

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
        if refused(self._policies.get(provider_id), url):
            return _refused(
                IssueCode.ACCESS_RESTRICTED, "the destination is not permitted by the browser's network scope"
            )
        navigation = NavigationRequest(url, arguments.get("wait_until", "load"), arguments.get("selector"))
        return _page_outcome(await self._store.navigate(invocation, session_id, navigation))


class BrowserObserveHandler:
    """``browser_observe``: the caller's own open session's page, bounded by the effective output limit."""

    def __init__(self, store: BrowserSessionStore, limits: Mapping[str, Any]) -> None:
        """``limits`` is the operator's global provider limits; its ``max_output_bytes`` caps every result."""
        self._store = store
        self._max_output_bytes = int(limits["max_output_bytes"])

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        if arguments.get("continuation") is not None:
            return _refused(IssueCode.UNSUPPORTED_CAPABILITY, "observation continuation is not supported")
        include = tuple(dict.fromkeys(arguments.get("include", DEFAULT_INCLUDE)))
        max_chars = int(arguments.get("max_chars", DEFAULT_MAX_CHARS))
        limit = self._limit(arguments)
        # Every character takes at least one byte of the result, so the provider is never asked for more text
        # than the output limit could carry; what it returns past the limit is cut and reported below.
        request = ObserveRequest(include, max_chars, provider_max_chars=min(max_chars, limit))
        answer = await self._store.observe(invocation, arguments["browser_session_id"], request)
        if answer.page is None or answer.outcome not in ("completed", "partial"):
            return ToolOutcome(Status(answer.outcome), issues=answer.issues)
        try:
            return self._bounded(invocation, answer, limit)
        except BaseException:
            # A result that cannot be built is never delivered, so its artifacts could never be fetched.
            self._store.release_artifacts(invocation, answer.artifacts)
            raise

    def _bounded(self, invocation: Invocation, answer: ObserveAnswer, limit: int) -> ToolOutcome:
        """The answer as a result within ``limit`` bytes, saying what was cut, or a refusal when it cannot fit."""
        result = observation_result(answer)
        issues = list(answer.issues)
        status = Status(answer.outcome)
        cut = bound_output(result, limit)
        if cut:
            # Marking the result can lengthen it, so it is bounded once more.
            result["omitted"] = True
            result["page"]["complete"] = False
            cut = tuple(dict.fromkeys((*cut, *bound_output(result, limit))))
            issues.append(
                Issue(
                    IssueCode.RESOURCE_LIMIT,
                    "the observation was cut to stay within the output limit: " + "; ".join(cut),
                    retryable=False,
                )
            )
            status = Status.PARTIAL
        if output_size(result) > limit:
            # The page state and artifact references alone are over the limit, and they are never cut. The
            # artifacts could never be fetched by reference, so they are released.
            self._store.release_artifacts(invocation, answer.artifacts)
            return _refused(
                IssueCode.RESOURCE_LIMIT, "the observation does not fit the output limit even with every part removed"
            )
        return ToolOutcome(status, result=result, issues=issues)

    def _limit(self, arguments: Mapping[str, Any]) -> int:
        requested = arguments.get("execution", {}).get("max_output_bytes")
        return self._max_output_bytes if requested is None else min(int(requested), self._max_output_bytes)


class BrowserInteractHandler:
    """``browser_interact``: one typed action on the caller's own open session's current page state.

    A link is clicked only when its destination passes the session's provider network scope, as a navigation's
    URL must."""

    def __init__(self, store: BrowserSessionStore, config: ProviderConfig) -> None:
        self._store = store
        self._policies = BrowserScopes(config)

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        session_id = arguments["browser_session_id"]
        provider_id = self._store.provider_of(invocation, session_id)
        if provider_id is None:
            return _refused(IssueCode.NOT_FOUND, _SESSION_NOT_FOUND)
        policy = self._policies.get(provider_id)
        request = InteractRequest(arguments["page_state_id"], arguments["action"], lambda url: refused(policy, url))
        answer = await self._store.interact(invocation, session_id, request)
        if answer.page is not None and answer.effect is not None and answer.outcome in ("completed", "partial"):
            return ToolOutcome(Status(answer.outcome), result=interaction_result(answer), issues=answer.issues)
        return ToolOutcome(Status(answer.outcome), issues=answer.issues)


class BrowserScreenshotHandler:
    """``browser_screenshot``: one PNG of the caller's own open session's current page state (TC-022).

    The screenshot is answered by reference. ``inline`` adds its bytes as one base64 ``Content`` item when the
    whole result fits the output limit; that is not a delivery of the artifact, whose reference is answered
    too, so it does not shorten the artifact's life. ``download`` answers the reference for ``artifact_get``.
    """

    def __init__(self, store: BrowserSessionStore, artifacts: ArtifactStore | None, limits: Mapping[str, Any]) -> None:
        """``limits`` is the operator's global provider limits; its ``max_output_bytes`` caps every result."""
        self._store = store
        self._artifacts = artifacts
        self._max_output_bytes = int(limits["max_output_bytes"])

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        target = arguments.get("target", "viewport")
        if "region" in arguments and target != "region":
            return (Issue(IssueCode.INVALID_REQUEST, "region is given only with the region target", retryable=False),)
        if "element_id" in arguments and target != "element":
            return (
                Issue(IssueCode.INVALID_REQUEST, "element_id is given only with the element target", retryable=False),
            )
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        region = arguments.get("region")
        if region is not None and "reference_artifact_uri" in region:
            return _refused(
                IssueCode.UNSUPPORTED_CAPABILITY, "a region of an earlier screenshot artifact is not supported"
            )
        order = ScreenshotOrder(
            arguments["page_state_id"], arguments.get("target", "viewport"), region, arguments.get("element_id")
        )
        answer = await self._store.screenshot(invocation, arguments["browser_session_id"], order)
        if answer.page is None or answer.artifact is None or answer.outcome not in ("completed", "partial"):
            return ToolOutcome(Status(answer.outcome), issues=answer.issues)
        try:
            return await self._answer(invocation, answer)
        except BaseException:
            # A result that cannot be built is never delivered, so its artifact could never be fetched.
            self._store.release_artifacts(invocation, (answer.artifact,))
            raise

    async def _answer(self, invocation: Invocation, answer: ScreenshotAnswer) -> ToolOutcome:
        if answer.page is None or answer.artifact is None:
            raise ValueError("a screenshot result needs a page and an artifact")
        limit = self._limit(invocation.arguments)
        result: dict[str, Any] = {"page": page_result(answer.page), "artifact": dict(answer.artifact)}
        issues = list(answer.issues)
        status = Status(answer.outcome)
        if output_size(result) > limit:
            # The page state and the reference are never cut; the artifact could never be fetched, so it goes.
            self._store.release_artifacts(invocation, (answer.artifact,))
            return _refused(IssueCode.RESOURCE_LIMIT, "the screenshot's reference does not fit the output limit")
        if invocation.arguments.get("delivery") == "inline":
            inline = await self._inline(invocation, answer.artifact, limit - output_size(result))
            if isinstance(inline, Issue):
                # The artifact ended before its bytes could be read; its reference is still answered.
                issues.append(inline)
                status = Status.PARTIAL
            else:
                if inline is not None:
                    result["inline"] = inline
                if inline is None or output_size(result) > limit:
                    result.pop("inline", None)
                    issues.append(_INLINE_OVER_LIMIT)
                    status = Status.PARTIAL
        return ToolOutcome(status, result=result, issues=issues)

    async def _inline(
        self, invocation: Invocation, artifact: Mapping[str, Any], limit: int
    ) -> dict[str, Any] | Issue | None:
        """The screenshot's bytes as one base64 ``Content`` item within ``limit`` bytes, None when they do not fit,
        or the store's issue when it refuses to read them.

        The bytes are read and verified as ``artifact_get`` reads them, but the delivery is never completed.
        """
        if self._artifacts is None or not may_fit_inline("image/png", int(artifact["size_bytes"]), limit):
            return None
        try:
            async with self._artifacts.deliver(invocation.context, str(artifact["artifact_id"])) as delivery:
                payload = await inline_payload(delivery, limit)
        except ArtifactRefused as refused:
            return refused.issue
        if not isinstance(payload, InlineBase64):
            return None
        return {
            "media_type": "image/png",
            "inline_base64": payload.value,
            "locator": {"type": "whole"},
            "processing": {"method": "original_bytes", "kind": "deterministic"},
        }

    def _limit(self, arguments: Mapping[str, Any]) -> int:
        requested = arguments.get("execution", {}).get("max_output_bytes")
        return self._max_output_bytes if requested is None else min(int(requested), self._max_output_bytes)
