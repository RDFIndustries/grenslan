"""``artifact_get`` and ``artifact_release``: fetching and releasing retained artifacts (TC-035, TC-036, TC-058).

``reference`` (the default) returns the artifact's descriptor. ``inline``
returns the whole of its exact bytes in one ``content`` item when they fit the
effective output limit, the lower of the request's ``execution.max_output_bytes``
and the operator's. Text media types that decode as UTF-8 come back as ``text``
and are counted by their bytes; everything else comes back as
``inline_base64`` and is counted by its encoded size. An artifact over the
limit is answered ``partial`` with its descriptor, ``omitted: true`` and an
issue pointing to ``download``. Inline continuation paging is not supported.
``download`` returns ``https://<request Host>/api/v1/artifacts/<artifact_id>``,
built from the Host the ingress gate validated. The URL carries no secret:
fetching it needs the same credential and identity as this call.

Only an inline answer that returned all of the bytes counts as a delivery,
which may shorten the artifact's remaining life (AD-430). Every refusal comes
from the store, so an unknown, malformed, forged or another owner's URI answers
the same ``not_found``, and an expired, corrupt or missing artifact answers
with its own issue and no result.

``artifact_release`` ends the caller's own artifact at once (AD-435) and
answers ``{"artifact_uri": ..., "state": "released"}``. The dispatcher has
already checked that the caller is permitted ``artifact_release`` and has it
in its profile; the store checks exact ownership, so any other URI, including
a malformed one, answers the same ``not_found`` as ``artifact_get``.
"""

from __future__ import annotations

import base64
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import anyio.lowlevel

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.service.artifacts import (
    ArtifactRefused,
    ArtifactSettings,
    ArtifactStore,
    Delivery,
    artifact_id_from_uri,
    refusal_issue,
)
from grenslan.service.budget import ByteBudget
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import cancellation_outcome

__all__ = [
    "INLINE_TEXT_TYPES",
    "ArtifactGetHandler",
    "ArtifactReleaseHandler",
    "InlineBase64",
    "InlineText",
    "artifacts_note",
    "inline_payload",
    "is_inline_text",
    "may_fit_inline",
    "release_note",
]

INLINE_TEXT_TYPES = ("text/*", "application/json", "application/xml", "*/*+json", "*/*+xml")
"""Media type patterns returned inline as ``text`` when their bytes decode as UTF-8; others go as base64."""

DOWNLOAD_PATH = "/api/v1/artifacts/"

_NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no artifact with this URI is available to this context", retryable=False)
_OVER_LIMIT = Issue(
    IssueCode.RESOURCE_LIMIT,
    "the artifact is larger than the inline output limit; fetch it with delivery download",
    retryable=False,
)
_NO_CONTINUATION = Issue(
    IssueCode.UNSUPPORTED_CAPABILITY,
    "inline continuation paging is not supported; fetch the whole artifact with delivery download",
    retryable=False,
)
_NO_HOST = Issue(IssueCode.UNSUPPORTED_CAPABILITY, "a download URL is not available for this request", retryable=False)
_WHOLE = {"type": "whole"}
_ORIGINAL_BYTES = {"method": "original_bytes", "kind": "deterministic"}


def is_inline_text(media_type: str) -> bool:
    """Whether ``media_type`` matches one of ``INLINE_TEXT_TYPES``."""
    main, _, sub = media_type.lower().partition("/")
    for pattern in INLINE_TEXT_TYPES:
        pattern_main, _, pattern_sub = pattern.partition("/")
        if pattern_main not in ("*", main):
            continue
        if pattern_sub == "*" or pattern_sub == sub or (pattern_sub.startswith("*+") and sub.endswith(pattern_sub[1:])):
            return True
    return False


def _encoded_size(size: int) -> int:
    return 4 * math.ceil(size / 3)


def may_fit_inline(media_type: str, size: int, limit: int) -> bool:
    """Whether ``size`` bytes of ``media_type`` can fit ``limit`` inline; when False they never can.

    Decided from the recorded size alone, so an over-limit answer needs no read
    or verification of the artifact's bytes.
    """
    if size > limit:
        return False
    return is_inline_text(media_type) or _encoded_size(size) <= limit


