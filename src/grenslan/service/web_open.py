"""One ``web_open`` item's direct HTTP acquisition (TC-016, TC-062, TC-063).

``open_http`` runs the direct retrieval provider for one URL and stages the
original in the request's staging. It inspects the staged original but does
not publish it: the HTML signals and challenge markers it computes let the
route decision choose between keeping the HTTP result and escalating to a
browser render. The caller then does exactly one of three things with the
returned ``HttpItem``:

* ``keep_http`` publishes the original with an ``http`` capture and returns
  the wire ``RetrievalItem``;
* ``discard_http`` releases the staged bytes, as when the item escalates; or
* ``challenge_failure_item`` answers an item whose response was a challenge
  page. Such a page is never published or returned as content.

A final status of 400 or above maps to its issue by the shared table of TC-062.
The body of a 401, 403, 407 or 429 response is never kept: the provider reads
only a prefix of it into memory, which is checked for challenge markers and
then dropped, so it never reaches staging, an artifact, the wire or a log
(TC-063). Any other error page is kept and published, and the item is
``partial`` with its ``retrieval_failed`` issue.

One budget spans the call. The provider charges the download allowance as the
body arrives, so discarded bytes stay charged and publication charges nothing
more.

``WebOpenHandler`` is the tool. It resolves each item's route, runs at most
``retrieval.batch_concurrency`` items at once under the call's one budget, and
answers them in request order (TC-062). An ``auto`` item is opened over direct
HTTP first and escalates to a transient browser render only under the
published rule; its HTTP bytes are then discarded and never returned. Whether
``challenges: pass`` is honored is decided once per call from the request, the
operator setting and the caller's ``browser_challenge`` (TC-063).

``render: false`` with ``route: auto`` is read as the caller declining every
browser render for the item: an image is not rendered, a script-only page and
a challenge do not escalate, and the item's issue names ``render: false``.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import ipaddress
import json
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import anyio
import anyio.to_thread

from grenslan.browser.navigation import refused
from grenslan.config.provider_config import ProviderConfig
from grenslan.config.retrieval_settings import RetrievalSettings, retrieval_settings
from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.network.policy import DestinationDenied, NetworkPolicy, parse_origin
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.cache_control import is_no_store
from grenslan.retrieval.challenges import CHALLENGE_SIGNAL_HEADERS, body_may_hold_markers, detect_challenge
from grenslan.retrieval.holds import OriginHolds
from grenslan.retrieval.html_signals import HtmlSignals, inspect_html
from grenslan.retrieval.invoke import RetrievalAnswer, retrieve
from grenslan.retrieval.staging import RequestStaging
from grenslan.retrieval.status import HOLD_STATUSES, REFUSED_BODY_STATUSES, http_status_issue
from grenslan.search.cursors import owner_of
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactRefused, ArtifactStore, CaptureFacts
from grenslan.service.browser_observation import DEFAULT_MAX_CHARS
from grenslan.service.browser_sessions import (
    CHALLENGE_ENCOUNTERED,
    CHALLENGE_NOT_CLEARED,
    REDIRECTED,
    BrowserSessionStore,
    RenderAnswer,
    RenderWants,
)
from grenslan.service.browser_tools import BrowserScopes
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import LEDGER, InvocationBudget, cancellation_outcome
from grenslan.service.fallback import PROVIDER_FALLBACK, fallback_issues, fallback_order, provider_failed
from grenslan.service.profiles import CHALLENGE_PERMISSION, RENDER_PERMISSION
from grenslan.service.representations import Derivations
from grenslan.service.retrieval_cache import CacheEntry, CacheKey, Flight, RetrievalCache, sharing_scope
from grenslan.service.web_open_route import (
    CHALLENGE_STATUS_ISSUES,
    INVALID_RENDER,
    ChallengeGate,
    Escalate,
    RouteChoice,
    Stay,
    escalation,
    initial_route,
)

__all__ = ["HttpItem", "WebOpenHandler", "challenge_failure_item", "discard_http", "keep_http", "open_http"]

_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_REPRESENTATIONS = frozenset({"original", "text", "structured", "image", "html", "metadata"})
_SATISFIED_BY_ORIGINAL = frozenset({"original", "metadata"})
_UNSUCCESSFUL = frozenset({"failed", "cancelled", "timed_out", "interrupted"})
_READ_STEP = 64 * 1024
_CHALLENGE_PREFIX = "challenge_"


@dataclass(slots=True)
class HttpItem:
    """One item's HTTP result, with its original still staged and unpublished.

    ``disposition`` is ``held`` until the caller keeps the item with
    ``keep_http`` (``keeping`` while it publishes) or releases it with
    ``discard_http`` or ``challenge_failure_item``; a held original is
    published by none of the others, and an item is disposed of once.

    ``status`` is the HTTP status, or None when no response arrived.
    ``issues`` are the item's public issues: the provider's, the issue a
    completed response's status of 400 or above maps to (``status_issue``),
    and an ``unsupported_capability`` issue for a representation the HTTP route
    does not produce. ``signals`` is set only for an HTML original and covers
    only the inspected prefix. ``challenge`` holds the detected marker names,
    from the response headers and either the inspected prefix of an HTML
    original or the in-memory prefix of a refused body. ``captured_at`` is
    wall-clock seconds.
    """

    answer: RetrievalAnswer
    requested_url: str
    final_url: str
    status: int | None
    media_type: str | None
    signals: HtmlSignals | None
    challenge: tuple[str, ...]
    issues: tuple[Issue, ...]
    captured_at: float
    conditions: tuple[str, ...]
    original: pc.StagedResource | None
    staging: RequestStaging = field(repr=False)
    disposition: Literal["held", "keeping", "kept", "discarded"] = "held"
    status_issue: Issue | None = None

    @property
    def complete(self) -> bool:
        result = self.answer.result
        return self.answer.outcome == "completed" and result is not None and result.complete

    @property
    def no_store(self) -> bool:
        """Whether the response's ``Cache-Control`` carried ``no-store`` (TC-062 Freshness)."""
        result = self.answer.result
        if result is None:
            return False
        value = dict(result.safe_metadata).get("cache_control")
        return is_no_store(value if isinstance(value, str) else None)

    @property
    def private_response(self) -> bool:
        """Whether the response is private to its visitor, as the provider reported it (PC-067). Only an explicit
        ``private_response: false`` counts as not private: a response with no result, or whose provider did not
        report the fact, is private."""
        result = self.answer.result
        return result is None or dict(result.safe_metadata).get("private_response") is not False


def _unsupported(message: str) -> Issue:
    return Issue(IssueCode.UNSUPPORTED_CAPABILITY, message)


def _epoch(observed_at: str, fallback: float) -> float:
    try:
        return datetime.fromisoformat(observed_at).timestamp()
    except ValueError:
        return fallback


# The metadata keys under which the direct provider reports response headers: each challenge signal header and
# ``server``, with ``-`` written as ``_``.
_REPORTED_HEADER_KEYS = frozenset(header.replace("-", "_") for header in (*CHALLENGE_SIGNAL_HEADERS, "server"))


def _headers(result: pc.RetrievalResult) -> dict[str, str]:
    """The response headers the provider reports: the challenge signal headers and ``server``, and only those."""
    return {
        name.replace("_", "-"): value
        for name, value in result.safe_metadata
        if name in _REPORTED_HEADER_KEYS and isinstance(value, str)
    }


def _inspect(
    staging: RequestStaging,
    original: pc.StagedResource | None,
    headers: Mapping[str, str],
    limit: int,
    html: bool,
    refused_prefix: bytes | None = None,
    content_type: str | None = None,
) -> tuple[HtmlSignals | None, tuple[str, ...]]:
    """Signals and challenge markers over at most ``limit`` bytes of the staged original (blocking).

    Challenge markers are looked for in the headers whatever the media type, and in the body only when its
    reported ``content_type`` may hold them (``body_may_hold_markers``), as the provider does before a retry
    (TC-063); signals are read only from an HTML original. A refused response has no original; its body markers
    are looked for in ``refused_prefix``, the in-memory prefix of its body, and it has no signals.
    """
    markup = body_may_hold_markers(content_type)
    if refused_prefix is not None:
        return None, detect_challenge(headers, refused_prefix if markup else None, limit=limit)
    body: bytes | None = None
    if original is not None and (html or markup):
        with staging.open(original.handle) as stream:
            # One byte more than the window tells the parsers whether the document was cut.
            body = stream.read(limit + 1)
    signals = inspect_html(body, limit=limit) if html and body is not None else None
    return signals, detect_challenge(headers, body if markup else None, limit=limit)


