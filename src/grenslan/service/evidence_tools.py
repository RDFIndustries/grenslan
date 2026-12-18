"""The evidence tools: ``citation_get`` (TC-038), ``quotation_verify`` (TC-041) and ``source_verify`` (TC-039,
TC-040), with the findings rules of TC-055.

None of them judges truth, reliability or authenticity. ``citation_get`` is a lightweight core operation: it reads
only text the service already holds and never asks a processor.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.service.artifacts import artifact_id_from_uri
from grenslan.service.citations import CitationIndex
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.documents import NOT_FOUND, NOT_RECEIVED, Inspection, failed
from grenslan.service.locating import HeldText, excerpt_of, span_of
from grenslan.service.representations import Derivations

__all__ = ["INTEGRITY_LIMITATION", "OBSERVATION_LIMITATION", "CitationGetHandler", "SourceVerifyHandler"]

INTEGRITY_LIMITATION = "Integrity compares bytes with a digest; it does not show that the content is authentic or true."
OBSERVATION_LIMITATION = (
    "An independent observation shows what the source returned at that time; it does not show which observation is "
    "correct."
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
        message = f"source_verify {mode} mode is not available"
        return failed(Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False))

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