def _failed(issue: Issue) -> ToolOutcome:
    return ToolOutcome(Status.FAILED, issues=[issue])


def artifacts_note(settings: ArtifactSettings, budget: ByteBudget) -> Callable[[], str]:
    """A capabilities note stating how long artifacts are kept and how many bytes may be retained.

    The public ``limits`` object has no fields for retained artifacts, so they
    are reported as a limitation of ``artifact_get``.
    """
    lifetime = f"artifacts are kept for {round(settings.lifetime_seconds * 1000)} ms after they are published"
    if settings.retain_after_delivery_seconds is not None:
        grace = round(settings.retain_after_delivery_seconds * 1000)
        lifetime += (
            f", and for at most {grace} ms after a delivery that sends all of their bytes"
            " (an inline answer, an HTTPS download or an MCP read)"
        )
    storage = f"retained artifacts may use at most {budget.max_bytes} bytes in total"
    if settings.max_bytes_per_application is not None:
        storage += f", with at most {settings.max_bytes_per_application} bytes per application"
    text = f"{lifetime}; {storage}"

    def note() -> str:
        return text

    return note


_RELEASE_NOTE = (
    "a release takes effect at once: the artifact stops resolving on every path and its bytes are freed;"
    " a download or read already in progress completes first, and the bytes it holds are freed when it ends"
)


def release_note() -> str:
    """The capabilities note for ``artifact_release``: release is immediate, and a transfer in progress completes."""
    return _RELEASE_NOTE


class ArtifactReleaseHandler:
    """The ``artifact_release`` tool: the caller's own retained artifact, released at once."""

    def __init__(self, store: ArtifactStore) -> None:
        self._store = store

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        uri = invocation.arguments["artifact_uri"]
        artifact_id = artifact_id_from_uri(uri)
        if artifact_id is None:
            return _failed(_NOT_FOUND)
        released = self._store.release(invocation.context, artifact_id)
        if released.artifact is None:
            return _failed(released.issue or _NOT_FOUND)
        return ToolOutcome(Status.COMPLETED, result={"artifact_uri": uri, "state": "released"})


