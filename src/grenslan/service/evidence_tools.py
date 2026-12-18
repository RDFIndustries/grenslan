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

__all__ = ["CitationGetHandler"]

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
