"""The ``native-text`` content provider: native text formats parsed in the confined parser worker (PC-039, PC-040).

It implements ``InspectProcessor``, ``ReadProcessor`` and ``FindProcessor``
for HTML, XHTML, plain text, Markdown, JSON, XML, CSV and TSV. The captured
bytes are read through the request's resource access, bounded by
``max_input_bytes`` before any worker starts, and parsed by
``grenslan.extraction.worker``, which detects the format by content; nothing
is parsed in the service process. Selection, reading and literal finding
run in the service over the worker's checked document
(``grenslan.extraction.representation``). At most the instance's
``max_concurrency`` workers run at once; the rest wait, until a slot frees,
the deadline passes or the request is cancelled. The provider makes no
network connection and takes no endpoint, credential or network scope.

Every failure is a result, never an exception: the worker's own reports, a
timeout, cancellation, a resource limit, a crash, a refused reply and a host
that cannot confine the worker each map to one adopted issue code. A
document the worker had to cut makes the result ``partial``; a read or find
that stops at the caller's own ``max_chars`` or ``max_matches`` is complete
as an operation, with incomplete coverage naming where the rest starts.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.metadata
import math
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from grenslan import __version__
from grenslan.extraction.detect import declared_format
from grenslan.extraction.protocol import FORMATS, PROTOCOL_VERSION
from grenslan.extraction.replies import Document, HostFailure, document_bytes
from grenslan.extraction.representation import Representation, Scope, SelectionError
from grenslan.extraction.worker import (
    ExtractionFailed,
    ExtractionUnavailable,
    WorkerLimits,
    confinement_problem,
    run_extraction,
)
from grenslan.providers.contract import (
    Capability,
    CapabilityDeclaration,
    ContentRequest,
    Coverage,
    FindRequest,
    FindResult,
    Heading,
    Health,
    Inspection,
    Issue,
    IssueCode,
    LifecycleContext,
    Limits,
    Link,
    Locator,
    Match,
    Metadata,
    Outcome,
    Passage,
    Processing,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    Range,
    ReadRequest,
    ReadResult,
    StructureNode,
)
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings

IMPLEMENTATION_ID = "native-text"
MANIFEST = Path(__file__).with_name("native_text.manifest.json")
SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
CAPABILITIES: tuple[Capability, ...] = ("content.inspect", "content.read", "content.find")
KNOWN_LIMITATIONS = (
    "HTML and XHTML: only the main content is processed, as Trafilatura finds it; navigation, footers and other "
    "boilerplate are left out.",
    "Links are reported as written; relative links are not resolved.",
    "Plain text, Markdown, CSV and TSV cannot be told apart by content; the declared media type chooses among them.",
    "CSV and TSV: the first row is taken as the header.",
    "XML: documents with a document type declaration are not processed, and paths use local names without namespaces.",
    "Find matches literal text only, with a query of at most 1,000 characters; regular expressions are not supported.",
    "Read returns the text representation, or the whole structured document as one staged JSON resource.",
    "A page's declared canonical URL is reported only in the structured representation, as the page's claim.",
)
SETTINGS_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}
# The parsing libraries whose versions decide what a capture's representation holds.
_PARSERS = ("trafilatura", "lxml", "markdown-it-py", "defusedxml")


@functools.cache
def processing_record() -> Processing:
    """How this processor makes representations: its own version, its protocol's and its parsers'.

    The worker runs from the same installation as the service, so these are the versions it parses with. A
    representation made under any other record is a different representation.
    """
    versions: tuple[tuple[str, str | int], ...] = (
        ("implementation_version", __version__),
        ("protocol", PROTOCOL_VERSION),
        *((name, importlib.metadata.version(name)) for name in _PARSERS),
    )
    return Processing(
        method="native", kind="deterministic", implementation_id=IMPLEMENTATION_ID, material_configuration=versions
    )


PROCESSING = processing_record()
STRUCTURED_MEDIA_TYPE = "application/json"

_HOST_FAILURES: dict[str, IssueCode] = {
    "malformed": "extraction_failed",
    "unsupported": "unsupported_capability",
    "limit": "resource_limit",
}
_WORKER_FAILURES: dict[str, tuple[Outcome, IssueCode]] = {
    "timeout": ("timed_out", "timeout"),
    "cancelled": ("cancelled", "cancelled"),
    "resource_limit": ("failed", "resource_limit"),
    "crashed": ("failed", "extraction_failed"),
    "protocol": ("failed", "extraction_failed"),
}
_TRUNCATED = "The content is larger than the output limit or holds a value longer than its bound; the rest is left out."
_LISTING = "The content has more links, containers, columns or headings than max_items; the rest is not listed."
_NOTHING = "The selection matches nothing in the content."
_SAME_FORMAT = frozenset({"html", "xhtml"})
# Case-insensitive matching costs time in proportion to the query's length at every position, so the query is bounded.
MAX_QUERY_CHARS = 1000


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data


def worker_limits(limits: Limits) -> WorkerLimits:
    """The bounds of one extraction from the request's effective limits."""
    return WorkerLimits(
        memory_bytes=limits.max_memory_bytes,
        cpu_seconds=max(1, math.ceil(limits.max_cpu_ms / 1000)),
        output_bytes=limits.max_output_bytes,
        input_bytes=limits.max_input_bytes,
        recursion=limits.max_recursion,
        items=limits.max_items,
    )


