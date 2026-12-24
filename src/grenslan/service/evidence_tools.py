"""The evidence tools: ``citation_get`` (TC-038), ``quotation_verify`` (TC-041) and ``source_verify`` (TC-039,
TC-040), with the findings rules of TC-055.

None of them judges truth, reliability or authenticity. ``citation_get`` is a lightweight core operation: it reads
only text the service already holds and never asks a processor.
"""

from __future__ import annotations

import dataclasses
import difflib
from collections.abc import Mapping, Sequence
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.service.artifacts import artifact_id_from_uri
from grenslan.service.browser_capture import FRAME_DOM_METADATA
from grenslan.service.citations import CitationIndex
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_tools import wire_issues
from grenslan.service.documents import (
    NOT_FOUND,
    NOT_RECEIVED,
    NOTHING_FITS,
    TRUNCATED_ISSUE,
    Inspection,
    failed,
    fitted,
    locator_wire,
)
from grenslan.service.locating import HeldText, excerpt_of, span_of
from grenslan.service.representations import Derivations, Derived

__all__ = ["INTEGRITY_LIMITATION", "OBSERVATION_LIMITATION", "CitationGetHandler", "SourceVerifyHandler"]

INTEGRITY_LIMITATION = "Integrity compares bytes with a digest; it does not show that the content is authentic or true."
OBSERVATION_LIMITATION = (
    "An independent observation shows what the source returned at that time; it does not show which observation is "
    "correct."
)

_NO_SOURCE = Issue(IssueCode.NOT_FOUND, "no source with this ID is available to this context", retryable=False)
_NO_REFERENCE = Issue(IssueCode.NOT_FOUND, "no capture with this ID is available to this context", retryable=False)
_NOT_OPENED = Issue(
    IssueCode.ACCESS_RESTRICTED,
    "this context may not acquire URLs (web_open), so it cannot observe a source; nothing was acquired",
    retryable=False,
)
_NOT_OBSERVED = Issue(IssueCode.RETRIEVAL_FAILED, "the source could not be observed", retryable=False)
_TEXT_NOT_HELD = Issue(
    IssueCode.ARTIFACT_UNAVAILABLE,
    "differences are unavailable: the reference capture's text is no longer held",
    retryable=False,
)
_SAME_TEXT = Issue(
    IssueCode.INFORMATIONAL,
    "the original bytes changed but the extracted text is identical, so the change cannot be shown as text",
    retryable=False,
)
_NOWHERE = Issue(
    IssueCode.INVALID_REQUEST, "the locator names no text in this artifact's stored representation", retryable=False
)


class CitationGetHandler:
    """``citation_get``: a citation by its ID, or made for a locator in an artifact's held text (TC-038)."""

    def __init__(self, inspection: Inspection, derivations: Derivations, citations: CitationIndex) -> None:
        self._inspection = inspection
        self._derivations = derivations
        self._citations = citations

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        context = invocation.context
        arguments = invocation.arguments
        if not self._inspection.store.fetchable(context):
            return failed(NOT_RECEIVED)
        if "citation_id" in arguments:
            answer = self._citations.resolve(context, str(arguments["citation_id"]))
        else:
            artifact_id = artifact_id_from_uri(str(arguments["artifact_uri"]))
            if artifact_id is None:
                return failed(NOT_FOUND)
            locator: Mapping[str, Any] = arguments["locator"]
            held = await self._derivations.held(invocation, artifact_id, locator)
            if isinstance(held, Issue):
                return failed(held)
            answer = self._cited(invocation, held, locator)
        if isinstance(answer, Issue):
            return failed(answer)
        return ToolOutcome(Status.COMPLETED, result={"citation": answer})

    def _cited(self, invocation: Invocation, held: HeldText, locator: Mapping[str, Any]) -> dict[str, Any] | Issue:
        span = span_of(held, locator)
        if span is None:
            return _NOWHERE
        citation = self._citations.mint(invocation.context, held, locator, excerpt_of(held, span))
        return NOT_FOUND if citation is None else citation