class ArtifactGetHandler:
    """The ``artifact_get`` tool: one retained artifact by URI, as a reference, inline bytes or a download URL.

    Every lookup goes through the store's owner-scoped access check, so any
    URI this context cannot read answers the same ``not_found``. Only an
    inline answer carrying all of the bytes completes a delivery.
    """

    def __init__(self, store: ArtifactStore, limits: Mapping[str, Any]) -> None:
        """``limits`` is the operator's global provider limits; ``max_output_bytes`` bounds inline delivery."""
        self._store = store
        self._max_output_bytes = int(limits["max_output_bytes"])

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        if arguments.get("continuation") is not None:
            return _failed(_NO_CONTINUATION)
        artifact_id = artifact_id_from_uri(arguments["artifact_uri"])
        if artifact_id is None:
            return _failed(_NOT_FOUND)
        # Taken first, so an answer about an artifact released or ended while it is delivered still names it.
        capture = self._store.capture_of(invocation.context, artifact_id)
        outcome = await self._answer(invocation, artifact_id)
        if capture is not None and outcome.result is not None and "artifact" in outcome.result:
            return replace(outcome, result={**outcome.result, "capture": capture})
        return outcome

    async def _answer(self, invocation: Invocation, artifact_id: str) -> ToolOutcome:
        """The answer for ``artifact_id``, before the capture it was published from is attached (TC-061)."""
        delivery = invocation.arguments.get("delivery", "reference")
        if delivery == "inline":
            return await self._inline(invocation, artifact_id)

        described = self._store.describe(invocation.context, artifact_id)
        if described.artifact is None:
            return _failed(described.issue or _NOT_FOUND)
        refused = refusal_issue(described.artifact["availability"])
        if refused is not None:
            return _failed(refused)
        if delivery == "download":
            if invocation.host is None:
                return _failed(_NO_HOST)
            url = "https://" + invocation.host + DOWNLOAD_PATH + artifact_id
            return ToolOutcome(Status.COMPLETED, result={"artifact": described.artifact, "download_url": url})
        return ToolOutcome(Status.COMPLETED, result={"artifact": described.artifact})

    def _limit(self, invocation: Invocation) -> int:
        requested = invocation.arguments.get("execution", {}).get("max_output_bytes")
        return self._max_output_bytes if requested is None else min(int(requested), self._max_output_bytes)

    async def _inline(self, invocation: Invocation, artifact_id: str) -> ToolOutcome:
        limit = self._limit(invocation)
        # Over the limit is decided from the recorded size, so a large artifact is never re-hashed for nothing.
        described = self._store.describe(invocation.context, artifact_id).artifact
        if (
            described is not None
            and described["availability"] == "available"
            and not may_fit_inline(described["media_type"], described["size_bytes"], limit)
        ):
            return ToolOutcome(Status.PARTIAL, result={"artifact": described, "omitted": True}, issues=[_OVER_LIMIT])
        try:
            async with self._store.deliver(invocation.context, artifact_id) as delivery:
                content = await self._content(delivery, limit)
                # Hashing and reading ran in worker threads that a revocation of the caller cannot interrupt;
                # the checkpoint delivers one that arrived meanwhile before anything is answered. What ended
                # the artifact meanwhile is then checked as a transfer checks it. A release by the owner does
                # not stop the answer, which reports the artifact as released (AD-435).
                await anyio.lowlevel.checkpoint()
                refused = self._store.delivery_refusal(invocation.context, delivery)
                if refused is not None:
                    return _failed(refused)
                if content is None:
                    result = {"artifact": delivery.current(), "omitted": True}
                    return ToolOutcome(Status.PARTIAL, result=result, issues=[_OVER_LIMIT])
                # A caller that went away (or a drain) gets no answer, and no delivery is counted for it.
                reason = invocation.cancellation.reason
                if reason is not None:
                    status, issue = cancellation_outcome(reason)
                    return ToolOutcome(status, issues=[issue])
                # Completing the delivery may shorten the artifact's life; the descriptor taken then reports
                # it as it stands at answer time, still available even when no grace is retained, or
                # released when its owner released it meanwhile.
                delivery.complete()
                descriptor = delivery.descriptor
        except ArtifactRefused as refused:
            return _failed(refused.issue)
        return ToolOutcome(Status.COMPLETED, result={"artifact": descriptor, "content": [content]})

    @staticmethod
    async def _content(delivery: Delivery, limit: int) -> dict[str, Any] | None:
        """The whole artifact as one ``Content`` item, or None when it does not fit ``limit``."""
        payload = await inline_payload(delivery, limit)
        if payload is None:
            return None
        item: dict[str, Any] = {
            "media_type": delivery.media_type,
            "locator": dict(_WHOLE),
            "processing": dict(_ORIGINAL_BYTES),
        }
        item["text" if isinstance(payload, InlineText) else "inline_base64"] = payload.value
        return item


@dataclass(frozen=True, slots=True)
class InlineText:
    """An artifact's whole bytes decoded as UTF-8."""

    value: str


@dataclass(frozen=True, slots=True)
class InlineBase64:
    """An artifact's whole bytes, base64 encoded."""

    value: str


async def inline_payload(delivery: Delivery, limit: int) -> InlineText | InlineBase64 | None:
    """The whole artifact as text or base64 within ``limit`` bytes, or None when it does not fit.

    A media type matching ``INLINE_TEXT_TYPES`` whose bytes decode as UTF-8 is
    returned as text and counted by its bytes; anything else is returned as
    base64 and counted by its encoded size.
    """
    if not may_fit_inline(delivery.media_type, delivery.size, limit):
        return None
    data = await delivery.read_all()
    if is_inline_text(delivery.media_type):
        try:
            return InlineText(data.decode("utf-8"))
        except UnicodeDecodeError:
            if _encoded_size(delivery.size) > limit:
                return None
    return InlineBase64(base64.b64encode(data).decode("ascii"))