def _failed(outcome: Outcome, code: IssueCode, message: str) -> ProviderResult[Any]:
    return ProviderResult(outcome=outcome, value=None, issues=(Issue(code=code, message=message[:1000]),))


# The longest media type passed to the worker, as its type, subtype and charset.
MAX_MEDIA_TYPE_CHARS = 255


def _worker_media_type(media_type: str) -> str | None:
    """The media type's essence and charset, the only parts detection uses; None if longer than the bound."""
    essence, *parameters = media_type.split(";")
    kept = [essence.strip().lower()]
    for parameter in parameters:
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "charset":
            kept.append(f"charset={value.strip()}")
            break
    reduced = "; ".join(kept)
    return reduced if len(reduced) <= MAX_MEDIA_TYPE_CHARS else None


def _mismatch(document: Document, media_type: str) -> str | None:
    declared = declared_format(media_type)
    if declared is None or declared == document.format or {declared, document.format} <= _SAME_FORMAT:
        return None
    essence = media_type.split(";")[0].strip().lower()
    return f"The content is {document.format}, although it was declared as {essence}."


def _description(*notes: str | None) -> str | None:
    return " ".join(note for note in notes if note) or None


def _finished(value: Any, document: Document) -> ProviderResult[Any]:
    if document.truncated:
        return ProviderResult(
            outcome="partial", value=value, issues=(Issue(code="resource_limit", message=_TRUNCATED),)
        )
    return ProviderResult(outcome="completed", value=value)


def _structure(representation: Representation) -> tuple[list[StructureNode], tuple[StructureNode, ...]]:
    """The listed structure, bounded by max_items, and the counts that summarize it, which are always given."""
    document = representation.document
    nodes = [
        StructureNode(type="heading", locator=_section_locator(section.id, section.heading), label=section.heading)
        for section in representation.sections
    ]
    nodes += [
        StructureNode(type="code", locator=representation.locator(index), label=block.text.split("\n")[0][:200])
        for index, block in enumerate(representation.blocks)
        if block.kind == "code"
    ]
    nodes += [
        StructureNode(type="link", locator=representation.locator(link.block - 1), label=link.url)
        for link in document.links
    ]
    nodes += [
        StructureNode(
            type="path",
            locator=Locator(type="path", path=node.path) if node.path else Locator(type="whole"),
            label=node.path,
            count=node.count,
            value_type=node.type,
        )
        for node in document.nodes
    ]
    if document.format in ("csv", "tsv"):
        nodes += [StructureNode(type="column", locator=Locator(type="whole"), label=name) for name in document.columns]
        records = sum(1 for block in representation.blocks if block.kind == "record")
        return nodes, (StructureNode(type="record", locator=Locator(type="whole"), count=records),)
    if document.format == "text":
        count = len(representation.blocks)
        return nodes, (StructureNode(type="paragraph", locator=Locator(type="whole"), count=count),)
    return nodes, ()


def _section_locator(section: str, heading: str) -> Locator:
    return Locator(type="section", section=section, heading=heading)


def _inspection(representation: Representation, media_type: str, max_items: int) -> ProviderResult[Inspection]:
    document = representation.document
    structure, summary = _structure(representation)
    listing_cut = document.listing_truncated or len(structure) > max_items
    metadata = document.metadata
    inspection = Inspection(
        detected_format=document.format,  # type: ignore[arg-type]
        metadata=Metadata(
            title=metadata.get("title"),
            authors=(metadata["author"],) if "author" in metadata else (),
            published_at=metadata.get("date"),
            language=metadata.get("language"),
            description=metadata.get("description"),
            table_of_contents=tuple(
                Heading(
                    title=section.heading, locator=_section_locator(section.id, section.heading), level=section.level
                )
                for section in representation.sections[:max_items]
            ),
        ),
        coverage=Coverage(
            complete=not (document.truncated or listing_cut),
            inspected=(Locator(type="whole"),),
            description=_description(
                _TRUNCATED if document.truncated else None,
                _LISTING if listing_cut else None,
                _mismatch(document, media_type),
            ),
        ),
        structure=tuple(structure[:max_items]) + summary,
    )
    if document.truncated or listing_cut:
        message = _TRUNCATED if document.truncated else _LISTING
        return ProviderResult(
            outcome="partial", value=inspection, issues=(Issue(code="resource_limit", message=message),)
        )
    return ProviderResult(outcome="completed", value=inspection)


