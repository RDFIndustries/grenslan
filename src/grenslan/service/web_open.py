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

One budget spans the call. The provider charges the download allowance as the
body arrives, so discarded bytes stay charged and publication charges nothing
more.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import anyio.to_thread

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.challenges import detect_challenge
from grenslan.retrieval.html_signals import HtmlSignals, inspect_html
from grenslan.retrieval.invoke import RetrievalAnswer, retrieve
from grenslan.retrieval.staging import RequestStaging
from grenslan.service.artifacts import ArtifactStore, CaptureFacts
from grenslan.service.browser_sessions import (
    CHALLENGE_ENCOUNTERED,
    CHALLENGE_NOT_CLEARED,
    REDIRECTED,
)
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import InvocationBudget

__all__ = ["HttpItem", "challenge_failure_item", "discard_http", "keep_http", "open_http"]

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
    ``issues`` are the item's public issues: the provider's, plus an
    ``unsupported_capability`` issue for a representation the HTTP route does
    not produce. ``signals`` is set only for an HTML original and covers only
    the inspected prefix. ``challenge`` holds the detected marker names,
    from the response headers and, for an HTML original, the inspected prefix.
    ``captured_at`` is wall-clock seconds.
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

    @property
    def complete(self) -> bool:
        result = self.answer.result
        return self.answer.outcome == "completed" and result is not None and result.complete


def _unsupported(message: str) -> Issue:
    return Issue(IssueCode.UNSUPPORTED_CAPABILITY, message)


def _epoch(observed_at: str, fallback: float) -> float:
    try:
        return datetime.fromisoformat(observed_at).timestamp()
    except ValueError:
        return fallback


def _headers(result: pc.RetrievalResult) -> dict[str, str]:
    """The response headers the provider reports: ``cf-mitigated`` and ``server``, and only those."""
    return {
        name.replace("_", "-"): value
        for name, value in result.safe_metadata
        if name in ("cf_mitigated", "server") and isinstance(value, str)
    }


def _inspect(
    staging: RequestStaging, original: pc.StagedResource | None, headers: Mapping[str, str], limit: int, html: bool
) -> tuple[HtmlSignals | None, tuple[str, ...]]:
    """Signals and challenge markers over at most ``limit`` bytes of the staged original (blocking)."""
    body: bytes | None = None
    if html and original is not None:
        with staging.open(original.handle) as stream:
            # One byte more than the window tells the parsers whether the document was cut.
            body = stream.read(limit + 1)
    signals = inspect_html(body, limit=limit) if body is not None else None
    return signals, detect_challenge(headers, body, limit=limit)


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
) -> HttpItem:
    """Acquire ``url`` over direct HTTP and inspect the staged original without publishing it.

    ``cache_only`` and ``revalidate`` fail with ``unsupported_capability`` and
    touch neither the network nor the provider. A representation other than
    ``original`` or ``metadata`` leaves the original in place and adds an
    ``unsupported_capability`` issue; nothing is decoded or extracted.
    """
    if representation not in _REPRESENTATIONS:
        raise ValueError("representation is not in the contract vocabulary")
    now = wall()
    if freshness in ("cache_only", "revalidate"):
        answer = RetrievalAnswer(
            provider_id,
            "failed",
            issues=[_unsupported(f"freshness {freshness} needs a retrieval cache, which is not available")],
        )
        return HttpItem(answer, url, url, None, None, None, (), tuple(answer.issues), now, (), None, staging)
    seconds = max(0.0, budget[1].deadline - time.monotonic())
    answer = await retrieve(
        providers,
        provider_id,
        pc.RetrievalRequest(url=url, freshness=freshness),
        invocation,
        timeout=seconds,
        budget=budget,
        staging=staging,
    )
    result = answer.result
    issues = list(answer.issues)
    if result is None:
        return HttpItem(answer, url, url, None, None, None, (), tuple(issues), now, (), None, staging)
    original = result.original
    try:
        media_type = original.media_type if original is not None else None
        html = media_type is not None and media_type.split(";", 1)[0].strip().lower() in _HTML_TYPES
        # A refused status (401, 403, 429) stores no original, so a challenge on one is recognized by the
        # response headers alone; its body is never read.
        signals, challenge = await anyio.to_thread.run_sync(
            _inspect, staging, original, _headers(result), settings.auto_render_inspect_bytes, html
        )
    except BaseException:
        # Cancelled or failed while inspecting: no caller will hold this item, so its bytes are released here.
        if original is not None:
            staging.discard(original)
        raise
    complete = answer.outcome == "completed" and result.complete
    if (original is not None or complete) and representation not in _SATISFIED_BY_ORIGINAL:
        issues.append(_unsupported(f"the {representation} representation is not produced; the original is returned"))
    final_url = result.final_url or url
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


def _wire_issues(issues: tuple[Issue, ...]) -> list[dict[str, Any]]:
    return [issue.to_wire() for issue in issues]


def _failed_item(http: HttpItem, status: str, issues: tuple[Issue, ...]) -> dict[str, Any]:
    return {"requested_url": http.requested_url, "status": status, "issues": _wire_issues(issues)}


def _facts(http: HttpItem, conditions: tuple[str, ...]) -> CaptureFacts:
    return CaptureFacts("http", http.requested_url, http.final_url, http.captured_at, retrieval_conditions=conditions)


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