async def open_http(
    invocation: Invocation,
    providers: ProviderSet,
    provider_id: str,
    url: str,
    *,
    freshness: pc.Freshness,
    representation: str,
    budget: tuple[str, InvocationBudget],
    staging: RequestStaging,
    settings: RetrievalSettings,
    wall: Callable[[], float] = time.time,
    origin_gate: pc.OriginGate | None = None,
    conditional: tuple[str | None, str | None] = (None, None),
) -> HttpItem:
    """Acquire ``url`` over direct HTTP and inspect the staged original without publishing it.

    ``cache_only`` fails with ``unsupported_capability`` and touches neither
    the network nor the provider: a retained copy is the handler's to answer. A representation other than
    ``original`` or ``metadata`` leaves the original in place and adds an
    ``unsupported_capability`` issue; nothing is decoded or extracted.

    ``origin_gate`` holds the origins this retrieval obeys (TC-062): the provider checks it before each attempt,
    and a final 429 or 503 with a usable Retry-After and no detected challenge marker holds its final URL's origin.
    ``conditional`` is the ``ETag`` and ``Last-Modified`` of a retained copy, which the provider sends as
    ``If-None-Match`` and ``If-Modified-Since``; a 304 answer is complete and has no original (TC-062 Freshness).
    """
    if representation not in _REPRESENTATIONS:
        raise ValueError("representation is not in the contract vocabulary")
    now = wall()
    if freshness == "cache_only":
        answer = RetrievalAnswer(
            provider_id,
            "failed",
            issues=[_unsupported("the direct HTTP route does not serve retained copies")],
        )
        return HttpItem(answer, url, url, None, None, None, (), tuple(answer.issues), now, (), None, staging)
    seconds = max(0.0, budget[1].deadline - time.monotonic())
    request = pc.RetrievalRequest(
        url=url,
        freshness=freshness,
        inspect_refused_bytes=settings.auto_render_inspect_bytes,
        conditional_etag=conditional[0],
        conditional_modified_since=conditional[1],
    )
    answer = await retrieve(
        providers,
        provider_id,
        request,
        invocation,
        timeout=seconds,
        budget=budget,
        staging=staging,
        origin_gate=origin_gate,
    )
    result = answer.result
    issues = list(answer.issues)
    if result is None:
        return HttpItem(answer, url, url, None, None, None, (), tuple(issues), now, (), None, staging)
    # The refused body's prefix is inspected below and nowhere else: the result keeps no reference to it.
    refused_prefix = result.inspection_prefix
    if refused_prefix is not None:
        result = dataclasses.replace(result, inspection_prefix=None)
        answer.result = result
    original = result.original
    try:
        media_type = original.media_type if original is not None else None
        html = media_type is not None and media_type.split(";", 1)[0].strip().lower() in _HTML_TYPES
        signals, challenge = await anyio.to_thread.run_sync(
            _inspect,
            staging,
            original,
            _headers(result),
            settings.auto_render_inspect_bytes,
            html,
            refused_prefix,
            result.reported_media_type,
        )
    except BaseException:
        # Canceled or failed while inspecting: no caller will hold this item, so its bytes are released here.
        if original is not None:
            staging.discard(original)
        raise
    finally:
        del refused_prefix
    status_issue: Issue | None = None
    status = result.http_status
    final_url = result.final_url or url
    if origin_gate is not None and status in HOLD_STATUSES and result.retry_after_ms is not None and not challenge:
        origin_gate.hold(final_url, result.retry_after_ms)
    if answer.outcome == "completed" and status is not None:
        found = http_status_issue(status, retry_after_ms=result.retry_after_ms)
        if found is not None:
            status_issue = Issue(
                IssueCode(found.code),
                found.message,
                retryable=found.retryable,
                provider=answer.provider,
                retry_after_ms=found.retry_after_ms,
            )
            issues.append(status_issue)
        if status in REFUSED_BODY_STATUSES:
            # A refusal's body is never kept (TC-062), even from a provider that completed it.
            if original is not None:
                staging.discard(original)
                original = None
            answer.outcome = "failed"
    complete = answer.outcome == "completed" and result.complete
    if (original is not None or complete) and representation not in _SATISFIED_BY_ORIGINAL:
        issues.append(_unsupported(_not_produced_message(representation)))
    conditions = tuple(dict.fromkeys(((REDIRECTED,) if final_url != url else ()) + result.retrieval_conditions))
    return HttpItem(
        answer,
        url,
        final_url,
        result.http_status,
        media_type,
        signals,
        challenge,
        tuple(issues),
        _epoch(result.observed_at, now),
        conditions,
        original,
        staging,
        status_issue=status_issue,
    )


def discard_http(http: HttpItem) -> None:
    """Delete the staged original of an item that is not kept. The bytes stay charged to the call's budget."""
    if http.disposition in ("keeping", "kept"):
        raise ValueError("a kept item cannot be discarded")
    _release(http)
    http.disposition = "discarded"


def _release(http: HttpItem) -> None:
    if http.original is not None:
        http.staging.discard(http.original)


def _with_fallback(item: dict[str, Any], failures: list[Issue], *, answered: bool) -> dict[str, Any]:
    """``item`` with the failures of the instances tried before the one that answered it.

    When an instance answered, each earlier instance is named once by an ``informational`` issue, which does not
    change the item's status; when none did, their own issues precede the last one's.
    """
    if not failures:
        return item
    if answered:
        failures = fallback_issues(failures)
    return {**item, "issues": [*_wire_issues(tuple(failures)), *item.get("issues", [])]}


def _wire_issues(issues: tuple[Issue, ...]) -> list[dict[str, Any]]:
    return [issue.to_wire() for issue in issues]


def _failed_item(http: HttpItem, status: str, issues: tuple[Issue, ...]) -> dict[str, Any]:
    return {"requested_url": http.requested_url, "status": status, "issues": _wire_issues(issues)}


def _facts(http: HttpItem, conditions: tuple[str, ...]) -> CaptureFacts:
    return CaptureFacts(
        "http",
        http.requested_url,
        http.final_url,
        http.captured_at,
        retrieval_conditions=conditions,
        provider=http.answer.provider,
    )


async def _chunks(http: HttpItem, original: pc.StagedResource) -> AsyncIterator[bytes]:
    stream = http.staging.open(original.handle)
    try:
        while piece := await anyio.to_thread.run_sync(stream.read, _READ_STEP):
            yield piece
    finally:
        stream.close()


def _extra(conditions: tuple[str, ...]) -> tuple[str, ...]:
    for condition in conditions:
        if not isinstance(condition, str) or not condition or condition.startswith(_CHALLENGE_PREFIX):
            raise ValueError("a condition is a nonempty name that is not a challenge condition")
    return conditions