class SourceVerifyHandler:
    """``source_verify``: retained bytes checked against a digest (``integrity``, TC-040), or the source observed
    again independently (``fresh``) and compared with an earlier capture (``compare``) (TC-039, TC-055)."""

    def __init__(self, inspection: Inspection, web_open: Any, derivations: Derivations) -> None:
        self._inspection = inspection
        self._web_open = web_open
        self._derivations = derivations

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        mode = str(invocation.arguments.get("mode", "fresh"))
        if mode == "integrity":
            return await self._integrity(invocation)
        return await self._observe(invocation, mode)

    async def _observe(self, invocation: Invocation, mode: str) -> ToolOutcome:
        """The source acquired again live, bypassing the retrieval cache and any shared acquisition in flight, and
        for ``compare`` set against the reference capture by the digest of each one's original bytes."""
        web_open = self._web_open
        if web_open is None or not web_open.receives(invocation):
            return failed(web_open.refusal if web_open is not None else NOT_RECEIVED)
        if not web_open.may_open(invocation):
            return failed(_NOT_OPENED)
        context = invocation.context
        store = self._inspection.store
        arguments = invocation.arguments
        url = arguments.get("url")
        if url is None:
            url = store.source_url(context, str(arguments["source_id"]))
            if url is None:
                return failed(_NO_SOURCE)
        reference = None
        route = "auto"
        if mode == "compare":
            reference = store.capture_record(context, str(arguments["reference_capture_id"]))
            if reference is None:
                return failed(_NO_REFERENCE)
            method = str(reference[0].get("method", "http"))
            route = "browser" if method == "browser" else "http"
            if not web_open.offers(invocation, route):
                message = (
                    f"the reference was captured over the {method} route, which is not available to this call; "
                    "captures over different routes are not compared"
                )
                inconclusive = {"mode": mode, "finding": "inconclusive", "reference_capture": reference[0]}
                issue = Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False)
                return ToolOutcome(Status.PARTIAL, result=inconclusive, issues=[issue])
        acquiring = dataclasses.replace(
            invocation,
            arguments={
                "url": url,
                "freshness": "fresh_independent",
                "route": route,
                "execution": arguments.get("execution", {}),
            },
        )
        async with web_open.open_pages(acquiring) as pages:
            item = await pages.open(0, str(url))
        retrieval = item.get("retrieval") or {}
        issues = wire_issues(item.get("issues", ()))
        original = _original_of(retrieval)
        if not retrieval.get("capture") or original is None:
            pages.release([item])
            pages.settle(None)
            unavailable: dict[str, Any] = {"mode": mode, "finding": "unavailable"}
            if reference is not None:
                unavailable["reference_capture"] = reference[0]
            return ToolOutcome(Status.PARTIAL, result=unavailable, issues=issues or [_NOT_OBSERVED])
        pages.settle([item])
        result: dict[str, Any] = {"mode": mode, "finding": "observed", "observation": retrieval}
        if reference is not None:
            reference_capture, reference_original = reference[0], _page_of(reference[1])
            result["reference_capture"] = reference_capture
            changed = original["sha256"] != reference_original["sha256"]
            result["finding"] = "changed" if changed else "identical"
            issues += self._compared(retrieval["capture"], reference_capture, reference_original)
            if arguments.get("include_differences"):
                differences, found = await self._differences(invocation, original, reference_original, changed=changed)
                issues += found
                if differences is not None:
                    fitting = fitted(
                        lambda count: {**result, "differences": differences[:count]},
                        len(differences),
                        self._inspection.output_limit(invocation),
                    )
                    if fitting is None:
                        issues.append(NOTHING_FITS)
                    else:
                        result, count = fitting
                        if count < len(differences):
                            issues.append(TRUNCATED_ISSUE)
        reduced = any(issue.code is not IssueCode.INFORMATIONAL for issue in issues)
        return ToolOutcome(Status.PARTIAL if reduced else Status.COMPLETED, result=result, issues=issues)

    @staticmethod
    def _compared(
        capture: Mapping[str, Any], reference_capture: Mapping[str, Any], reference_original: Mapping[str, Any]
    ) -> list[Issue]:
        """What qualifies a comparison: a reference whose bytes are gone, or a different final URL."""
        issues = []
        availability = reference_original.get("availability")
        if availability != "available":
            code = IssueCode.ARTIFACT_EXPIRED if availability == "expired" else IssueCode.ARTIFACT_UNAVAILABLE
            message = "the reference capture's bytes are no longer held; it is compared by its recorded digest"
            issues.append(Issue(code, message, retryable=False))
        before, after = reference_capture.get("final_url"), capture.get("final_url")
        if before is not None and after is not None and before != after:
            message = f"the source now ends at {after}; the reference capture ended at {before}"
            issues.append(Issue(IssueCode.INFORMATIONAL, message, retryable=False))
        return issues

    async def _differences(
        self,
        invocation: Invocation,
        original: Mapping[str, Any],
        reference_original: Mapping[str, Any],
        *,
        changed: bool,
    ) -> tuple[list[dict[str, Any]] | None, list[Issue]]:
        """The new observation's blocks that differ from the reference's, and an issue for each run of reference
        blocks no longer present; every difference is listed, none suppressed as insignificant."""
        new = await self._derivations.representation(
            invocation, str(original["artifact_id"]), timeout=self._inspection.timeout(invocation)
        )
        if isinstance(new, Issue):
            return None, [new]
        old: Derived | Issue = _TEXT_NOT_HELD
        if reference_original.get("availability") == "available":
            old = await self._derivations.representation(
                invocation, str(reference_original["artifact_id"]), timeout=self._inspection.timeout(invocation)
            )
        if isinstance(old, Issue):
            return None, [_TEXT_NOT_HELD]
        before = [block.text for block in old.representation.blocks]
        after = [block.text for block in new.representation.blocks]
        changes: list[dict[str, Any]] = []
        issues: list[Issue] = []
        matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
        for tag, first, last, start, end in matcher.get_opcodes():
            if tag in ("replace", "insert"):
                changes += [
                    {
                        "text": after[index],
                        "locator": locator_wire(new.representation.locator(index)),
                        "processing": new.text["processing"],
                    }
                    for index in range(start, end)
                ]
            if tag in ("replace", "delete") and last - first > (end - start if tag == "replace" else 0):
                removed = range(first + 1 + (end - start if tag == "replace" else 0), last + 1)
                named = (
                    f"paragraph {removed[0]} no longer appears"
                    if len(removed) == 1
                    else f"paragraphs {removed[0]}-{removed[-1]} no longer appear"
                )
                message = f"the reference capture's {named} in the source"
                issues.append(Issue(IssueCode.INFORMATIONAL, message, retryable=False))
        if changed and not changes and before == after:
            issues.append(_SAME_TEXT)
        return changes, issues

    async def _integrity(self, invocation: Invocation) -> ToolOutcome:
        """The artifact's retained bytes hashed now and compared with the caller's digest, else the recorded one."""
        context = invocation.context
        store = self._inspection.store
        if not store.fetchable(context):
            return failed(NOT_RECEIVED)
        artifact_id = artifact_id_from_uri(str(invocation.arguments["artifact_uri"]))
        rehashed = await store.rehash(context, artifact_id) if artifact_id is not None else None
        if rehashed is None or rehashed.issue is not None or rehashed.actual_sha256 is None:
            issue = NOT_FOUND if rehashed is None or rehashed.issue is None else rehashed.issue
            unavailable: dict[str, Any] = {"mode": "integrity", "finding": "unavailable"}
            if rehashed is not None and rehashed.descriptor is not None:
                unavailable["artifact"] = rehashed.descriptor
            return ToolOutcome(Status.PARTIAL, result=unavailable, issues=[issue])
        descriptor = rehashed.descriptor
        assert descriptor is not None  # noqa: S101 - a re-hash with a digest describes its artifact
        expected = str(invocation.arguments.get("expected_sha256") or descriptor["sha256"])
        result = {
            "mode": "integrity",
            "finding": "match" if rehashed.actual_sha256 == expected else "mismatch",
            "artifact": descriptor,
            "expected_sha256": expected,
            "actual_sha256": rehashed.actual_sha256,
        }
        return ToolOutcome(Status.COMPLETED, result=result)


def _is_page(artifact: Mapping[str, Any]) -> bool:
    """Whether ``artifact`` holds the page itself: not a frame's DOM, nor a screenshot of a rendered page."""
    metadata = artifact.get("metadata") or {}
    return (
        "frame_url" not in metadata
        and metadata != FRAME_DOM_METADATA
        and not str(artifact.get("media_type", "")).startswith("image/")
    )


def _original_of(retrieval: Mapping[str, Any]) -> dict[str, Any] | None:
    """The artifact a new observation's page was kept as: its original, or for a rendered page its HTML, the page
    rather than a frame or screenshot when there is one."""
    artifacts = [a for a in retrieval.get("artifacts", ()) if a["representation"] in ("original", "html")]
    pages = [a for a in artifacts if _is_page(a)] or artifacts
    return next((a for a in pages if a["representation"] == "original"), None) or next(iter(pages), None)


def _page_of(originals: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Of a reference capture's originals, live first, the one holding the page, as ``_original_of`` chooses for
    the new observation; its digest is recorded even after its bytes ended."""
    pages = [original for original in originals if _is_page(original)] or list(originals)
    return dict(pages[0])
