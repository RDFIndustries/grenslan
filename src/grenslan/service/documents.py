"""The core the inspection tools share: access, derivation, continuation and output bounds (TC-017, TC-051).

A tool names an artifact the caller may access, an original or a
representation derived from it, and is answered from the original's stored
representations, derived on first use and reused after (``Derivations``). A
context that may not fetch artifacts is refused before anything is read; an
unknown, another context's or a released artifact is not found. A continuation
token belongs to the caller, the tool, the request, the representation and the
position. Output is bounded by the lower of the caller's
``execution.max_output_bytes`` and the operator's output limits.

The ``web_*`` tools take the artifact as ``resource_uri`` and the
``document_*`` tools as ``artifact_uri``; both open it here.
"""

from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.representation import TRUNCATED
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.search.cursors import owner_of
from grenslan.service.artifacts import ArtifactStore, artifact_id_from_uri
from grenslan.service.citations import CitationIndex
from grenslan.service.context import InvocationContext
from grenslan.service.continuations import ContinuationState, ContinuationStore, fingerprint
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.locating import HeldText, excerpt_of, span_of
from grenslan.service.representations import Derivations, Derived

NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no artifact with this URI is available to this context", retryable=False)
NOT_RECEIVED = Issue(
    IssueCode.ACCESS_RESTRICTED,
    "this context may not fetch artifacts (artifact_get), so it cannot read captured content; nothing was read",
    retryable=False,
)
TOKEN_REFUSED = Issue(
    IssueCode.INVALID_REQUEST, "the continuation is unknown, expired or does not match this request", retryable=False
)
NOTHING_FITS = Issue(
    IssueCode.RESOURCE_LIMIT, "the output limit is too small for any of the content; raise it", retryable=False
)
TRUNCATED_ISSUE = Issue(IssueCode.RESOURCE_LIMIT, TRUNCATED + " The original remains available.", retryable=False)
TOKEN_SIZE = "cnt_" + "x" * 32
"""A stand-in as long as a real token, for sizing a page before its token is issued."""


def failed(issue: Issue) -> ToolOutcome:
    return ToolOutcome(Status.FAILED, issues=(issue,))


def output_size(result: Mapping[str, Any]) -> int:
    return len(json.dumps(result, ensure_ascii=False).encode("utf-8"))


def locator_wire(locator: pc.Locator) -> dict[str, Any]:
    """The public ``Locator`` for a provider-contract locator."""
    wire: dict[str, Any] = {}
    for item in dataclasses.fields(locator):
        value = getattr(locator, item.name)
        if value is None:
            continue
        if isinstance(value, pc.Range):
            value = {"start": value.start, "end": value.end}
        elif dataclasses.is_dataclass(value):
            value = {key: part for key, part in dataclasses.asdict(value).items() if part is not None}  # type: ignore[arg-type]
        wire[item.name] = value
    return wire


def certainty_wire(uncertain: bool, confidence: float | None, confidence_method: str | None) -> dict[str, Any]:
    """Return a text item's certainty fields (TC-051): `uncertain` only when true, the measure only when set."""
    wire: dict[str, Any] = {}
    if uncertain:
        wire["uncertain"] = True
    if confidence is not None and confidence_method is not None:
        wire["confidence"] = confidence
        wire["confidence_method"] = confidence_method
    return wire


def cell_wire(cell: pc.Cell) -> dict[str, Any]:
    wire: dict[str, Any] = {
        "row": cell.row,
        "column": cell.column,
        "value": cell.value,
        "value_type": cell.value_type,
    }
    if cell.formula is not None:
        wire["formula"] = cell.formula
    if cell.has_cached_value:
        wire["cached_value"] = cell.cached_value
    wire.update(
        {
            "row_span": cell.row_span,
            "column_span": cell.column_span,
            "header": cell.header,
            "uncertain": cell.uncertain,
            "locator": locator_wire(cell.locator),
        }
    )
    return wire


def table_wire(table: pc.Table, processing: Mapping[str, Any]) -> dict[str, Any]:
    wire: dict[str, Any] = {"locator": locator_wire(table.locator)}
    if table.title:
        wire["title"] = table.title
    if table.row_count is not None:
        wire["row_count"] = table.row_count
    if table.column_count is not None:
        wire["column_count"] = table.column_count
    wire["cells"] = [cell_wire(cell) for cell in table.cells]
    wire["processing"] = processing
    return wire