async def keep_http(
    http: HttpItem,
    *,
    artifacts: ArtifactStore,
    invocation: Invocation,
    conditions: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Keep the HTTP result: publish its original with an ``http`` capture and return the wire ``RetrievalItem``.

    ``conditions`` are recorded after the item's own (``redirected`` and the
    provider's). Challenge conditions are not accepted: a response with a
    detected challenge marker is never kept (``ValueError``) and is answered
    by ``challenge_failure_item``. An item the provider did not complete is
    answered as the failure it is, without a retrieval, and its original, if
    any, is released. A refused publication fails the item with the store's
    issue. The staged bytes are released in every case.
    """
    extra = _extra(conditions)
    if http.disposition != "held":
        raise ValueError("this item was already disposed of")
    if http.challenge:
        raise ValueError("a challenge page is never published")
    # Claimed before the first await, so a concurrent call on this item is refused.
    http.disposition = "keeping"
    kept = False
    try:
        if not http.complete:
            status = http.answer.outcome if http.answer.outcome in _UNSUCCESSFUL else "failed"
            return _failed_item(http, status, http.issues)
        capture = artifacts.open_capture(
            invocation.context, _facts(http, tuple(dict.fromkeys(http.conditions + extra)))
        )
        listed: list[dict[str, Any]] = []
        issues = http.issues
        if http.original is not None:
            published = await artifacts.publish(
                invocation, capture, _chunks(http, http.original), media_type=http.original.media_type
            )
            if published.artifact is None:
                refusal = published.issue
                if refusal is None:  # a Published carries exactly one of the two
                    raise ValueError("a refused publish carries an issue")
                return _failed_item(http, "failed", (*issues, refusal))
            listed.append(published.artifact)
        kept = True
        outcome = "partial" if issues else "completed"
        retrieval = {"capture": capture.to_wire(media_type=http.media_type), "artifacts": listed, "issues": []}
        return {
            "requested_url": http.requested_url,
            "status": outcome,
            "retrieval": retrieval,
            "issues": _wire_issues(issues),
        }
    finally:
        _release(http)
        http.disposition = "kept" if kept else "discarded"


def challenge_failure_item(
    http: HttpItem,
    *,
    artifacts: ArtifactStore,
    invocation: Invocation,
    issue: Issue | None = None,
) -> dict[str, Any]:
    """The failed wire item for a response that was a challenge page, which is released unpublished.

    The item carries a capture of ``method: http`` with ``cache_status: live``
    and the conditions ``challenge_encountered`` and ``challenge_not_cleared``
    (after ``redirected``), no artifacts and no content. ``issue`` is the
    item's issue, for a 2xx, 403 or 503 response an ``access_restricted``
    that says why the challenge was not passed. Without ``issue`` the item
    keeps the issues of the HTTP result, as a marked 401, 407 or 429 response does;
    a ``ValueError`` is raised when there are none, so a failure always has a cause.
    """
    if not http.challenge:
        raise ValueError("no challenge was detected on this item")
    if http.disposition != "held":
        raise ValueError("this item was already disposed of")
    if issue is None and not http.issues:
        raise ValueError("a failed item needs an issue")
    discard_http(http)
    conditions = tuple(dict.fromkeys((*http.conditions, CHALLENGE_ENCOUNTERED, CHALLENGE_NOT_CLEARED)))
    capture = artifacts.open_capture(invocation.context, _facts(http, conditions))
    issues = http.issues if issue is None else (issue,)
    item = _failed_item(http, "failed", issues)
    item["retrieval"] = {"capture": capture.to_wire(), "artifacts": [], "issues": []}
    return item


# The tool

_ANSWERED = frozenset({"completed", "partial"})
# The non-2xx statuses whose marked response is a challenge refusal or escalation, not a status failure (TC-063).
_CHALLENGE_STATUSES = frozenset(CHALLENGE_STATUS_ISSUES)
# What a render delivers: the DOM as the original (with its capture's metadata), its text inline and a screenshot.
_RENDER_PRODUCES = frozenset({"original", "metadata", "text", "image"})
_INLINE_ELSE = frozenset({"artifact", "inline_base64"})
_RENDERED_TEXT = {"method": "rendered_text", "kind": "deterministic"}
_PRESENTED = "The page presented an access challenge."
_DECLINED = "the request set render: false"
_UNSTARTED = Issue(IssueCode.TIMEOUT, "the item was not started before the call's deadline", retryable=True)
# A revalidation that finds the page gone ends its retained answer (TC-062 Freshness).
_GONE_STATUSES = frozenset({404, 410})
# Recorded when ``revalidate`` could not check a retained answer conditionally and acquired the item live.
REVALIDATION_UNCONDITIONAL = "revalidation_unconditional"
# Recorded when an item was answered from an identical request's acquisition instead of its own.
COALESCED = "coalesced"
# What waiting for another request's acquisition answers when the item's deadline came first.
_WAIT_ENDED = object()
_NO_COPY = Issue(IssueCode.NOT_FOUND, "no retained copy of this page is available")
_NO_ALLOWANCE = Issue(
    IssueCode.RESOURCE_LIMIT, "the call's download allowance was exhausted before the item started", retryable=False
)
_NO_HTTP = Issue(IssueCode.PROVIDER_UNAVAILABLE, "no direct HTTP retrieval provider is available")
_SCOPE_DENIED = Issue(
    IssueCode.ACCESS_RESTRICTED, "the destination is not permitted by the browser's network scope", retryable=False
)
_NO_CAUSE = Issue(IssueCode.INTERNAL_ERROR, "the item could not be completed")
_TRIMMED = Issue(
    IssueCode.RESOURCE_LIMIT,
    "the item's inline content was trimmed to stay within the output limit; its artifacts are complete",
    retryable=False,
)
_UNEXPLAINED_PARTIAL = Issue(IssueCode.INTERNAL_ERROR, "the item is incomplete for a reason that was not reported")


@dataclass(frozen=True, slots=True)
class _Call:
    """What every item of one call shares: the request's choices, the caller's standing and the call's budget."""

    invocation: Invocation
    budget: tuple[str, InvocationBudget]
    staging: RequestStaging
    route: str
    declined: bool
    representation: str
    freshness: pc.Freshness
    choice: RouteChoice | Issue
    gate: ChallengeGate
    pass_requested: bool
    may_render: bool
    # The serving instances of each route in configured order: the first acquires, the rest are fallbacks.
    http_providers: tuple[str, ...]
    browsers: tuple[str, ...]
    text_chars: int
    # Whether the caller reads a direct page's text itself (TC-018 Text): a direct page is then acquired as its
    # original, with no issue for text the HTTP route does not produce.
    text_by_caller: bool = False
    # Per item index: the (shared, own) cache keys of an item that may be kept, and what its live acquisition left
    # for the cache.
    keys: dict[int, tuple[CacheKey, CacheKey]] = field(default_factory=dict)
    live: dict[int, _Live] = field(default_factory=dict)
    # Per item index: the acquisition it leads, which identical requests wait for.
    flights: dict[int, tuple[CacheKey, Flight]] = field(default_factory=dict)
    # Artifact records that hits of this call created for its owner from another owner's kept answers.
    attached: set[str] = field(default_factory=set)
    # Each item as acquired, before the content layer added representations to it: what the cache keeps.
    underived: dict[int, dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Live:
    """What one item's live acquisition leaves for the retrieval cache, besides its answer."""

    route_used: Literal["http", "browser"]
    no_store: bool
    private_response: bool = True
    etag: str | None = None
    last_modified: str | None = None
    # Whether the answer's issues include the render's own text cut at the requested length.
    length_cut: bool = False


def _storable(item: Mapping[str, Any], *, length_cut: bool) -> bool:
    """Whether a final wire item may be kept for reuse (TC-062 Freshness, What is kept).

    It answered, references an artifact, is no challenge refusal, and has no retryable issue, no ``timeout`` and no
    ``resource_limit`` other than its rendered text cut at the requested length. An item the call trimmed to fit its
    output limit carries that trim's own ``resource_limit`` issue, so it is never kept.
    """
    retrieval = item.get("retrieval")
    if item["status"] not in _ANSWERED or not retrieval or not retrieval.get("artifacts"):
        return False
    if CHALLENGE_NOT_CLEARED in retrieval["capture"].get("retrieval_conditions", ()):
        return False
    limits = 0
    for issue in item["issues"]:
        if issue.get("retryable") or issue["code"] == IssueCode.TIMEOUT.value:
            return False
        if issue["code"] == IssueCode.RESOURCE_LIMIT.value:
            limits += 1
    # The one resource_limit allowed is the render's text cut, which the render reports as such.
    return limits <= (1 if length_cut else 0)


def _live_http(http: HttpItem) -> _Live:
    """What a direct HTTP acquisition leaves for the cache: its ``no-store`` and the validators revalidation uses."""
    metadata = dict(http.answer.result.safe_metadata) if http.answer.result is not None else {}
    etag, modified = metadata.get("etag"), metadata.get("last_modified")
    return _Live(
        "http",
        http.no_store,
        private_response=http.private_response,
        etag=etag if isinstance(etag, str) else None,
        last_modified=modified if isinstance(modified, str) else None,
    )


def _http_representation(call: _Call, choice: RouteChoice) -> str:
    """The representation a direct retrieval is asked for: the original when the route choice explains why it was
    not rendered, or when the caller reads the text itself; otherwise the call's."""
    if choice.issue is not None or (call.text_by_caller and call.representation == "text"):
        return "original"
    return call.representation


_NOT_RECEIVED = Issue(
    IssueCode.ACCESS_RESTRICTED,
    "results are delivered as artifacts, which this context may not fetch (artifact_get); nothing was acquired",
    retryable=False,
)


def _failed(url: str, status: str, *issues: Issue) -> dict[str, Any]:
    return {"requested_url": url, "status": status, "issues": _wire_issues(issues or (_NO_CAUSE,))}


def _numbered(item: Mapping[str, Any], index: int) -> list[Issue]:
    """The item's issues as call issues that name the item by its position in the request."""
    return [
        Issue(
            IssueCode(wire["code"]),
            wire["message"],
            retryable=wire.get("retryable"),
            provider=wire.get("provider"),
            item_index=index,
            retry_after_ms=wire.get("retry_after_ms"),
        )
        for wire in item["issues"]
    ]


def _refusal(reason: str) -> Issue:
    return Issue(IssueCode.ACCESS_RESTRICTED, f"{_PRESENTED} It was not passed: {reason}.")


def _declined(decision: Escalate) -> Stay:
    """What an ``auto`` item whose request set ``render: false`` reports instead of escalating."""
    if decision.clause == "challenge":
        return Stay(_refusal(_DECLINED))
    return Stay(Issue(IssueCode.UNSUPPORTED_CAPABILITY, f"The page appears to need rendering, but {_DECLINED}."))


def _explained(item: dict[str, Any]) -> dict[str, Any]:
    """``item``, with a generic issue when it did not complete but no part of the work said why."""
    if item["status"] != "completed" and not item["issues"]:
        issue = _UNEXPLAINED_PARTIAL if item["status"] == "partial" else _NO_CAUSE
        item["issues"] = _wire_issues((issue,))
    return item


def _size(result: Mapping[str, Any]) -> int:
    return len(json.dumps(result, ensure_ascii=False).encode("utf-8"))


def _cut(text: str, drop: int) -> str:
    """``text`` shortened by at least ``drop`` bytes of UTF-8, never splitting a character."""
    data = text.encode("utf-8")
    return data[: max(0, len(data) - drop)].decode("utf-8", errors="ignore")


def _offset(text: str) -> dict[str, Any]:
    """The locator of a text that is only the beginning of the page's text."""
    return {"type": "offset", "character_range": {"start": 0, "end": len(text)}}


def _mark_trimmed(item: dict[str, Any]) -> None:
    """Record on ``item`` that its inline content no longer holds everything the render returned."""
    item["retrieval"]["omitted"] = True
    item["issues"].append(_TRIMMED.to_wire())
    if item["status"] == "completed":
        item["status"] = "partial"


def _bound_output(result: dict[str, Any], limit: int) -> bool:
    """Bound the serialized ``result`` by ``limit`` bytes; whether it fits.

    A rendered item's frames go first, the last frame of the last item first; then inline text is shortened, from
    the last item backwards; when that is not enough, inline content is dropped, again from the last item
    backwards. A trimmed item says so: its retrieval is marked ``omitted``, it
    carries a ``resource_limit`` issue and is ``partial``, and a shortened text is located as the offset range it
    still holds. Items, their captures and their artifact references are never removed, so a result that does not
    fit with every inline content gone does not fit at all.
    """
    items = result["items"]
    touched: set[int] = set()

    def touch(index: int) -> None:
        if index not in touched:
            touched.add(index)
            _mark_trimmed(items[index])

    for index in reversed(range(len(items))):
        retrieval = items[index].get("retrieval", {})
        frames = retrieval.get("frames")
        while frames and _size(result) > limit:
            touch(index)
            frames.pop()
        if index in touched and frames == []:
            del retrieval["frames"]
    for index in reversed(range(len(items))):
        retrieval = items[index].get("retrieval", {})
        for entry in retrieval.get("content", ()):
            while "text" in entry and entry["text"] and _size(result) > limit:
                touch(index)
                over = _size(result) - limit
                if over <= 0:
                    break
                entry["text"] = _cut(entry["text"], over)
                entry["locator"] = _offset(entry["text"])
        if index in touched and "content" in retrieval:
            # Text cut away entirely leaves no content worth an entry.
            kept = [entry for entry in retrieval["content"] if entry.get("text") != "" or _INLINE_ELSE & entry.keys()]
            if kept:
                retrieval["content"] = kept
            else:
                del retrieval["content"]
    for index in reversed(range(len(items))):
        retrieval = items[index].get("retrieval", {})
        if "content" in retrieval and _size(result) > limit:
            touch(index)
            del retrieval["content"]
    return _size(result) <= limit


class WebOpenHandler:
    """``web_open``: one URL or a bounded batch, over direct HTTP or a transient browser render (TC-016, TC-062).

    Items run concurrently up to ``retrieval.batch_concurrency`` and are answered in request order. The call is
    ``completed`` when every item completed, ``partial`` when some item returned a result, and ``failed`` when
    none did; a canceled call answers its finished items and reports the rest as stopped. Each item's issues are
    repeated as call issues carrying its ``item_index``.
    """

    tool = "web_open"

    def __init__(
        self,
        *,
        providers: ProviderSet,
        sessions: BrowserSessionStore,
        artifacts: ArtifactStore,
        config: ProviderConfig,
        profile: frozenset[str],
        staging_root: Path | None = None,
        holds: OriginHolds | None = None,
        cache: RetrievalCache | None = None,
        derivations: Derivations | None = None,
    ) -> None:
        """``profile`` is the exposure profile, which must allow ``browser_render`` and ``browser_challenge`` as
        well as the caller holding them. ``staging_root`` is where each call's temporary originals are staged.
        ``holds`` are the service's origin holds (TC-062), shared with every other call; without them, no origin
        is held. ``cache`` is the service's retrieval cache (TC-062 Freshness); without it, ``cache_only`` and
        ``revalidate`` fail ``unsupported_capability`` and nothing is reused. ``derivations`` makes the text and
        structured representations of a direct page; without them, such a page is answered with its original."""
        self._providers = providers
        self._sessions = sessions
        self._artifacts = artifacts
        self._settings = retrieval_settings(config)
        self._limits = dict(config.data["limits"])
        self._config = config
        self._scopes = BrowserScopes(config)
        self._profile = profile
        self._staging_root = staging_root
        self._origin_holds = holds
        self._cache = cache
        self._derivations = derivations
        self._network_scopes = {
            provider_id: config.data["network_scopes"][provider["network_scope"]]
            for provider_id, provider in config.data["providers"].items()
            if provider.get("network_scope") in config.data["network_scopes"]
        }

    @property
    def settings(self) -> RetrievalSettings:
        """The operator's ``retrieval`` settings."""
        return self._settings

    def permits(self, invocation: Invocation) -> bool:
        """Whether the caller of ``invocation`` may acquire pages as ``web_open`` does, and be given them."""
        return self._holds(invocation, "web_open") and self.receives(invocation)

    def receives(self, invocation: Invocation) -> bool:
        """Whether the caller of ``invocation`` may fetch artifacts, as everything acquired is delivered (TC-062).

        Both the profile this handler serves and the store's own test must allow ``artifact_get``.
        """
        return ARTIFACT_TOOL in self._profile and self._artifacts.fetchable(invocation.context)

    def may_open(self, invocation: Invocation) -> bool:
        """Whether the caller of ``invocation`` may have a URL acquired: it holds ``web_open`` and the profile
        allows it. Another tool that acquires URLs as ``web_open`` does asks this first."""
        return self._holds(invocation, "web_open")

    def offers(self, invocation: Invocation, route: str) -> bool:
        """Whether the ``route`` (``http`` or ``browser``) can acquire pages for the caller of ``invocation``: a
        direct HTTP provider serves it, or a browser serves it and the caller may have pages rendered."""
        if route == "browser":
            return self._holds(invocation, RENDER_PERMISSION) and bool(
                self._providers.eligible("browser", "browser.session")
            )
        return bool(self._providers.eligible("retrieval", "retrieval.http"))

    @property
    def refusal(self) -> Issue:
        """The issue a caller that may not fetch artifacts is refused with, before anything is acquired."""
        return _NOT_RECEIVED

    def denies(self, url: str) -> bool:
        """Whether the direct route's network scope refuses ``url`` before any name is resolved.

        A URL the scope does not admit, or one whose host is a literal address the scope forbids, is refused. A
        host name is not resolved here: one that resolves only to a forbidden address is refused when it is
        connected to, as every retrieval is.
        """
        direct = self._providers.eligible("retrieval", "retrieval.http")
        scope = self._network_scopes.get(direct[0]) if direct else None
        if scope is None:
            return False
        policy = NetworkPolicy.from_scope(scope, retrieval=True)
        try:
            _, host, port = parse_origin(url)
            policy.check_url(url)
            try:
                address = ipaddress.ip_address(host.strip("[]"))
            except ValueError:
                return False
            return not policy.address_allowed(address, policy.connection_rule(host, port))
        except DestinationDenied:
            return True

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        issues: list[Issue] = []
        route = arguments.get("route", "auto")
        if route == "http" and arguments.get("render") is True:
            issues.append(Issue(IssueCode.INVALID_REQUEST, "/render: render: true cannot be used with route: http"))
        if route == "browser" and arguments.get("render") is False:
            issues.append(Issue(IssueCode.INVALID_REQUEST, f"/render: {INVALID_RENDER}"))
        limit = self._settings.max_batch_urls
        if len(arguments.get("urls", ())) > limit:
            issues.append(
                Issue(
                    IssueCode.INVALID_REQUEST,
                    f"/urls: at most {limit} URLs may be opened in one call (retrieval.max_batch_urls)",
                )
            )
        return issues

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        urls: list[str] = [arguments["url"]] if "url" in arguments else list(arguments["urls"])
        if not self.receives(invocation):
            refused: list[dict[str, Any] | None] = [_failed(url, "failed", _NOT_RECEIVED) for url in urls]
            output = self._requested("max_output_bytes", arguments.get("execution", {}))
            return self._outcome(invocation, urls, refused, None, output)
        answers: list[dict[str, Any] | None] = [None] * len(urls)
        stop = invocation.cancellation
        slots = anyio.Semaphore(self._settings.batch_concurrency)
        report = invocation.progress

        def progressed() -> None:
            if report is not None:
                processed = sum(1 for answer in answers if answer is not None)
                report({"unit": "items", "processed": processed, "total": len(urls)})

        async with self.open_pages(invocation) as pages:

            async def one(index: int, url: str) -> None:
                try:
                    answers[index] = await pages.represented(index, await pages.open(index, url))
                finally:
                    slots.release()
                progressed()

            progressed()
            async with anyio.create_task_group() as group:

                async def watch() -> None:
                    await stop.wait()
                    group.cancel_scope.cancel()

                async def batch() -> None:
                    async with anyio.create_task_group() as running:
                        # Items start in request order, each once a slot is free.
                        for index, url in enumerate(urls):
                            await slots.acquire()
                            running.start_soon(one, index, url)
                    group.cancel_scope.cancel()

                group.start_soon(watch)
                group.start_soon(batch)
        outcome: ToolOutcome | None = None
        try:
            outcome = self._outcome(invocation, urls, answers, stop.reason, pages.budget.output_bytes)
        except BaseException:
            # A result that cannot be built is never delivered, so the artifacts its items published could never
            # be fetched.
            self._release_all(invocation, [answer for answer in answers if answer is not None])
            raise
        finally:
            pages.settle(outcome.result["items"] if outcome is not None and outcome.result is not None else None)
        return outcome

    @contextlib.asynccontextmanager
    async def open_pages(
        self, invocation: Invocation, *, text_chars: int | None = None, text_by_caller: bool = False
    ) -> AsyncIterator[PageSession]:
        """One call's page session: its budget, staging and route choices, from ``invocation``'s arguments.

        Pages are acquired with ``route`` and ``freshness`` as the arguments give them, by default ``auto`` and
        ``default``. ``text_chars``, when given, is the rendered text each page may return; otherwise it is
        ``web_open``'s own allowance. With ``text_by_caller``, the caller reads a direct page's text itself: a
        ``text`` page on the direct route is acquired as its original, with no issue for the text the route does not
        produce, and kept in the cache apart from ``web_open``'s own answers. The caller settles the session once its
        answer is built; when the session ends with an exception, it is settled with nothing kept.
        """
        execution = invocation.arguments.get("execution", {})
        timeout = self._requested("timeout_ms", execution) / 1000
        if invocation.deadline is not None:
            timeout = min(timeout, max(0.0, invocation.deadline - time.monotonic()))
        budget = InvocationBudget(
            deadline=time.monotonic() + timeout,
            download_bytes=self._requested("max_download_bytes", execution),
            output_bytes=self._requested("max_output_bytes", execution),
            retries=int(self._limits["max_retries"]),
        )
        handle = LEDGER.open(budget)
        session: PageSession | None = None
        try:
            async with RequestStaging(
                max_temp_bytes=int(self._limits["max_temp_bytes"]), root=self._staging_root
            ) as staging:
                call = self._call(
                    invocation,
                    (handle, budget),
                    staging,
                    execution,
                    text_chars=text_chars,
                    text_by_caller=text_by_caller,
                )
                session = PageSession(self, call)
                yield session
        except BaseException:
            # Requests of other calls waiting for this call's acquisitions acquire on their own.
            if session is not None:
                session.settle(None)
            raise
        finally:
            LEDGER.close(handle)

    def _outcome(
        self,
        invocation: Invocation,
        urls: list[str],
        answers: list[dict[str, Any] | None],
        reason: Any,
        output_bytes: int,
    ) -> ToolOutcome:
        stopped: Status | None = None
        stop_issue: Issue | None = None
        if any(answer is None for answer in answers):
            if reason is None:
                raise RuntimeError("an item ended without an answer although the call was not stopped")
            stopped, stop_issue = cancellation_outcome(reason)
            answers = [
                answer if answer is not None else _failed(url, stopped.value, stop_issue)
                for url, answer in zip(urls, answers, strict=True)
            ]
        items = [_explained(answer) for answer in answers if answer is not None]
        result = {"items": items}
        if not _bound_output(result, output_bytes):
            return self._unfit(invocation, result, output_bytes, stopped, stop_issue)
        issues = [issue for index, item in enumerate(items) for issue in _numbered(item, index)]
        if stopped is not None:
            return ToolOutcome(stopped, result=result, issues=issues)
        statuses = [item["status"] for item in items]
        if all(status == "completed" for status in statuses):
            return ToolOutcome(Status.COMPLETED, result=result, issues=issues)
        if any(status in _ANSWERED for status in statuses):
            return ToolOutcome(Status.PARTIAL, result=result, issues=issues)
        return ToolOutcome(Status.FAILED, result=result, issues=issues)

    def _unfit(
        self,
        invocation: Invocation,
        result: Mapping[str, Any],
        limit: int,
        stopped: Status | None,
        stop_issue: Issue | None,
    ) -> ToolOutcome:
        """Fail a call whose items do not fit the output limit even with every inline content removed.

        Its artifacts could never be fetched by reference, so every one the call published is released.
        """
        needed = _size(result)
        self._release_all(invocation, result["items"])
        issue = Issue(
            IssueCode.RESOURCE_LIMIT,
            f"the items need {needed} bytes even with all inline content removed, more than the output limit of "
            f"{limit} bytes; raise execution.max_output_bytes or open fewer URLs per call",
            retryable=False,
        )
        if stopped is not None and stop_issue is not None:
            return ToolOutcome(stopped, issues=[stop_issue, issue])
        return ToolOutcome(Status.FAILED, issues=[issue])

    def _release_all(self, invocation: Invocation, items: Sequence[Mapping[str, Any]]) -> None:
        """Release every artifact ``items`` acquired live.

        An item answered from the retrieval cache lists artifacts an earlier acquisition published, which that
        acquisition's caller may already hold; they are left as they are.
        """
        for item in items:
            retrieval = item.get("retrieval", {})
            if retrieval.get("capture", {}).get("cache_status", "live") != "live":
                continue
            for artifact in retrieval.get("artifacts", ()):
                self._artifacts.release(invocation.context, str(artifact["artifact_id"]))

    def _requested(self, name: str, execution: Mapping[str, Any]) -> int:
        """The lower of the operator's limit and the request's own, for one shared allowance."""
        limit = int(self._limits[name])
        return min(limit, int(execution[name])) if name in execution else limit

    def _holds(self, invocation: Invocation, permission: str) -> bool:
        return permission in invocation.context.permissions and permission in self._profile

    def _gate(self, invocation: Invocation, requested: str) -> ChallengeGate:
        """Whether ``challenges: pass`` is honored; when not, the first layer that refuses it."""
        if requested != "pass":
            return ChallengeGate.refused("the request did not ask for challenges: pass")
        if self._settings.challenges == "refuse":
            return ChallengeGate.refused("the operator setting retrieval.challenges refuses challenges")
        if not self._holds(invocation, CHALLENGE_PERMISSION):
            return ChallengeGate.refused("the caller does not hold browser_challenge")
        return ChallengeGate.honored_gate()

    def _call(
        self,
        invocation: Invocation,
        budget: tuple[str, InvocationBudget],
        staging: RequestStaging,
        execution: Mapping[str, Any],
        *,
        text_chars: int | None = None,
        text_by_caller: bool = False,
    ) -> _Call:
        arguments = invocation.arguments
        route = arguments.get("route", "auto")
        render = arguments.get("render")
        representation = arguments.get("representation", "original")
        declined = route == "auto" and render is False
        may_render = self._holds(invocation, RENDER_PERMISSION)
        browsers = self._providers.eligible("browser", "browser.session")
        direct = self._providers.eligible("retrieval", "retrieval.http")
        choice: RouteChoice | Issue
        if declined and representation == "image":
            message = f"An image needs a rendered page, so the original was returned: {_DECLINED}."
            choice = RouteChoice("http", issue=Issue(IssueCode.UNSUPPORTED_CAPABILITY, message))
        else:
            choice = initial_route(
                route,
                render,
                representation,
                may_render=may_render,
                browser_available=bool(browsers),
                auto_render=self._settings.auto_render,
            )
        return _Call(
            invocation=invocation,
            budget=budget,
            staging=staging,
            route=route,
            declined=declined,
            representation=representation,
            freshness=arguments.get("freshness", "default"),
            choice=choice,
            gate=self._gate(invocation, arguments.get("challenges", "refuse")),
            pass_requested=arguments.get("challenges") == "pass",
            may_render=may_render,
            http_providers=fallback_order(self._config, direct),
            browsers=fallback_order(self._config, browsers),
            text_chars=(
                text_chars
                if text_chars is not None
                else min(DEFAULT_MAX_CHARS, self._requested("max_output_bytes", execution))
            ),
            text_by_caller=text_by_caller,
        )

    # One item

    async def _item(self, call: _Call, index: int, url: str) -> dict[str, Any]:
        """One item: from the retrieval cache when its freshness allows, otherwise acquired live (TC-062)."""
        budget = call.budget[1]
        cache = self._cache
        if cache is None and call.freshness in ("cache_only", "revalidate"):
            # Without a retrieval cache, neither can be met; nothing is fetched or rendered (TC-062 Freshness).
            message = f"freshness {call.freshness} needs a retrieval cache, which is not available"
            return _failed(url, "failed", Issue(IssueCode.UNSUPPORTED_CAPABILITY, message))
        keys = self._keys(call, url)
        key = keys[0]
        if cache is not None and call.freshness == "cache_only":
            # Answered before the deadline and allowance are checked: it uses neither.
            found = self._lookup(call, keys, max_age=None, allow_no_store=True)
            retained = self._hit(call, found[1], "hit") if found is not None else None
            return retained if retained is not None else _failed(url, "failed", _NO_COPY)
        if time.monotonic() >= budget.deadline:
            return _failed(url, "timed_out", _UNSTARTED)
        if budget.remaining_download < 1:
            return _failed(url, "failed", _NO_ALLOWANCE)
        if cache is not None and call.freshness == "default" and cache.reuse_seconds > 0:
            found = self._lookup(call, keys, max_age=cache.reuse_seconds, allow_no_store=False)
            retained = self._hit(call, found[1], "hit") if found is not None else None
            if retained is not None:
                return retained
            emptied: Flight | None = None
            while (flight := cache.lead(key, call.invocation.request_id)) is None:
                waited = cache.follow(key)
                if waited is None:
                    continue
                if waited is emptied:
                    # Its leader's call is still running but shared nothing: this item acquires on its own.
                    break
                if cache.closes_cycle(call.invocation.request_id, waited.call_id):
                    # The leading call waits, directly or through others, for this one to end: waiting would hold
                    # both until their deadlines, so this item acquires on its own.
                    break
                shared = await self._wait(call, waited)
                if shared is _WAIT_ENDED:
                    return _failed(url, "timed_out", _UNSTARTED)
                if isinstance(shared, CacheEntry):
                    answered = self._hit(call, shared, "hit", extra=(COALESCED,))
                    if answered is not None:
                        return answered
                # The acquisition waited for left nothing to share: this item acquires on its own, or follows
                # another identical request that started first.
                emptied = waited
            if flight is not None:
                call.flights[index] = (key, flight)
        extra: tuple[str, ...] = ()
        if cache is not None and call.freshness == "revalidate":
            found = self._lookup(call, keys, max_age=None, allow_no_store=True)
            if found is not None:
                entry_key, entry = found
                if entry.route_used == "http" and (entry.etag or entry.last_modified) and call.http_providers:
                    checked = await self._revalidate(call, index, url, keys, entry_key, entry)
                    if checked is not None:
                        return checked
                elif entry.route_used == "browser" and call.browsers:
                    # A render cannot be checked conditionally: it is rendered again, by the entry's route.
                    call.keys[index] = keys
                    return await self._render(call, index, url, conditions=(REVALIDATION_UNCONDITIONAL,))
                else:
                    # No conditional check is possible: the item is acquired live and says so.
                    extra = (REVALIDATION_UNCONDITIONAL,)
        call.keys[index] = keys
        choice = call.choice
        if isinstance(choice, Issue):
            return _failed(url, "failed", choice)
        if choice.route == "browser":
            conditions = (choice.condition,) if choice.condition is not None else ()
            return await self._render(call, index, url, conditions=(*conditions, *extra))
        return await self._over_http(call, index, url, choice, extra=extra)

    async def _revalidate(
        self,
        call: _Call,
        index: int,
        url: str,
        keys: tuple[CacheKey, CacheKey],
        key: CacheKey,
        entry: CacheEntry,
    ) -> dict[str, Any] | None:
        """Check a retained direct HTTP answer with one conditional request (TC-062 Freshness, revalidate).

        A 304 answers the entry as ``revalidated`` and counts it as kept now, unless another entry was kept for the
        request while it was checked; a 304 that carried ``no-store`` or was private to its visitor stops the entry
        from being reused that way or shared from now on. Nothing is staged. Any other response
        is a live acquisition, answered and kept as any other; a 404 or 410 also ends the entry first. None when
        the page was unchanged but the retained copy can no longer be read: the item is then acquired as any other.
        """
        cache = self._cache
        if cache is None or not call.http_providers:
            raise ValueError("a revalidation needs the retrieval cache and a direct HTTP provider")
        own = call.choice if isinstance(call.choice, RouteChoice) and call.choice.route == "http" else None
        choice = own or RouteChoice("http")
        http = await open_http(
            call.invocation,
            self._providers,
            call.http_providers[0],
            url,
            freshness="revalidate",
            representation=_http_representation(call, choice),
            budget=call.budget,
            staging=call.staging,
            settings=self._settings,
            origin_gate=self._origin_holds,
            conditional=(entry.etag, entry.last_modified),
        )
        result = http.answer.result
        if http.status == 304 and http.complete and result is not None and not http.challenge:
            discard_http(http)
            item = self._hit(call, entry, "revalidated")
            if item is None:
                cache.drop(key, entry)
                return None
            if item["status"] == "failed":
                return item
            cache.revalidated(key, entry, no_store=http.no_store, private=http.private_response)
            item["retrieval"]["capture"]["revalidated_at"] = result.observed_at
            return item
        if http.status in _GONE_STATUSES:
            # The page is gone: whatever answer is kept for it ends, for every context, even one kept while this
            # one was checked, and the live answer may be kept in its place.
            cache.drop(key)
        call.keys[index] = keys
        return await self._after_http(call, index, url, choice, http, extra=())

    # The retrieval cache

    def _key(self, call: _Call, url: str) -> CacheKey:
        """Everything about this item's request and its caller's standing that can change what is acquired."""
        arguments = call.invocation.arguments
        return CacheKey(
            scope=owner_of(call.invocation.context),
            url=url,
            route=call.route,
            render=arguments.get("render"),
            representation=call.representation,
            challenges=arguments.get("challenges", "refuse"),
            text_chars=call.text_chars,
            may_render=call.may_render,
            challenge_honored=call.gate.honored,
            http_providers=call.http_providers,
            browser_providers=call.browsers,
            text_by_caller=call.text_by_caller,
        )

    def _keys(self, call: _Call, url: str) -> tuple[CacheKey, CacheKey]:
        """This item's (shared, own) keys: the request under the operator's sharing scope, and under its owner.

        With ``retrieval.cache_sharing`` at ``owner`` the two are the same. An entry that may be shared is kept
        under the shared key and one that may not under the own key; identical requests in flight meet on the
        shared key.
        """
        own = self._key(call, url)
        scope = sharing_scope(self._settings.cache_sharing, owner_of(call.invocation.context))
        return dataclasses.replace(own, scope=scope), own

    def _lookup(
        self, call: _Call, keys: tuple[CacheKey, CacheKey], *, max_age: float | None, allow_no_store: bool
    ) -> tuple[CacheKey, CacheEntry] | None:
        """The entry this item may be answered from, and the key it is kept under: the caller's own entry first.

        An entry is used only while all of its bytes are still held by a live artifact.
        """
        cache = self._cache
        if cache is None:
            return None
        owner = owner_of(call.invocation.context)
        shared, own = keys
        for key in dict.fromkeys((own, shared)):
            entry = cache.lookup(
                key, max_age=max_age, allow_no_store=allow_no_store, usable=self._artifacts.blob_available
            )
            if entry is not None and entry.answers(owner):
                return key, entry
        return None

    def _hit(
        self, call: _Call, entry: CacheEntry, status: Literal["hit", "revalidated"], *, extra: tuple[str, ...] = ()
    ) -> dict[str, Any] | None:
        """A kept answer as this item's, now ``status`` (TC-062 Freshness, Sharing).

        The item is the kept one: its status, issues, content and frames, and its capture with the same
        ``capture_id``, ``captured_at``, URLs, method, conditions and, for a render, ``browser`` block, which
        belong to the observation, not to whoever made it. Only the artifacts and the capture's ``source_id`` are
        the caller's own: each artifact is the caller's live record of the same bytes, made now when it holds
        none, in its current state, and the ``source_id`` is theirs. A kept item carries no other ID of the
        context that made it.

        None when some bytes are no longer held, as after a release while the item waited: the answer is then
        acquired live instead. A record the store refuses otherwise, as over the application's share, fails the
        item with the store's issue, and the records made for it are released.
        """
        item = copy.deepcopy(dict(entry.item))
        retrieval = item["retrieval"]
        capture = retrieval["capture"]
        capture["cache_status"] = status
        if extra:
            capture["retrieval_conditions"] = [*capture.get("retrieval_conditions", ()), *extra]
        current: list[dict[str, Any]] = []
        made: list[str] = []
        for handle in entry.blobs:
            published, created = self._artifacts.attach(call.invocation, handle)
            if published.artifact is None:
                for artifact_id in made:
                    self._artifacts.release(call.invocation.context, artifact_id)
                issue = published.issue
                if issue is None or issue.code is IssueCode.NOT_FOUND:
                    return None
                return _failed(str(item["requested_url"]), "failed", issue)
            if created:
                made.append(str(published.artifact["artifact_id"]))
            current.append(published.artifact)
        call.attached.update(made)
        retrieval["artifacts"] = current
        capture["source_id"] = current[0]["source_id"]
        return item

    def _entry(self, call: _Call, index: int, item: Mapping[str, Any] | None) -> CacheEntry | None:
        """The entry a live item makes, when it may be kept (TC-062 Freshness, What is kept).

        Representations the content layer added are not kept: they are the caller's own derived records, which a
        cache hit derives again for its own caller from the original it attaches.
        """
        item = call.underived.get(index, item)
        live = call.live.get(index)
        if live is None or item is None or not _storable(item, length_cut=live.length_cut):
            return None
        context = call.invocation.context
        blobs = []
        for artifact in item["retrieval"]["artifacts"]:
            handle = self._artifacts.blob_of(context, str(artifact["artifact_id"]))
            if handle is None:
                return None
            blobs.append(handle)
        return CacheEntry(
            item=copy.deepcopy(dict(item)),
            blobs=tuple(blobs),
            stored_at=0.0,
            etag=live.etag,
            last_modified=live.last_modified,
            no_store=live.no_store,
            route_used=live.route_used,
            maker=owner_of(context),
            shareable=not live.no_store and not live.private_response,
        )

    def _share_in_call(self, call: _Call, index: int, item: Mapping[str, Any] | None) -> None:
        """Answer the identical requests of this call that wait for item ``index``, as soon as it has answered."""
        led = call.flights.get(index)
        if led is not None:
            entry = self._entry(call, index, item)
            led[1].share_in_call(entry if entry is not None and not entry.no_store else None)

    async def _wait(self, call: _Call, flight: Flight) -> CacheEntry | object | None:
        """The answer of the acquisition ``flight``, or ``_WAIT_ENDED`` when this item's deadline comes first."""
        remaining = call.budget[1].deadline - time.monotonic()
        with anyio.move_on_after(max(0.0, remaining)), self._cache_waiting(call, flight):
            return await flight.wait(call.invocation.request_id, owner_of(call.invocation.context))
        return _WAIT_ENDED

    def _cache_waiting(self, call: _Call, flight: Flight) -> contextlib.AbstractContextManager[None]:
        cache = self._cache
        if cache is None:
            raise ValueError("waiting for an acquisition needs the retrieval cache")
        return cache.waiting(call.invocation.request_id, flight.call_id)

    def _settle(self, call: _Call, answered: Sequence[Mapping[str, Any]] | None) -> None:
        """Keep each live item of a built answer that may be reused, and end every acquisition this call led.

        ``answered`` are the items of an answer built with a result, after the output limit was applied, indexed as
        the call acquired them; None when no such answer was built. An item is kept only from such an answer. A
        waiting request of another call gets the kept entry, unless its response carried ``no-store``; otherwise
        it acquires on its own.
        """
        cache = self._cache
        if cache is None:
            return
        delivered = {
            str(artifact["artifact_id"])
            for item in answered or ()
            for artifact in item.get("retrieval", {}).get("artifacts", ())
        }
        for artifact_id in call.attached - delivered:
            # Records made from another owner's kept answer that no answer delivered could never be fetched.
            self._artifacts.release(call.invocation.context, artifact_id)
        kept: dict[int, CacheEntry] = {}
        if answered is not None:
            for index, item in enumerate(answered):
                keys = call.keys.get(index)
                entry = self._entry(call, index, item)
                if keys is not None and entry is not None:
                    shared, own = keys
                    target = shared if entry.shareable else own
                    # The live answer replaces every entry for this request that the caller could be answered from.
                    for key in dict.fromkeys((own, shared)):
                        if key != target:
                            cache.drop(key)
                    cache.store(target, entry)
                    kept[index] = entry
        for index, (key, flight) in call.flights.items():
            entry = kept.get(index)
            cache.finish(key, flight, entry if entry is not None and not entry.no_store else None)

    # Representations made by the content layer

    async def _represented(self, call: _Call, index: int, item: dict[str, Any]) -> dict[str, Any]:
        """A direct page's ``text`` or ``structured`` representation, derived from its original (PRP-003 §6).

        Only an answered item acquired over direct HTTP, holding its original and the issue that the route does not
        produce the representation, is changed. On success that issue goes, the derived artifact joins the
        original and, for ``text``, the text is returned inline within the call's text allowance, located as an
        offset range and marked ``omitted`` when cut. When the content layer cannot derive it, the item stays as
        it was, with the layer's issue added.
        """
        derivations = self._derivations
        representation = call.representation
        retrieval = item.get("retrieval")
        if (
            derivations is None
            or call.text_by_caller
            or representation not in _DERIVED
            or item["status"] not in _ANSWERED
            or not retrieval
            or retrieval["capture"].get("method") != "http"
        ):
            return item
        originals = [artifact for artifact in retrieval["artifacts"] if "parent_artifact_ids" not in artifact]
        mark = _not_produced_message(representation)
        not_produced = [issue for issue in item["issues"] if issue.get("message") == mark]
        if len(originals) != 1 or not not_produced:
            return item
        remaining = max(0.0, call.budget[1].deadline - time.monotonic())
        derived = await derivations.representation(call.invocation, str(originals[0]["artifact_id"]), timeout=remaining)
        call.underived[index] = copy.deepcopy(item)
        answer = copy.deepcopy(item)
        if isinstance(derived, Issue):
            answer["issues"] = [*answer["issues"], *_wire_issues((derived,))]
            answer["status"] = "partial"
            return answer
        answer["issues"] = [issue for issue in answer["issues"] if issue not in not_produced]
        if answer["status"] == "partial" and not answer["issues"]:
            answer["status"] = "completed"
        kept = answer["retrieval"]
        if representation == "structured":
            kept["artifacts"] = [*kept["artifacts"], derived.structured]
            return answer
        kept["artifacts"] = [*kept["artifacts"], derived.text]
        text = derived.representation.text
        shown = text[: call.text_chars]
        locator = {"type": "whole"} if len(shown) == len(text) else _offset(shown)
        kept["content"] = [{"text": shown, "locator": locator, "processing": derived.text["processing"]}]
        if len(shown) < len(text):
            kept["omitted"] = True
        return answer

    # Live acquisition

    async def _over_http(
        self, call: _Call, index: int, url: str, choice: RouteChoice, *, extra: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        """Acquire ``url`` over direct HTTP, falling back to the next instance on a provider's own failure.

        Only a failure of the instance itself moves the item on (TC-062 Provider fallback); every answer from the
        source, and every refusal, is answered by the instance that gave it. All attempts share the call's budget.
        """
        if not call.http_providers:
            return _failed(url, "failed", _NO_HTTP)
        # An image item left on HTTP reports why it was not rendered, once, in place of the generic issue.
        representation = _http_representation(call, choice)
        failures: list[Issue] = []
        for position, provider_id in enumerate(call.http_providers):
            http = await open_http(
                call.invocation,
                self._providers,
                provider_id,
                url,
                freshness=call.freshness,
                representation=representation,
                budget=call.budget,
                staging=call.staging,
                settings=self._settings,
                origin_gate=self._origin_holds,
            )
            failed = http.answer.result is None and provider_failed(http.answer.outcome, http.answer.issues)
            if position + 1 == len(call.http_providers) or not failed:
                break
            discard_http(http)
            failures.extend(http.answer.issues)
        if not failures:
            return await self._after_http(call, index, url, choice, http, extra=extra)
        fell_back = extra if failed else (*extra, f"{PROVIDER_FALLBACK}:{position}")
        item = await self._after_http(call, index, url, choice, http, extra=fell_back)
        return _with_fallback(item, failures, answered=not failed)

    async def _after_http(
        self, call: _Call, index: int, url: str, choice: RouteChoice, http: HttpItem, *, extra: tuple[str, ...]
    ) -> dict[str, Any]:
        """Answer a live direct HTTP result: escalate it, refuse its challenge, or keep it with ``extra`` conditions."""
        if choice.issue is not None and http.complete and not http.challenge:
            http.issues = (*http.issues, choice.issue)
        decision = self._decide(call, http) if call.route == "auto" else Stay()
        if isinstance(decision, Escalate):
            return await self._escalate(call, index, url, http, decision, extra=extra)
        if http.challenge:
            return self._challenge_failure(call, http, decision)
        if decision.issue is not None:
            http.issues = (*http.issues, decision.issue)
        call.live[index] = _live_http(http)
        return await keep_http(http, artifacts=self._artifacts, invocation=call.invocation, conditions=extra)

    def _decide(self, call: _Call, http: HttpItem) -> Escalate | Stay:
        """The auto rule over the HTTP result.

        The result's issues are the provider's and the one its status maps to; an issue the core adds for the
        requested representation does not count.
        """
        provider_issues = tuple(issue.code for issue in http.answer.issues)
        if http.status_issue is not None:
            provider_issues = (*provider_issues, http.status_issue.code)
        if call.declined:
            # Judged as if rendering were available, so the item's issue names render: false alone.
            decision = escalation(
                http.status,
                provider_issues,
                http.media_type,
                http.signals,
                http.challenge,
                call.gate,
                settings=dataclasses.replace(self._settings, auto_render=True),
                may_render=True,
                browser_available=True,
            )
            return _declined(decision) if isinstance(decision, Escalate) else decision
        return escalation(
            http.status,
            provider_issues,
            http.media_type,
            http.signals,
            http.challenge,
            call.gate,
            settings=self._settings,
            may_render=call.may_render,
            browser_available=bool(call.browsers),
        )

    def _challenge_failure(self, call: _Call, http: HttpItem, decision: Stay) -> dict[str, Any]:
        """A response with a challenge marker that is not escalated: never content, always the TC-063 record."""
        status = http.status
        if status is not None and (200 <= status < 300 or status in _CHALLENGE_STATUSES):
            issue = decision.issue
            if call.route == "http":
                reasons = ["a route: http item cannot wait for a check to clear"]
                if call.pass_requested and call.gate.reason is not None:
                    reasons.append(call.gate.reason)
                issue = _refusal("; ".join(reasons))
            if issue is None:
                issue = Issue(IssueCode.ACCESS_RESTRICTED, _PRESENTED)
            return challenge_failure_item(http, artifacts=self._artifacts, invocation=call.invocation, issue=issue)
        if http.issues:
            return challenge_failure_item(http, artifacts=self._artifacts, invocation=call.invocation)
        issue = Issue(IssueCode.ACCESS_RESTRICTED, _PRESENTED)
        return challenge_failure_item(http, artifacts=self._artifacts, invocation=call.invocation, issue=issue)

    async def _escalate(
        self, call: _Call, index: int, url: str, http: HttpItem, decision: Escalate, *, extra: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        """Discard the HTTP attempt and render instead; a challenge escalation keeps its HTTP challenge record."""
        challenged = decision.clause == "challenge"
        record: dict[str, Any] | None = None
        if challenged:
            # Built from the response's metadata alone; the bytes are released here.
            presented = Issue(IssueCode.ACCESS_RESTRICTED, _PRESENTED)
            failure = challenge_failure_item(
                http, artifacts=self._artifacts, invocation=call.invocation, issue=presented
            )
            record = failure["retrieval"]
        else:
            discard_http(http)
        return await self._render(
            call, index, url, conditions=(decision.condition, *extra), challenge_seen=challenged, record=record
        )

    async def _render(
        self,
        call: _Call,
        index: int,
        url: str,
        *,
        conditions: tuple[str, ...],
        challenge_seen: bool = False,
        record: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not call.browsers:
            raise ValueError("a render needs an available browser provider")
        # Every fallback shares the first instance's network scope (fallback_order).
        if refused(self._scopes.get(call.browsers[0]), url):
            return self._render_failure(url, "failed", (_SCOPE_DENIED,), record)
        wants = RenderWants(
            dom=True,
            text_chars=call.text_chars if call.representation == "text" else None,
            screenshot=call.representation == "image",
        )
        failures: list[Issue] = []
        for position, browser in enumerate(call.browsers):
            answer = await self._sessions.render(
                call.invocation,
                browser,
                url,
                wants=wants,
                challenge_wait_ms=self._settings.challenge_wait_ms if call.gate.honored else None,
                budget=call.budget[1],
                conditions=(*conditions, f"{PROVIDER_FALLBACK}:{position}") if position else conditions,
                challenge_seen=challenge_seen,
                origin_gate=self._origin_holds,
            )
            # Only a session the provider failed to open moves the render on (TC-062 Provider fallback).
            failed = answer.unopened and provider_failed(answer.outcome, answer.issues)
            if not failed or position + 1 == len(call.browsers):
                break
            failures.extend(answer.issues)
        call.live[index] = _Live(
            "browser", answer.no_store, private_response=answer.private_response, length_cut=answer.length_cut
        )
        return _with_fallback(self._render_item(call, url, answer, record), failures, answered=not failed)

    @staticmethod
    def _render_failure(
        url: str, status: str, issues: tuple[Issue, ...], record: dict[str, Any] | None
    ) -> dict[str, Any]:
        item = _failed(url, status, *issues)
        if record is not None:
            item["retrieval"] = record
        return item

    def _render_item(
        self, call: _Call, url: str, answer: RenderAnswer, record: dict[str, Any] | None
    ) -> dict[str, Any]:
        issues = answer.issues
        refused_here = not call.gate.honored and CHALLENGE_NOT_CLEARED in answer.conditions
        if refused_here and call.gate.reason is not None:
            # The render refuses a challenge in its own words; the item names the layer that refused it.
            reason = call.gate.reason
            issues = tuple(
                _refusal(reason) if issue.code is IssueCode.ACCESS_RESTRICTED and issue.provider is None else issue
                for issue in issues
            )
        if answer.capture is None or answer.outcome not in _ANSWERED:
            status = answer.outcome if answer.outcome not in _ANSWERED else "failed"
            if answer.capture is not None:
                record = {"capture": answer.capture, "artifacts": list(answer.artifacts), "issues": []}
            return self._render_failure(url, status, issues, record)
        retrieval: dict[str, Any] = {"capture": answer.capture, "artifacts": list(answer.artifacts), "issues": []}
        if answer.text is not None:
            locator = _offset(answer.text) if answer.text_cut else {"type": "whole"}
            retrieval["content"] = [{"text": answer.text, "locator": locator, "processing": dict(_RENDERED_TEXT)}]
            if answer.text_cut:
                retrieval["omitted"] = True
        if answer.frames:
            retrieval["frames"] = [
                {"url": frame.url, "inline": frame.inline, **({"text": frame.text} if frame.text is not None else {})}
                for frame in answer.frames
            ]
        if call.representation not in _RENDER_PRODUCES:
            message = f"the {call.representation} representation is not produced; the rendered DOM is returned"
            issues = (*issues, Issue(IssueCode.UNSUPPORTED_CAPABILITY, message))
        status = "partial" if issues else answer.outcome
        return {"requested_url": url, "status": status, "retrieval": retrieval, "issues": _wire_issues(issues)}


_PAGE_REPRESENTATIONS = ("original", "html")
_DERIVED = frozenset({"text", "structured"})


def _not_produced_message(representation: str) -> str:
    """The issue a direct HTTP item carries when its route does not produce ``representation``; the content layer
    recognizes the item by it, and removes it once it derives the representation."""
    return f"the {representation} representation is not produced; the original is returned"


# robots.txt is read up to this many bytes (RFC 9309 asks for at least 500 KiB).
PLAIN_FETCH_BYTES = 512 * 1024


class PageSession:
    """One call's acquisition of pages, each answered exactly as a ``web_open`` item (TC-018 Pages).

    Pages share the call's budget, staging, route choices and retrieval cache. ``settle`` is called once, with
    the items of the built answer in the order they were opened, or None when no answer was built.
    """

    def __init__(self, handler: WebOpenHandler, call: _Call) -> None:
        self._handler = handler
        self._call = call
        self._settled = False

    @property
    def budget(self) -> InvocationBudget:
        return self._call.budget[1]

    async def open(self, index: int, url: str) -> dict[str, Any]:
        """The wire item for ``url``, acquired or answered from the cache, as item ``index`` of the call."""
        answer = await self._handler._item(self._call, index, url)
        self._handler._share_in_call(self._call, index, answer)
        return answer

    async def represented(self, index: int, item: dict[str, Any]) -> dict[str, Any]:
        """``item`` with the text or structured representation the call asked for, made by the content layer."""
        return await self._handler._represented(self._call, index, item)

    async def page_bytes(self, item: Mapping[str, Any], limit: int) -> tuple[bytes, str | None, bool] | None:
        """At most ``limit`` bytes of the page ``item`` answered, with its media type and whether it was cut.

        The page is the item's ``original`` artifact, else its ``html`` artifact that is not a frame's. None when
        the item has neither or it cannot be read. Reading is not a delivery: the artifact's life is unchanged.
        """
        artifacts = item.get("retrieval", {}).get("artifacts", ())
        chosen = next(
            (
                artifact
                for representation in _PAGE_REPRESENTATIONS
                for artifact in artifacts
                if artifact.get("representation") == representation
                and "frame_url" not in artifact.get("metadata", {})
                and artifact.get("availability") == "available"
            ),
            None,
        )
        if chosen is None:
            return None
        context = self._call.invocation.context
        try:
            async with contextlib.AsyncExitStack() as stack:
                delivery = await stack.enter_async_context(
                    self._handler._artifacts.deliver(context, str(chosen["artifact_id"]))
                )
                pieces: list[bytes] = []
                held = 0
                chunks = delivery.chunks()
                try:
                    async for piece in chunks:
                        pieces.append(piece)
                        held += len(piece)
                        if held > limit:
                            break
                finally:
                    # Stopping early must still close the artifact's file now, not when the generator is collected.
                    await chunks.aclose()
                data = b"".join(pieces)
                return data[:limit], delivery.media_type, len(data) > limit
        except ArtifactRefused:
            return None

    async def fetch_plain(self, url: str) -> tuple[int, bytes] | None:
        """The status and at most ``PLAIN_FETCH_BYTES`` of the body of ``url`` over direct HTTP, published nowhere.

        The fetch obeys the call's budget, network policy and origin holds. None when no response arrived.
        """
        call = self._call
        if not call.http_providers:
            return None
        http = await open_http(
            call.invocation,
            self._handler._providers,
            call.http_providers[0],
            url,
            freshness="default",
            representation="original",
            budget=call.budget,
            staging=call.staging,
            settings=self._handler._settings,
            origin_gate=self._handler._origin_holds,
        )
        try:
            if http.status is None:
                return None
            body = b""
            if http.original is not None:
                with call.staging.open(http.original.handle) as stream:
                    body = await anyio.to_thread.run_sync(stream.read, PLAIN_FETCH_BYTES)
            return http.status, body
        finally:
            discard_http(http)

    def unfit(
        self, result: Mapping[str, Any], limit: int, stopped: Status | None, stop_issue: Issue | None
    ) -> ToolOutcome:
        """Fail a call whose items do not fit ``limit`` even without inline content, releasing what it published."""
        return self._handler._unfit(self._call.invocation, result, limit, stopped, stop_issue)

    def release(self, items: Sequence[Mapping[str, Any]]) -> None:
        """Release every artifact ``items`` acquired live, for an answer that is never delivered."""
        self._handler._release_all(self._call.invocation, items)

    def settle(self, items: Sequence[Mapping[str, Any]] | None) -> None:
        """Keep the reusable items of the built answer in the retrieval cache, once."""
        if self._settled:
            return
        self._settled = True
        self._handler._settle(self._call, items)


# Item shaping shared with traversal.
bound_output = _bound_output
numbered_issues = _numbered
explained = _explained