def _coverage(scope: Scope, following: int | None, document: Document, media_type: str) -> Coverage:
    omitted = (Locator(type="offset", character_range=Range(following, scope.end)),) if following is not None else ()
    return Coverage(
        complete=following is None and not document.truncated,
        inspected=(scope.locator,),
        omitted=omitted,
        description=_description(
            _NOTHING if not scope.blocks else None,
            _TRUNCATED if document.truncated else None,
            _mismatch(document, media_type),
        ),
    )


class NativeTextProvider:
    def __init__(self, max_concurrency: int, probe_limits: WorkerLimits) -> None:
        self._slots = asyncio.Semaphore(max_concurrency)
        self._probe_limits = probe_limits
        self._health = Health(state="ready")

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="content",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=tuple(
                CapabilityDeclaration(capability=capability, formats=FORMATS, limitations=KNOWN_LIMITATIONS)  # type: ignore[arg-type]
                for capability in CAPABILITIES
            ),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=IMPLEMENTATION_ID,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        problem = await confinement_problem(self._probe_limits, context.deadline_monotonic)
        if problem is None:
            self._health = Health(state="ready")
            return ProviderResult(outcome="completed", value=self._health)
        issue = Issue(code="provider_unavailable", message=problem)
        self._health = Health(state="unavailable", unavailable_capabilities=CAPABILITIES, issues=(issue,))
        return ProviderResult(outcome="failed", value=self._health, issues=(issue,))

    async def health(self, context: LifecycleContext) -> Health:
        return self._health

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    async def inspect(self, request: ContentRequest, context: ProviderExecutionContext) -> ProviderResult[Inspection]:
        parsed = await self._parse(request, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        return _inspection(Representation.of(parsed), request.resource.media_type, context.limits.max_items)

    async def read(self, request: ReadRequest, context: ProviderExecutionContext) -> ProviderResult[ReadResult]:
        if request.representation == "structured":
            return await self._structured(request, context)
        if request.representation != "text":
            return _failed(
                "failed", "unsupported_capability", "this processor reads the text and structured representations only"
            )
        if request.content.continuation is not None:
            return _failed(
                "failed", "unsupported_capability", "this processor resumes a read by character_range, not continuation"
            )
        if request.max_chars is not None and request.max_chars < 1:
            return _failed("failed", "invalid_request", "max_chars must be at least 1")
        parsed = await self._parse(request.content, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        representation = Representation.of(parsed)
        try:
            scope = representation.select(request.content.selection)
        except SelectionError as error:
            return _failed("failed", "invalid_request", str(error))
        max_chars = request.max_chars or context.limits.max_output_bytes
        pieces, following = representation.read(scope, max_chars)
        read_blocks = {index for index, _, _ in pieces}
        result = ReadResult(
            passages=tuple(
                Passage(
                    locator=representation.locator(index, start, end),
                    processing=PROCESSING,
                    text=representation.text[start:end],
                )
                for index, start, end in pieces
            ),
            coverage=_coverage(scope, following, parsed, request.content.resource.media_type),
            links=tuple(
                Link(
                    original_url=link.url,
                    resolved_url=None,
                    relation="unknown",
                    anchor_text=link.text or None,
                    locator=representation.locator(link.block - 1),
                )
                for link in parsed.links
                if link.block - 1 in read_blocks
            ),
        )
        return _finished(result, parsed)

    async def find(self, request: FindRequest, context: ProviderExecutionContext) -> ProviderResult[FindResult]:
        if request.match_mode != "literal":
            return _failed("failed", "unsupported_capability", "this processor finds literal text only")
        if request.content.continuation is not None:
            return _failed(
                "failed", "unsupported_capability", "this processor resumes a find by character_range, not continuation"
            )
        if not 0 < len(request.query) <= MAX_QUERY_CHARS:
            return _failed("failed", "invalid_request", f"the query must be 1 to {MAX_QUERY_CHARS} characters")
        if request.max_matches < 1 or request.context_chars < 0:
            return _failed("failed", "invalid_request", "max_matches must be at least 1 and context_chars at least 0")
        parsed = await self._parse(request.content, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        representation = Representation.of(parsed)
        try:
            scope = representation.select(request.content.selection)
        except SelectionError as error:
            return _failed("failed", "invalid_request", str(error))
        found, following = representation.find(
            scope, request.query, request.case_sensitive, request.max_matches, request.context_chars
        )
        result = FindResult(
            matches=tuple(
                Match(
                    text=representation.text[item.start : item.end],
                    locator=representation.locator(item.block, item.start, item.end),
                    context_before=item.before or None,
                    context_after=item.after or None,
                )
                for item in found
            ),
            coverage=_coverage(scope, following, parsed, request.content.resource.media_type),
        )
        return _finished(result, parsed)

    async def _structured(self, request: ReadRequest, context: ProviderExecutionContext) -> ProviderResult[ReadResult]:
        """The whole validated document, staged as canonical JSON: the structured representation."""
        content = request.content
        if content.selection is not None or content.continuation is not None or request.max_chars is not None:
            return _failed(
                "failed", "invalid_request", "the structured representation is read whole, without a selection or bound"
            )
        parsed = await self._parse(content, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        try:
            staged = await context.resources.stage(_once(document_bytes(parsed)), STRUCTURED_MEDIA_TYPE)
        except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
            return _failed(
                "failed",
                "resource_limit",
                f"the structured representation could not be staged ({type(error).__name__})",
            )
        result = ReadResult(
            passages=(Passage(locator=Locator(type="whole"), processing=PROCESSING, staged=staged),),
            coverage=Coverage(
                complete=not parsed.truncated,
                inspected=(Locator(type="whole"),),
                description=_description(_TRUNCATED if parsed.truncated else None),
            ),
        )
        return _finished(result, parsed)

    async def _parse(
        self, request: ContentRequest, context: ProviderExecutionContext
    ) -> Document | ProviderResult[Any]:
        """The worker's document for the request's content, or the failed result that explains why there is none."""
        limits = worker_limits(context.limits)
        if request.resource.size_bytes > limits.input_bytes:
            return _failed("failed", "resource_limit", f"the content is larger than {limits.input_bytes} bytes")
        body = bytearray()
        try:
            async for chunk in context.resources.read(request.resource):
                body += chunk
                if len(body) > limits.input_bytes:
                    return _failed("failed", "resource_limit", f"the content is larger than {limits.input_bytes} bytes")
        except Exception as error:  # noqa: BLE001 - any failure of the request's own resource access is a result
            return _failed(
                "failed", "internal_error", f"the captured content could not be read ({type(error).__name__})"
            )
        media_type = _worker_media_type(request.resource.media_type)
        if media_type is None:
            return _failed(
                "failed", "invalid_request", f"the declared media type is longer than {MAX_MEDIA_TYPE_CHARS} characters"
            )
        try:
            await self._take_slot(context)
            try:
                reply = await run_extraction(
                    media_type,
                    request.resource.format,
                    bytes(body),
                    limits=limits,
                    deadline_monotonic=context.deadline_monotonic,
                    cancellation=context.cancellation,
                )
            finally:
                self._slots.release()
        except ExtractionUnavailable as error:
            return _failed("failed", "provider_unavailable", str(error))
        except ExtractionFailed as error:
            outcome, code = _WORKER_FAILURES[error.code]
            return _failed(outcome, code, str(error))
        if isinstance(reply, HostFailure):
            return _failed("failed", _HOST_FAILURES[reply.code], reply.message)
        return reply

    async def _take_slot(self, context: ProviderExecutionContext) -> None:
        """Wait for a worker slot, but no longer than the request's deadline or its cancellation."""
        acquiring = asyncio.ensure_future(self._slots.acquire())
        cancelled = asyncio.ensure_future(context.cancellation.wait())
        try:
            done, _ = await asyncio.wait(
                {acquiring, cancelled},
                timeout=max(0.0, context.deadline_monotonic - time.monotonic()),
                return_when="FIRST_COMPLETED",
            )
        finally:
            cancelled.cancel()
            acquiring.cancel()
            await asyncio.gather(acquiring, cancelled, return_exceptions=True)
        took = not acquiring.cancelled() and acquiring.exception() is None
        if took and cancelled not in done:
            return
        if took:
            self._slots.release()
        if cancelled in done:
            raise ExtractionFailed("cancelled", "the request was cancelled while waiting for a parser worker")
        raise ExtractionFailed("timeout", "no parser worker was free before the deadline")


def create(instance: InstanceSettings) -> NativeTextProvider:
    for field in ("endpoint", "credential_ref", "network_scope", "disclosure_scope"):
        if field in instance.settings:
            raise ConfigurationProblem(f"/{field}", "the native text processor makes no network connection")
    limits = instance.limits
    probe_limits = WorkerLimits(
        memory_bytes=int(limits["max_memory_bytes"]),
        cpu_seconds=max(1, math.ceil(int(limits["max_cpu_ms"]) / 1000)),
        output_bytes=int(limits["max_output_bytes"]),
        input_bytes=int(limits["max_input_bytes"]),
        recursion=int(limits["max_recursion"]),
        items=int(limits["max_items"]),
    )
    return NativeTextProvider(int(limits["max_concurrency"]), probe_limits)


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="content",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