def coverage_wire(coverage: pc.Coverage) -> dict[str, Any]:
    wire: dict[str, Any] = {
        "complete": coverage.complete,
        "inspected": [locator_wire(item) for item in coverage.inspected],
        "omitted": [locator_wire(item) for item in coverage.omitted],
    }
    if coverage.description is not None:
        wire["description"] = coverage.description
    return wire


def fitted(build: Callable[[int], dict[str, Any]], wanted: int, limit: int) -> tuple[dict[str, Any], int] | None:
    """The result ``build`` makes for the largest count up to ``wanted`` that fits ``limit`` bytes, and that count.

    The count shrinks in proportion to the overrun until a result fits, then a binary search between that count and
    the smallest one known not to fit finds the largest that does. None when not even a count of one fits.
    """
    count = wanted
    too_large: int | None = None
    while True:
        result = build(count)
        size = output_size(result)
        if size <= limit:
            break
        too_large = count
        if count <= 1:
            return None
        count = max(1, min(count - 1, count * limit * 9 // (size * 10)))
    best = (result, count)
    low, high = count, too_large
    while high is not None and high - low > 1:
        middle = (low + high) // 2
        candidate = build(middle)
        if output_size(candidate) <= limit:
            best, low = (candidate, middle), middle
        else:
            high = middle
    return best


@dataclass(frozen=True, slots=True)
class Opened:
    """What a call inspects: the original's representations, the token it continues and its bounds."""

    derived: Derived
    original_id: str
    state: ContinuationState | None
    limit: int
    """The call's output limit in bytes."""
    caller_bound: bool
    """Whether the caller's own ``execution.max_output_bytes`` is what sets ``limit``."""
    max_items: int
    """The content instance's item limit, which bounds matches and links."""

    def start(self, default: int) -> int:
        return default if self.state is None else self.state.position

    def chain_start(self, default: int) -> int:
        return default if self.state is None else self.state.chain_start


class Inspection:
    """What the three tools share: access, derivation, continuation and output bounds."""

    def __init__(
        self,
        store: ArtifactStore,
        derivations: Derivations,
        continuations: ContinuationStore,
        providers: ProviderSet,
        limits: Mapping[str, Any],
        *,
        citations: CitationIndex | None = None,
        cites: Callable[[InvocationContext], bool] | None = None,
    ) -> None:
        """``limits`` is the operator's global provider limits. ``cites`` says whether a context may resolve
        citations (``citation_get`` permitted and in its profile); find matches carry citations only for such a
        context, made in ``citations``."""
        self.store = store
        self.citations = citations
        self.cites: Callable[[InvocationContext], bool] = cites or (lambda context: False)
        self._derivations = derivations
        self._continuations = continuations
        self._providers = providers
        self._max_output_bytes = int(limits["max_output_bytes"])
        self._timeout_seconds = int(limits["timeout_ms"]) / 1000

    def cite(self, invocation: Invocation, held: HeldText, match: dict[str, Any], *, preview: bool = False) -> None:
        """Add to ``match`` the citation of its locator in ``held``, when the caller may resolve citations and the
        locator names text there (TC-038). A ``preview`` is the citation as it would be answered, the same size, but
        made and kept by nothing: for measuring an answer before it is chosen."""
        if self.citations is None or not self.cites(invocation.context):
            return
        span = span_of(held, match["locator"])
        if span is None:
            return
        make = self.citations.preview if preview else self.citations.mint
        citation = make(invocation.context, held, match["locator"], excerpt_of(held, span))
        if citation is not None:
            match["citation"] = citation

    def timeout(self, invocation: Invocation) -> float:
        """The seconds left for ``invocation``: its own deadline, or the operator's timeout."""
        if invocation.deadline is None:
            return self._timeout_seconds
        return max(0.0, invocation.deadline - time.monotonic())

    async def open(
        self, invocation: Invocation, *, uri_argument: str = "resource_uri", format: str | None = None
    ) -> Opened | ToolOutcome:
        """The original's stored representations, read as ``format`` when it is a DOCX or PPTX, with the token
        the call continues and its bounds."""
        context = invocation.context
        arguments = invocation.arguments
        if not self.store.fetchable(context):
            return failed(NOT_RECEIVED)
        artifact_id = artifact_id_from_uri(arguments[uri_argument])
        if artifact_id is None:
            return failed(NOT_FOUND)
        state: ContinuationState | None = None
        token = arguments.get("continuation")
        if token is not None:
            state = self._continuations.resolve(token, owner_of(context), invocation.tool, fingerprint(arguments))
            # A token belongs to one original and to the structured record it paged through; once that record has
            # ended, the token is refused before a new one is derived.
            if (
                state is None
                or state.original_id != self.store.original_of(context, artifact_id)
                or state.original_id != self.store.original_of(context, state.structured_id)
            ):
                return failed(TOKEN_REFUSED)
        derived = await self._derivations.representation(
            invocation, artifact_id, timeout=self.timeout(invocation), format=format
        )
        if isinstance(derived, Issue):
            return failed(derived)
        if state is not None and state.structured_id != derived.structured["artifact_id"]:
            return failed(TOKEN_REFUSED)
        original_id = str(derived.structured["parent_artifact_ids"][0])
        instance = self._providers.limits(str(derived.structured["processing"]["provider"]))
        operator = min(self._max_output_bytes, int(instance["max_output_bytes"]))
        requested = arguments.get("execution", {}).get("max_output_bytes")
        limit = operator if requested is None else min(int(requested), operator)
        return Opened(
            derived,
            original_id,
            state,
            limit,
            caller_bound=requested is not None and int(requested) < operator,
            max_items=int(instance["max_items"]),
        )

    def bounds(self, invocation: Invocation, provider_id: str) -> tuple[int, bool, int]:
        """The call's output limit, whether the caller's own bound set it, and the instance's item limit."""
        instance = self._providers.limits(provider_id)
        operator = min(self._max_output_bytes, int(instance["max_output_bytes"]))
        requested = invocation.arguments.get("execution", {}).get("max_output_bytes")
        limit = operator if requested is None else min(int(requested), operator)
        return limit, requested is not None and int(requested) < operator, int(instance["max_items"])

    def output_limit(self, invocation: Invocation) -> int:
        """The call's output limit for an answer no processor instance bounds: the operator's, or the caller's
        lower one."""
        requested = invocation.arguments.get("execution", {}).get("max_output_bytes")
        return self._max_output_bytes if requested is None else min(int(requested), self._max_output_bytes)

    def instance_limits(self, provider_id: str) -> Mapping[str, Any]:
        """The effective limits of the processor instance ``provider_id``."""
        return self._providers.limits(provider_id)

    def resume(self, invocation: Invocation, original_id: str) -> ContinuationState | Issue | None:
        """The paged state a call's continuation resumes, None without one, or the refusal of a token that does not
        belong to this original and request."""
        token = invocation.arguments.get("continuation")
        if token is None:
            return None
        state = self._continuations.resolve(
            token, owner_of(invocation.context), invocation.tool, fingerprint(invocation.arguments)
        )
        if state is None or state.original_id != original_id or state.structured_id != original_id:
            return TOKEN_REFUSED
        return state

    def resume_sheets(self, invocation: Invocation, original_id: str) -> ContinuationState | Issue | None:
        """The state a workbook call's continuation resumes, None without one, or the refusal of a token that does
        not belong to this original and request. The caller checks the sheet it resumes inside is still the one
        stored when the token was issued."""
        token = invocation.arguments.get("continuation")
        if token is None:
            return None
        state = self._continuations.resolve(
            token, owner_of(invocation.context), invocation.tool, fingerprint(invocation.arguments)
        )
        if state is None or state.original_id != original_id:
            return TOKEN_REFUSED
        return state

    def sheet_token(self, invocation: Invocation, original_id: str, structured_id: str, index: int, offset: int) -> str:
        """A token resuming a workbook at the ``index``-th selected sheet, ``offset`` into its text or items of the
        sheet representation ``structured_id``; the original's own ID when it resumes at a sheet's start."""
        return self._continuations.issue(
            ContinuationState(
                owner=owner_of(invocation.context),
                tool=invocation.tool,
                fingerprint=fingerprint(invocation.arguments),
                original_id=original_id,
                structured_id=structured_id,
                position=index,
                chain_start=offset,
            )
        )

    def page_token(self, invocation: Invocation, original_id: str, index: int, offset: int) -> str:
        """A token resuming a paged document at the ``index``-th selected page, ``offset`` into its text or items."""
        return self._continuations.issue(
            ContinuationState(
                owner=owner_of(invocation.context),
                tool=invocation.tool,
                fingerprint=fingerprint(invocation.arguments),
                original_id=original_id,
                structured_id=original_id,
                position=index,
                chain_start=offset,
            )
        )

    def token(self, invocation: Invocation, opened: Opened, position: int, chain_start: int) -> str:
        return self._continuations.issue(
            ContinuationState(
                owner=owner_of(invocation.context),
                tool=invocation.tool,
                fingerprint=fingerprint(invocation.arguments),
                original_id=opened.original_id,
                structured_id=str(opened.derived.structured["artifact_id"]),
                position=position,
                chain_start=chain_start,
            )
        )
