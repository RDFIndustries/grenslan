"""Derived representations of captured originals, made once and then reused (TC-035, TC-051, AD-391, AD-437).

A caller names an artifact it may access: an original, or a representation
derived from one, which stands for its original. The first time a
representation of that original is needed, the configured content provider is
asked for the structured representation: the whole parsed document, staged as
canonical JSON. The service checks it with the same closed validator as a
parser worker's reply, then publishes it as the original's ``structured``
artifact and its text, built from the validated document, as the ``text``
artifact. Both name the original as their parent and carry the provider's
processing record.

Later calls find those artifacts by original, representation and processing
record, read the structured one back through the store, which checks its
digest, validate it again and rebuild the representation from it. They never
parse again, so offsets a caller holds keep resolving to the same text. Bytes
that no longer match their digest or no longer validate are an integrity
error, never a reason to re-parse. A text artifact released on its own is
published again from the stored document.

The provider runs under the operator's limits for its instance, never the
caller's, so every caller gets the same representation; each answer built on
it is bounded separately. The caller's deadline and cancellation bound the
provider's work. The provider can read only the one original being derived,
and stages into request-local storage removed when the derivation ends.
Concurrent first uses of one original by one owner derive once. A stored
representation is never given to a provider as input: nothing in a provider's
input would tell it apart from a captured page that imitates one.

A PDF is stored page by page (T-455): each page's ``structured`` and
``text`` artifacts carry the page and method in their processing record's
material configuration, so a page is derived once per method and reused
apart from the others. One provider call reads every page a request still
lacks; its reply is split by page, and a page the worker could not read is
answered with an issue for that page alone.

Reuse follows the serving instance's current record. Each instance's most recent processing record, per format
or page method, is what a lookup matches, so a representation made under any other record (another method,
page, sheet, provider version or set of OCR languages) is never answered for it. When the record changes, as when
``pdf-layout`` starts recognizing in other languages because another OCR instance serves, the first derivation
under the new record replaces it; a page made earlier is then derived again under the current record, as a new
artifact. Nothing is overwritten: an earlier artifact keeps resolving to its own bytes and record until it ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime
from typing import Any, TypeVar, cast

import anyio

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction.protocol import FORMATS, ProtocolViolation
from grenslan.extraction.replies import Block, Document, document_bytes, parse_reply
from grenslan.extraction.representation import Representation
from grenslan.providers import contract as pc
from grenslan.providers.registry import METHOD_BY_CAPABILITY
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.staging import RequestStaging, StagingIntegrityError
from grenslan.search.cursors import Owner, owner_of
from grenslan.service.artifacts import ArtifactRefused, ArtifactStore, Published, refusal_issue
from grenslan.service.context import InvocationContext
from grenslan.service.derived_reuse import STILL_DERIVING as _STILL_DERIVING
from grenslan.service.derived_reuse import DerivedReuse
from grenslan.service.dispatch import Invocation
from grenslan.service.locating import HeldText
from grenslan.service.ocr_frames import parse_frame

__all__ = ["Derivations", "Derived"]

_NOTHING_HELD = Issue(
    IssueCode.ARTIFACT_UNAVAILABLE, "no stored text of this artifact is held; read or find it first", retryable=False
)


def _material(descriptor: Mapping[str, Any]) -> dict[str, Any]:
    """A derived descriptor's material configuration, by name."""
    processing = descriptor.get("processing") or {}
    return {item["name"]: item["value"] for item in processing.get("material_configuration", ())}


_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")

STRUCTURED_MEDIA_TYPE = "application/json"
TEXT_MEDIA_TYPE = "text/plain"
_CAPABILITY = "content.read"
WHOLE_OFFICE = ("docx", "pptx")
"""The Office formats read whole into one representation; a workbook is read one sheet at a time."""
_RECOGNIZE = "ocr.recognize"
LAYOUT_IMPLEMENTATION = "pdf-layout"
LAYOUT_RETRY_SECONDS = 600
"""How long a page ``pdf-layout`` failed on is answered by ``pdf`` before layout is tried for it again."""
DEFAULT_PAGES_PER_CALL = 8
_FALLBACK_CODES = frozenset(
    {
        IssueCode.TIMEOUT,
        IssueCode.RESOURCE_LIMIT,
        IssueCode.EXTRACTION_FAILED,
        IssueCode.PROVIDER_UNAVAILABLE,
        IssueCode.INTERNAL_ERROR,
        IssueCode.INTERRUPTED,
    }
)
"""The failures of a layout conversion that ``pdf`` answers instead: the page itself may still be readable."""
_REMEMBERED_CODES = _FALLBACK_CODES - {IssueCode.PROVIDER_UNAVAILABLE, IssueCode.INTERRUPTED}
"""The fallbacks remembered for ``LAYOUT_RETRY_SECONDS``: failures of the page's own conversion. An unavailable or
interrupted worker says nothing about the page, so layout is tried again on the next call."""
LAYOUT_FAILURES_KEPT = 10_000
"""The most remembered layout failures; the oldest are forgotten first."""
_PARSED_KEPT = 8
_PARSED_MEMORY = 128 << 20
_RESIDENT_PER_BYTE = 6
"""How many validated documents are kept for reuse, and the memory they may take in all, estimated at
``_RESIDENT_PER_BYTE`` bytes of objects per stored byte (measured at about 5.2 for a large CSV)."""


@dataclass(frozen=True, slots=True)
class Derived:
    """An original's stored representations, the document they hold and the capture that observed the original."""

    structured: dict[str, Any]
    """The ``structured`` artifact's descriptor."""
    text: dict[str, Any]
    """The ``text`` artifact's descriptor."""
    document: Document
    representation: Representation
    capture: dict[str, Any]
    """The original's public ``Capture``."""
    issues: tuple[Issue, ...] = ()
    """Why the page was answered other than asked: a layout failure that ``pdf`` answered for."""

    def held(self) -> HeldText:
        """The stored text these representations hold, cited as the ``text`` artifact."""
        return HeldText(self.text, self.capture, self.representation)


IMAGE_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
TRANSFORM_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/tiff", "image/gif"})


@dataclass(frozen=True, slots=True)
class DerivedImage:
    """An image a processor made of an original, not yet checked or published."""

    data: bytes
    media_type: str
    locator: pc.Locator
    processing: dict[str, Any]
    """The public ``Processing`` record."""
    name: str | None


@dataclass(frozen=True, slots=True)
class MadeImages:
    """The images a processor made in one call, its coverage, and where its listing continues, if it does."""

    provider_id: str
    images: list[DerivedImage]
    coverage: pc.Coverage
    continuation: str | None


class _Cancellation:
    def __init__(self) -> None:
        self._event = asyncio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


class _Resources:
    """What a provider may touch while it derives: the one original, read through the store, and staging."""

    def __init__(
        self,
        store: ArtifactStore,
        context: InvocationContext,
        artifact_id: str,
        resource: pc.InputResource,
        staging: RequestStaging,
    ) -> None:
        self._store = store
        self._context = context
        self._artifact_id = artifact_id
        self._resource = resource
        self._staging = staging

    async def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        if resource != self._resource:
            raise PermissionError("only the original being derived can be read")
        async with self._store.deliver(self._context, self._artifact_id) as delivery:
            if delivery.sha256 != resource.sha256:
                raise PermissionError("the original changed while it was derived")
            async for chunk in delivery.chunks():
                yield chunk

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        return await self._staging.stage(chunks, media_type)


def _artifact(published: Published) -> dict[str, Any] | Issue:
    """A publish's descriptor, or its refusal: it carries exactly one."""
    return published.artifact if published.artifact is not None else cast(Issue, published.issue)


def _issue(code: str, message: str, provider: str | None = None, *, retryable: bool = False) -> Issue:
    return Issue(IssueCode(code), message, retryable=retryable, provider=provider)


def _provider_issues(result: pc.ProviderResult[Any], provider_id: str) -> tuple[Issue, ...]:
    """A successful result's issues, attributed to the provider that returned them."""
    return tuple(_issue(item.code, item.message, provider_id, retryable=item.retryable) for item in result.issues)


def _refusal(result: object, provider_id: str, processor: str) -> Issue:
    """Why a provider gave no usable value: its first issue, or that its result was invalid."""
    if isinstance(result, pc.ProviderResult) and result.issues:
        first = result.issues[0]
        return _issue(first.code, first.message, provider_id, retryable=bool(first.retryable))
    return _issue("internal_error", f"{processor} returned an invalid result", provider_id)


_PAGE_FAILURES = {
    "limit": ("resource_limit", False),
    "malformed": ("extraction_failed", False),
    "unsupported": ("invalid_request", False),
}
_NOT_FITTED = "the page did not fit the output limit with the pages read before it; ask for it again"


def split_pages(document: Document, pages: Sequence[int]) -> dict[int, Document | Issue]:
    """Each requested page of a multi-page reply as its own document, or the issue the worker reported for it.

    Blocks and tables are kept with their page, tables renumbered to the page's own blocks. When the reply was
    cut at the output limit, the last page it holds is marked truncated and the pages after it are not answered.
    """
    blocks: dict[int, list[int]] = {}
    for index, block in enumerate(document.blocks):
        if block.page is not None:
            blocks.setdefault(block.page, []).append(index)
    failures = {failure.page: failure for failure in document.page_failures}
    last = max(blocks, default=0)
    answers: dict[int, Document | Issue] = {}
    for page in pages:
        if (failure := failures.get(page)) is not None:
            code, retryable = _PAGE_FAILURES[failure.code]
            answers[page] = _issue(code, f"page {page}: {failure.message}", retryable=retryable)
            continue
        # Pages are read in ascending order, so a page before the last one with blocks was read, and is blank.
        if document.truncated and page > last:
            answers[page] = _issue("resource_limit", f"page {page}: {_NOT_FITTED}", retryable=True)
            continue
        indices = blocks.get(page, [])
        numbered = {index: position + 1 for position, index in enumerate(indices)}
        tables = tuple(
            replace(table, block=numbered[table.block - 1]) for table in document.tables if table.block - 1 in numbered
        )
        answers[page] = Document(
            format=document.format,
            metadata=dict(document.metadata),
            blocks=tuple(document.blocks[index] for index in indices),
            links=(),
            nodes=(),
            columns=(),
            truncated=document.truncated and page == last,
            listing_truncated=document.listing_truncated,
            tables=tables,
            page=page,
        )
    return answers


def page_processing(processing: dict[str, Any], page: int, method: str) -> dict[str, Any]:
    """The processing record of one page's representation: the provider's, with the page and method added."""
    material = [
        *processing["material_configuration"],
        {"name": "page", "value": page},
        {"name": "method", "value": method},
    ]
    return {**processing, "material_configuration": material}


def sheet_processing(processing: dict[str, Any], name: str) -> dict[str, Any]:
    """The processing record of one sheet's representation: its workbook's, with the sheet's name added."""
    return {
        **processing,
        "material_configuration": [*processing["material_configuration"], {"name": "sheet", "value": name}],
    }


def _timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def public_processing(record: pc.Processing, provider_id: str, performed_at: float) -> dict[str, Any]:
    """The public ``Processing`` for a provider's record, attributed to the instance that made it.

    A model's name and version, its use for OCR and a translation's target language are stated when the record
    carries them, as generated and model-assisted output requires (TC-057).
    """
    processing: dict[str, Any] = {
        "method": record.method,
        "kind": record.kind,
        "provider": provider_id,
        "performed_at": _timestamp(performed_at),
        "material_configuration": [{"name": name, "value": value} for name, value in record.material_configuration],
    }
    if record.model is not None:
        processing["model"] = record.model
    if record.model_version is not None:
        processing["model_version"] = record.model_version
    if record.model_assisted:
        processing["model_assisted"] = True
    if record.target_language is not None:
        processing["target_language"] = record.target_language
    return processing


class Derivations:
    """Derives and reuses the representations of captured originals in one artifact store."""

    def __init__(
        self,
        store: ArtifactStore,
        providers: ProviderSet,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._providers = providers
        self._clock = clock
        self._wall = wall
        store.add_blob_end_listener(self._bytes_ended)
        self.reuse = DerivedReuse(store)
        """The answers of the render, media, transform and image OCR producers each owner may have again."""
        self._locks: dict[tuple[Owner, str], tuple[asyncio.Lock, list[int]]] = {}
        self._records: dict[tuple[str, str | None], dict[str, Any]] = {}
        self._layout_failures: dict[tuple[Owner, str, int], tuple[float, Issue]] = {}
        """Pages ``pdf-layout`` failed on, by owner, original digest and page: when, and the failure."""
        self._page_records: dict[tuple[str, str], dict[str, Any]] = {}
        """The record each instance last reported for a page method, by instance and method."""
        self._parsed: OrderedDict[tuple[str, str], tuple[Document, Representation, int]] = OrderedDict()
        """Recently used validated documents by instance and digest: a reuse reads and verifies the stored bytes,
        but does not validate and index them again."""
        self._parsed_from: dict[tuple[str, str], set[str]] = {}
        """The handles of the stored bytes each kept document was read from: it is forgotten when the last of
        them ends, so released or expired content does not stay in memory."""
        """The processing record each provider instance last reported, by instance and, for a processor that reads
        Office content, the format it read: what a reuse looks up. A sheet's record is its workbook's, with the
        sheet's name added (``sheet_processing``).

        Artifacts do not outlive the process, and neither do the parser versions a process loaded, so a record
        stays current for every artifact it could find."""

    async def representation(
        self, invocation: Invocation, artifact_id: str, *, timeout: float, format: str | None = None
    ) -> Derived | Issue:
        """The stored representations of the original ``artifact_id`` stands for, deriving them on first use.

        With ``format`` a DOCX or PPTX, the processors that read it are asked, and it is read as that format;
        otherwise the processors that read text formats whole are.
        """
        context = invocation.context
        original_id = self._store.original_of(context, artifact_id)
        if original_id is None:
            issue = self._store.describe(context, artifact_id).issue
            return issue if issue is not None else _issue("not_found", "no artifact with this URI is available")
        key = (owner_of(context), original_id)
        async with self._held(key, timeout) as left:
            if left is None:
                return _STILL_DERIVING
            return await self._representation(invocation, original_id, left, format)

    @contextlib.asynccontextmanager
    async def _held(self, key: tuple[Owner, str], timeout: float) -> AsyncIterator[float | None]:
        """Hold the lock of one owner's original while the block runs, so a request waits for an identical one no
        longer than its own deadline. Yields the seconds of ``timeout`` the wait left, for the derivation, or None
        when ``timeout`` passed first."""
        lock, waiting = self._locks.setdefault(key, (asyncio.Lock(), [0]))
        waiting[0] += 1
        try:
            ends = time.monotonic() + max(timeout, 0)
            try:
                async with asyncio.timeout(max(timeout, 0)):
                    await lock.acquire()
            except TimeoutError:
                yield None
                return
            try:
                yield max(0.0, ends - time.monotonic())
            finally:
                lock.release()
        finally:
            waiting[0] -= 1
            if waiting[0] == 0:
                del self._locks[key]

    def _text_readers(self, providers: Sequence[str]) -> list[str]:
        """The processors among ``providers`` that read text formats whole: a page reader is not one."""
        return [
            provider_id
            for provider_id in providers
            if any(self._declares_format(provider_id, _CAPABILITY, format) for format in FORMATS)
        ]

    async def _representation(
        self, invocation: Invocation, original_id: str, timeout: float, format: str | None
    ) -> Derived | Issue:
        if format in WHOLE_OFFICE:
            eligible, declaring = self.serving(_CAPABILITY, format)
            candidates = list(eligible)
            reusable = candidates[:1] or list(declaring)
        else:
            candidates = self._text_readers(self._providers.eligible("content", _CAPABILITY))
            # Reuse never calls the provider, so a stored representation is answered while its instance is
            # unavailable; with none eligible, any enabled instance that declares the capability may have made one.
            reusable = candidates[:1] or self._text_readers(self._providers.declaring("content", _CAPABILITY))
        context = invocation.context
        for provider_id in reusable:
            record = self._records.get((provider_id, format))
            if record is None:
                continue
            structured = self._store.derived_of(context, original_id, "structured", record)
            if structured is not None:
                return await self._reuse(invocation, original_id, structured, provider_id)
        if not candidates:
            if format in WHOLE_OFFICE and not reusable:
                return _issue("unsupported_capability", f"no configured content processor reads {format} content")
            return _issue("provider_unavailable", "no content processor is available", retryable=True)
        return await self._derive(invocation, original_id, candidates[0], timeout, format)

    async def _reuse(
        self, invocation: Invocation, original_id: str, structured: dict[str, Any], provider_id: str
    ) -> Derived | Issue:
        """The representation rebuilt from the stored structured artifact, its text artifact published again if
        it was released."""
        context = invocation.context
        try:
            async with self._store.deliver(context, structured["artifact_id"]) as delivery:
                raw = await delivery.read_all()
        except ArtifactRefused as refused:
            return refused.issue
        # Delivery verified the bytes against the recorded digest, so a document parsed from that digest before
        # is this one.
        handle = self._store.blob_of(context, structured["artifact_id"])
        parsed = self._parsed_of(raw, provider_id, str(structured["sha256"]), handle)
        if parsed is None:
            return _issue("integrity_error", "the stored structured representation no longer validates")
        document, representation = parsed
        text = self._store.derived_of(context, original_id, "text", structured["processing"])
        if text is None:
            published = await self._store.publish_derived(
                invocation,
                original_id,
                representation.text.encode("utf-8"),
                representation="text",
                media_type=TEXT_MEDIA_TYPE,
                processing=structured["processing"],
            )
            republished = _artifact(published)
            if isinstance(republished, Issue):
                return republished
            return self._derived(context, original_id, structured, republished, document, representation)
        return self._derived(context, original_id, structured, text, document, representation)

    async def _derive(
        self, invocation: Invocation, original_id: str, provider_id: str, timeout: float, format: str | None = None
    ) -> Derived | Issue:
        context = invocation.context
        described = self._store.describe(context, original_id)
        found = described.artifact
        if found is None:
            return described.issue or _issue("not_found", "no artifact with this URI is available to this context")
        if found["availability"] != "available":
            # An original that expired or was found damaged is answered as it ended.
            return refusal_issue(found["availability"]) or _issue(
                "artifact_unavailable", "the original is no longer available"
            )
        limits = self._providers.limits(provider_id)
        resource = pc.InputResource(
            handle="original_" + secrets.token_urlsafe(8),
            media_type=found["media_type"],
            size_bytes=found["size_bytes"],
            sha256=found["sha256"],
            format=format,  # type: ignore[arg-type]
        )
        async with RequestStaging(max_temp_bytes=int(limits["max_temp_bytes"])) as staging:
            answer = await self._ask(
                invocation, original_id, provider_id, resource, staging, timeout, pc.ContentRequest(resource=resource)
            )
            if isinstance(answer, Issue):
                return answer
            raw, record = answer
        document = self._validated(raw, provider_id)
        if document is None or (format is not None and document.format != format):
            _LOGGER.warning("provider %s: the structured representation does not validate", provider_id)
            return _issue("internal_error", "the content processor returned an invalid result", provider_id)
        processing = public_processing(record, provider_id, self._wall())
        self._records[(provider_id, format)] = {
            name: value for name, value in processing.items() if name != "performed_at"
        }
        published = await self._store.publish_derived(
            invocation,
            original_id,
            raw,
            representation="structured",
            media_type=STRUCTURED_MEDIA_TYPE,
            processing=processing,
        )
        structured = _artifact(published)
        if isinstance(structured, Issue):
            return structured
        representation = Representation.of(document)
        self._keep(
            (provider_id, str(structured["sha256"])),
            (document, representation),
            len(raw),
            self._store.blob_of(context, structured["artifact_id"]),
        )
        text: dict[str, Any] | Issue | None = self._store.derived_of(context, original_id, "text", processing)
        if text is None:
            published = await self._store.publish_derived(
                invocation,
                original_id,
                representation.text.encode("utf-8"),
                representation="text",
                media_type=TEXT_MEDIA_TYPE,
                processing=processing,
            )
            text = _artifact(published)
            if isinstance(text, Issue):
                # A structured representation without its text is not kept: the next use derives both.
                self._store.release(context, structured["artifact_id"])
                return text
        if isinstance(text, Issue):
            return text
        return self._derived(context, original_id, structured, text, document, representation)

    async def _ask(
        self,
        invocation: Invocation,
        original_id: str,
        provider_id: str,
        resource: pc.InputResource,
        staging: RequestStaging,
        timeout: float,
        content: pc.ContentRequest,
    ) -> tuple[bytes, pc.Processing] | Issue:
        """The provider's structured representation of ``content``, as staged bytes and its processing record."""
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            return _issue("provider_unavailable", "the content processor is not available", provider_id, retryable=True)
        limits = self._providers.limits(provider_id)
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        execution = self._execution(invocation, original_id, provider_id, resource, staging, seconds, cancellation)
        request = pc.ReadRequest(content=content, representation="structured")
        result: object = None
        with anyio.move_on_after(seconds) as scope:
            try:
                result = await provider.read(request, execution)
            except anyio.get_cancelled_exc_class():
                cancellation.cancel()
                raise
            except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                _LOGGER.warning("provider %s: a structured read failed (%s)", provider_id, type(error).__name__)
                return _issue("internal_error", "the content processor failed", provider_id)
        if scope.cancelled_caught:
            cancellation.cancel()
            return _issue("timeout", "the content processor did not answer in time", provider_id, retryable=True)
        kinds = ("ocr",) if content.method == "ocr" else ("deterministic",)
        return self._accepted(result, provider_id, staging, int(limits["max_output_bytes"]), kinds)

    async def _recognize(
        self,
        invocation: Invocation,
        original_id: str,
        provider_id: str,
        resource: pc.InputResource,
        staging: RequestStaging,
        timeout: float,
        pages: list[int],
    ) -> tuple[bytes, pc.Processing] | Issue:
        """The OCR provider's recognition of ``pages``, as a structured PDF document and its processing record."""
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            return _issue("provider_unavailable", "the OCR processor is not available", provider_id, retryable=True)
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        execution = self._execution(invocation, original_id, provider_id, resource, staging, seconds, cancellation)
        request = pc.OCRRequest(resource=resource, selection=pc.Selection(pages=tuple(pages)))
        result: object = None
        with anyio.move_on_after(seconds) as scope:
            try:
                result = await provider.recognize(request, execution)
            except anyio.get_cancelled_exc_class():
                cancellation.cancel()
                raise
            except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                _LOGGER.warning("provider %s: recognition failed (%s)", provider_id, type(error).__name__)
                return _issue("internal_error", "the OCR processor failed", provider_id)
        if scope.cancelled_caught:
            cancellation.cancel()
            return _issue("timeout", "the OCR processor did not answer in time", provider_id, retryable=True)
        return self._recognized(result, provider_id, pages)

    def _recognized(self, result: object, provider_id: str, pages: list[int]) -> tuple[bytes, pc.Processing] | Issue:
        """An OCR provider's result for ``pages`` as the bytes of a structured PDF document, or why it is refused."""
        invalid = _issue("internal_error", "the OCR processor returned an invalid result", provider_id)
        if not isinstance(result, pc.ProviderResult):
            return invalid
        if result.outcome not in ("completed", "partial"):
            if not result.issues:
                return invalid
            first = result.issues[0]
            return Issue(IssueCode(first.code), first.message, retryable=first.retryable, provider=provider_id)
        value = result.value
        if not isinstance(value, pc.OCRResult) or value.processing.kind != "ocr":
            return invalid
        blocks: list[Block] = []
        for block in value.blocks:
            locator = block.locator
            if locator.type != "page" or locator.page not in pages:
                return invalid
            region = locator.region
            if region is not None and region.coordinate_space != "points":
                return invalid
            blocks.append(
                Block(
                    "paragraph",
                    block.text,
                    page=locator.page,
                    region=(region.x, region.y, region.width, region.height) if region is not None else None,
                    source="ocr",
                    confidence=block.confidence,
                    uncertain=True,
                )
            )
        document = Document(
            "pdf",
            {},
            tuple(blocks),
            (),
            (),
            (),
            not value.coverage.complete,
            page=pages[0] if len(pages) == 1 else None,
        )
        try:
            raw = document_bytes(document)
        except ProtocolViolation, ValueError:
            return invalid
        if len(raw) > int(self._providers.limits(provider_id)["max_output_bytes"]):
            return _issue("resource_limit", "the recognized text is larger than the output limit", provider_id)
        return raw, value.processing

    def _execution(
        self,
        invocation: Invocation,
        original_id: str,
        provider_id: str,
        resource: pc.InputResource,
        staging: RequestStaging,
        seconds: float,
        cancellation: _Cancellation,
    ) -> pc.ProviderExecutionContext:
        limits = self._providers.limits(provider_id)
        return pc.ProviderExecutionContext(
            request_id=invocation.request_id,
            operation_id=None,
            provider_id=provider_id,
            deadline_monotonic=self._clock() + seconds,
            limits=pc.Limits(**{item.name: int(limits[item.name]) for item in fields(pc.Limits)}),
            budget_handle=invocation.request_id,
            resource_scope=(resource,),
            resources=_Resources(self._store, invocation.context, original_id, resource, staging),
            cancellation=cancellation,
            network_scope_id=provider_id,
            disclosure_scope_id=provider_id,
        )

    async def pages(
        self,
        invocation: Invocation,
        artifact_id: str,
        pages: Sequence[int],
        *,
        method: str,
        timeout: float,
        ocr_provider: str | None = None,
    ) -> list[Derived | Issue]:
        """The stored representations of ``pages`` (one-based) of the PDF ``artifact_id`` stands for, read by
        ``method``, in the order asked: each page stored is reused, and the rest are derived in one call.
        ``method: "ocr"`` is recognition by an OCR provider: ``ocr_provider`` when named, else the first serving."""
        context = invocation.context
        original_id = self._store.original_of(context, artifact_id)
        if original_id is None:
            issue = self._store.describe(context, artifact_id).issue
            missing = issue if issue is not None else _issue("not_found", "no artifact with this URI is available")
            return [missing for _ in pages]
        key = (owner_of(context), original_id)
        async with self._held(key, timeout) as left:
            if left is None:
                return [_STILL_DERIVING for _ in pages]
            return await self._pages(invocation, original_id, list(pages), method, left, ocr_provider)

    async def _pages(
        self,
        invocation: Invocation,
        original_id: str,
        pages: list[int],
        method: str,
        timeout: float,
        ocr_provider: str | None = None,
    ) -> list[Derived | Issue]:
        context = invocation.context
        if ocr_provider is not None and method == "ocr":
            eligible, declaring = self.ocr_serving("pdf", ocr_provider)
        else:
            eligible, declaring = self._page_readers(method)
        answers: dict[int, Derived | Issue] = {}
        for provider_id in eligible[:1] or declaring:
            record = self._page_records.get((provider_id, method))
            if record is None:
                continue
            for page in pages:
                if page in answers:
                    continue
                stored = self._store.derived_of(
                    context, original_id, "structured", page_processing(record, page, method)
                )
                if stored is not None:
                    answers[page] = await self._reuse(invocation, original_id, stored, provider_id)
        missing = [page for page in pages if page not in answers]
        if missing:
            if not eligible:
                processor = "OCR processor recognizes" if method == "ocr" else "content processor reads"
                unavailable = _issue(
                    "provider_unavailable" if declaring else "unsupported_capability",
                    f"no {processor} PDF pages" if not declaring else f"no {processor} PDF pages now",
                    retryable=bool(declaring),
                )
                answers.update((page, unavailable) for page in missing)
            else:
                answers.update(await self._derive_pages(invocation, original_id, eligible[0], missing, method, timeout))
        return [answers[page] for page in pages]

    async def sheets(
        self, invocation: Invocation, artifact_id: str, names: Sequence[str], *, timeout: float
    ) -> list[Derived | Issue]:
        """The stored representations of the named sheets of the XLSX ``artifact_id`` stands for, in the order
        asked: each sheet stored is reused, and each other is derived by its own read."""
        context = invocation.context
        original_id = self._store.original_of(context, artifact_id)
        if original_id is None:
            issue = self._store.describe(context, artifact_id).issue
            missing = issue if issue is not None else _issue("not_found", "no artifact with this URI is available")
            return [missing for _ in names]
        key = (owner_of(context), original_id)
        async with self._held(key, timeout) as left:
            if left is None:
                return [_STILL_DERIVING for _ in names]
            return [await self._sheet(invocation, original_id, name, left) for name in names]

    async def _sheet(self, invocation: Invocation, original_id: str, name: str, timeout: float) -> Derived | Issue:
        context = invocation.context
        eligible, declaring = self.serving(_CAPABILITY, "xlsx")
        for provider_id in eligible[:1] or declaring:
            record = self._records.get((provider_id, "xlsx"))
            if record is None:
                continue
            stored = self._store.derived_of(context, original_id, "structured", sheet_processing(record, name))
            if stored is not None:
                return await self._reuse(invocation, original_id, stored, provider_id)
        if not eligible:
            if declaring:
                return _issue("provider_unavailable", "no content processor reads XLSX sheets now", retryable=True)
            return _issue("unsupported_capability", "no configured content processor reads xlsx content")
        provider_id = eligible[0]
        described = self._store.describe(context, original_id)
        found = described.artifact
        if found is None or found["availability"] != "available":
            ended = described.issue if found is None else refusal_issue(found["availability"])
            return ended or _issue("artifact_unavailable", "the original is no longer available")
        limits = self._providers.limits(provider_id)
        resource = pc.InputResource(
            handle="original_" + secrets.token_urlsafe(8),
            media_type=found["media_type"],
            size_bytes=found["size_bytes"],
            sha256=found["sha256"],
            format="xlsx",
        )
        content = pc.ContentRequest(resource=resource, selection=pc.Selection(sheet=name))
        async with RequestStaging(max_temp_bytes=int(limits["max_temp_bytes"])) as staging:
            answer = await self._ask(invocation, original_id, provider_id, resource, staging, timeout, content)
        if isinstance(answer, Issue):
            return answer
        raw, made = answer
        document = self._validated(raw, provider_id)
        processing = public_processing(made, provider_id, self._wall())
        material = processing["material_configuration"]
        if (
            document is None
            or document.format != "xlsx"
            or not material
            or material[-1] != {"name": "sheet", "value": name}
            or any(block.sheet not in (None, name) for block in document.blocks)
        ):
            _LOGGER.warning("provider %s: the sheet's structured representation does not validate", provider_id)
            return _issue("internal_error", "the content processor returned an invalid result", provider_id)
        self._records[(provider_id, "xlsx")] = {
            **{field: value for field, value in processing.items() if field != "performed_at"},
            "material_configuration": material[:-1],
        }
        return await self._publish_page(invocation, original_id, provider_id, document, processing)

    def model_assisted_ocr(self, format: str) -> tuple[str, ...]:
        """The configured model-assisted OCR instances that recognize ``format``, in route order."""
        return tuple(
            provider_id
            for provider_id in self._providers.declaring("ocr", _RECOGNIZE)
            if self._model_assisted(provider_id) and self._declares_format(provider_id, _RECOGNIZE, format)
        )

    def _model_assisted(self, provider_id: str) -> bool:
        description = self._providers.description(provider_id)
        return description is not None and any(
            declaration.capability == _RECOGNIZE and declaration.model_assisted
            for declaration in description.capabilities
        )

    def _is_layout(self, provider_id: str) -> bool:
        description = self._providers.description(provider_id)
        return description is not None and description.implementation_id == LAYOUT_IMPLEMENTATION

    def _page_readers(self, method: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The processors that read PDF pages by ``method``: the OCR providers for ``ocr``, ``pdf-layout`` for
        ``layout``, and the other content processors otherwise; those eligible now, then all."""
        if method == "ocr":
            eligible, declaring = self.ocr_serving("pdf")
            return eligible, declaring
        eligible, declaring = self.serving(_CAPABILITY, "pdf")
        layout = method == "layout"
        return (
            tuple(provider_id for provider_id in eligible if self._is_layout(provider_id) == layout),
            tuple(provider_id for provider_id in declaring if self._is_layout(provider_id) == layout),
        )

    def layout_declared(self) -> tuple[str, ...]:
        """The configured ``pdf-layout`` instances, whether or not they are serving now."""
        return self._page_readers("layout")[1]

    def layout_reader(self) -> Any | None:
        """The ``pdf-layout`` instance that would read PDF pages now, configured with the OCR languages of the
        ``tesseract`` instance that serves recognition; None when no layout instance is serving."""
        eligible, _ = self._page_readers("layout")
        if not eligible:
            return None
        try:
            reader = self._providers.provider(eligible[0])
        except LookupError:
            return None
        reader.use_ocr(self.ocr_languages())
        return reader

    def ocr_languages(self) -> tuple[str, ...] | None:
        """The languages of the OCR instance serving recognition now, or None when none is."""
        for provider_id in self.ocr_serving("pdf")[0]:
            try:
                languages = getattr(self._providers.provider(provider_id), "languages", None)
            except LookupError:
                continue
            if languages:
                return tuple(languages)
        return None

    def pages_per_call(self) -> int:
        """The most pages one call derives: the serving layout instance's own limit, or ``DEFAULT_PAGES_PER_CALL``."""
        reader = self.layout_reader()
        return int(reader.page_limit) if reader is not None else DEFAULT_PAGES_PER_CALL

    async def auto_pages(
        self,
        invocation: Invocation,
        artifact_id: str,
        pages: Sequence[int],
        fallback: Callable[[int], str],
        *,
        timeout: float,
    ) -> list[Derived | Issue]:
        """``pages`` read by ``pdf-layout``; a page it failed on, now or in the last ``LAYOUT_RETRY_SECONDS``, is
        answered by ``pdf`` by the page's ``fallback`` method, carrying the layout failure as its issue."""
        context = invocation.context
        described = self._store.describe(context, artifact_id).artifact
        digest = str(described["sha256"]) if described is not None else artifact_id
        owner = owner_of(context)
        now = self._clock()
        for key in [key for key, (when, _) in self._layout_failures.items() if now - when >= LAYOUT_RETRY_SECONDS]:
            del self._layout_failures[key]
        remembered: dict[int, Issue] = {}
        for page in pages:
            failure = self._layout_failures.get((owner, digest, page))
            if failure is not None:
                remembered[page] = failure[1]
        answers: dict[int, Derived | Issue] = {}
        trying = [page for page in pages if page not in remembered]
        if trying:
            answers.update(
                zip(
                    trying,
                    await self.pages(invocation, artifact_id, trying, method="layout", timeout=timeout),
                    strict=True,
                )
            )
        for page, answer in answers.items():
            if isinstance(answer, Issue) and answer.code in _FALLBACK_CODES:
                issue = Issue(
                    answer.code,
                    f"pdf-layout could not read the page, so it is read by pdf: {answer.message}",
                    retryable=True,
                )
                if answer.code in _REMEMBERED_CODES:
                    self._layout_failures[(owner, digest, page)] = (now, issue)
                    while len(self._layout_failures) > LAYOUT_FAILURES_KEPT:
                        del self._layout_failures[next(iter(self._layout_failures))]
                remembered[page] = issue
        groups: dict[str, list[int]] = {}
        for page in remembered:
            groups.setdefault(fallback(page), []).append(page)
        for method, group in groups.items():
            read = await self.pages(invocation, artifact_id, group, method=method, timeout=timeout)
            for page, answer in zip(group, read, strict=True):
                answers[page] = (
                    replace(answer, issues=(*answer.issues, remembered[page]))
                    if isinstance(answer, Derived)
                    else answer
                )
        return [answers[page] for page in pages]

    async def _derive_pages(
        self, invocation: Invocation, original_id: str, provider_id: str, pages: list[int], method: str, timeout: float
    ) -> dict[int, Derived | Issue]:
        context = invocation.context
        described = self._store.describe(context, original_id)
        found = described.artifact
        if found is None or found["availability"] != "available":
            ended = described.issue if found is None else refusal_issue(found["availability"])
            issue = ended or _issue("artifact_unavailable", "the original is no longer available")
            return dict.fromkeys(pages, issue)
        limits = self._providers.limits(provider_id)
        resource = pc.InputResource(
            handle="original_" + secrets.token_urlsafe(8),
            media_type=found["media_type"],
            size_bytes=found["size_bytes"],
            sha256=found["sha256"],
            format="pdf",
        )
        content = pc.ContentRequest(resource=resource, selection=pc.Selection(pages=tuple(pages)), method=method)  # type: ignore[arg-type]
        async with RequestStaging(max_temp_bytes=int(limits["max_temp_bytes"])) as staging:
            if method == "ocr":
                answer = await self._recognize(invocation, original_id, provider_id, resource, staging, timeout, pages)
            else:
                answer = await self._ask(invocation, original_id, provider_id, resource, staging, timeout, content)
        if isinstance(answer, Issue):
            return dict.fromkeys(pages, answer)
        raw, record = answer
        document = self._validated(raw, provider_id)
        if document is None or document.format != "pdf":
            _LOGGER.warning("provider %s: the pages' structured representation does not validate", provider_id)
            return dict.fromkeys(
                pages, _issue("internal_error", "the content processor returned an invalid result", provider_id)
            )
        processing = public_processing(record, provider_id, self._wall())
        self._page_records[(provider_id, method)] = {
            name: value for name, value in processing.items() if name != "performed_at"
        }
        answers: dict[int, Derived | Issue] = {}
        for page, part in split_pages(document, pages).items():
            if isinstance(part, Issue):
                answers[page] = part
                continue
            answers[page] = await self._publish_page(
                invocation, original_id, provider_id, part, page_processing(processing, page, method)
            )
        return answers

    async def _publish_page(
        self, invocation: Invocation, original_id: str, provider_id: str, document: Document, processing: dict[str, Any]
    ) -> Derived | Issue:
        context = invocation.context
        raw = document_bytes(document)
        published = await self._store.publish_derived(
            invocation,
            original_id,
            raw,
            representation="structured",
            media_type=STRUCTURED_MEDIA_TYPE,
            processing=processing,
        )
        structured = _artifact(published)
        if isinstance(structured, Issue):
            return structured
        representation = Representation.of(document)
        self._keep(
            (provider_id, str(structured["sha256"])),
            (document, representation),
            len(raw),
            self._store.blob_of(context, structured["artifact_id"]),
        )
        text: dict[str, Any] | Issue | None = self._store.derived_of(context, original_id, "text", processing)
        if text is None:
            published = await self._store.publish_derived(
                invocation,
                original_id,
                representation.text.encode("utf-8"),
                representation="text",
                media_type=TEXT_MEDIA_TYPE,
                processing=processing,
            )
            text = _artifact(published)
        if isinstance(text, Issue):
            # A page's structured representation without its text is not kept: the next use derives both.
            self._store.release(context, structured["artifact_id"])
            return text
        return self._derived(context, original_id, structured, text, document, representation)

    def serving(self, capability: str, format: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The content processors that declare ``capability`` for ``format``: those eligible now, then all."""
        declaring = tuple(
            provider_id
            for provider_id in self._providers.declaring("content", capability)
            if self._declares_format(provider_id, capability, format)
        )
        eligible = tuple(
            provider_id for provider_id in self._providers.eligible("content", capability) if provider_id in declaring
        )
        return eligible, declaring

    def _declares_format(self, provider_id: str, capability: str, format: str) -> bool:
        description = self._providers.description(provider_id)
        return description is not None and any(
            item.capability == capability and format in item.formats for item in description.capabilities
        )

    async def _called(
        self,
        invocation: Invocation,
        artifact_id: str,
        provider_id: str,
        format: str,
        timeout: float,
        what: str,
        call: Callable[[Any, pc.InputResource, pc.ProviderExecutionContext], Awaitable[object]],
        accept: Callable[[object, RequestStaging], _T | Issue],
    ) -> _T | Issue:
        """``call`` on the provider, for the named artifact as ``format``, within its deadline and its own staging;
        then ``accept`` of its result while the staging is still open. A failure the provider raises is contained."""
        described = self._store.describe(invocation.context, artifact_id)
        found = described.artifact
        if found is None:
            return described.issue or _issue("not_found", "no artifact with this URI is available to this context")
        resource = pc.InputResource(
            handle="original_" + secrets.token_urlsafe(8),
            media_type=found["media_type"],
            size_bytes=found["size_bytes"],
            sha256=found["sha256"],
            format=format,  # type: ignore[arg-type]
        )
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            return _issue("provider_unavailable", f"the {what} is not available", provider_id, retryable=True)
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        limits = self._providers.limits(provider_id)
        async with RequestStaging(max_temp_bytes=int(limits["max_temp_bytes"])) as staging:
            execution = self._execution(invocation, artifact_id, provider_id, resource, staging, seconds, cancellation)
            result: object = None
            with anyio.move_on_after(seconds) as scope:
                try:
                    result = await call(provider, resource, execution)
                except anyio.get_cancelled_exc_class():
                    cancellation.cancel()
                    raise
                except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                    _LOGGER.warning("provider %s: a call failed (%s)", provider_id, type(error).__name__)
                    return _issue("internal_error", f"the {what} failed", provider_id)
            if scope.cancelled_caught:
                cancellation.cancel()
                return _issue("timeout", f"the {what} did not answer in time", provider_id, retryable=True)
            return accept(result, staging)

    async def inspect(
        self,
        invocation: Invocation,
        original_id: str,
        format: str,
        *,
        timeout: float,
        pages: Sequence[int] = (),
    ) -> pc.Inspection | Issue:
        """What the first eligible processor that inspects ``format`` finds in the artifact, without extracting it;
        with ``pages``, a PDF's page facts are those pages'.

        Nothing is stored: an inspection is answered as it is made.
        """
        found = await self.inspected(invocation, original_id, format, timeout=timeout, pages=pages)
        return found if isinstance(found, Issue) else found[0]

    async def inspected(
        self,
        invocation: Invocation,
        artifact_id: str,
        format: str,
        *,
        timeout: float,
        pages: Sequence[int] = (),
    ) -> tuple[pc.Inspection, tuple[Issue, ...]] | Issue:
        """``inspect``'s inspection, with the issues the processor returned beside it, such as an SVG's
        stylesheets it cannot apply."""
        eligible, declaring = self.serving("content.inspect", format)
        if not eligible:
            if declaring:
                return _issue(
                    "provider_unavailable", "no content processor for this format is available", retryable=True
                )
            return _issue("unsupported_capability", f"no configured content processor inspects {format} content")
        provider_id = eligible[0]
        selection = pc.Selection(pages=tuple(pages)) if pages else None

        def accept(result: object, staging: RequestStaging) -> tuple[pc.Inspection, tuple[Issue, ...]] | Issue:
            if not isinstance(result, pc.ProviderResult) or not isinstance(result.value, pc.Inspection):
                return _refusal(result, provider_id, "the content processor")
            return result.value, _provider_issues(result, provider_id)

        return await self._called(
            invocation,
            artifact_id,
            provider_id,
            format,
            timeout,
            "content processor",
            lambda provider, resource, execution: provider.inspect(
                pc.ContentRequest(resource=resource, selection=selection), execution
            ),
            accept,
        )

    async def transformed(
        self,
        invocation: Invocation,
        artifact_id: str,
        format: str,
        request: Callable[[pc.InputResource], pc.TransformRequest],
        *,
        timeout: float,
    ) -> tuple[DerivedImage, tuple[Issue, ...], str] | Issue:
        """The image the first eligible processor that transforms ``format`` makes of the artifact, read back from
        staging after its digest is verified; with the processor's issues and its ID. Nothing is published."""
        eligible, declaring = self.serving("content.transform", format)
        if not eligible:
            if declaring:
                return _issue("provider_unavailable", "no image processor for this format is available", retryable=True)
            return _issue("unsupported_capability", f"no configured content processor transforms {format} images")
        provider_id = eligible[0]
        max_bytes = int(self._providers.limits(provider_id)["max_temp_bytes"])

        def accept(result: object, staging: RequestStaging) -> tuple[DerivedImage, tuple[Issue, ...], str] | Issue:
            invalid = _issue("internal_error", "the image processor returned an invalid result", provider_id)
            if not isinstance(result, pc.ProviderResult):
                return invalid
            if result.outcome != "completed" or not isinstance(result.value, pc.Derived):
                return _refusal(result, provider_id, "the image processor")
            item = result.value
            if item.staged.media_type not in TRANSFORM_MEDIA_TYPES or item.locator.type not in ("whole", "frame"):
                return invalid
            try:
                staging.verify(item.staged)
            except StagingIntegrityError:
                _LOGGER.warning("provider %s: a staged image does not match", provider_id)
                return _issue("integrity_error", "an image failed verification", provider_id)
            with staging.open(item.staged.handle) as stream:
                data = stream.read(max_bytes + 1)
            record = public_processing(item.processing, provider_id, self._wall())
            image = DerivedImage(data, item.staged.media_type, item.locator, record, item.name)
            return image, _provider_issues(result, provider_id), provider_id

        return await self._called(
            invocation,
            artifact_id,
            provider_id,
            format,
            timeout,
            "image processor",
            lambda provider, resource, execution: provider.transform(request(resource), execution),
            accept,
        )

    def processing_record(self, record: pc.Processing, provider_id: str) -> dict[str, Any]:
        """The public ``Processing`` of ``record``, made now by ``provider_id``."""
        return public_processing(record, provider_id, self._wall())

    def ocr_serving(self, format: str, provider: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The OCR processors, or only ``provider``, that recognize ``format``: those eligible now, then all.
        Unless named, a model-assisted instance is never among them: it is used only when a call opts in."""
        declaring = tuple(
            provider_id
            for provider_id in self._providers.declaring("ocr", _RECOGNIZE)
            if self._declares_format(provider_id, _RECOGNIZE, format)
            and (provider == provider_id or (provider is None and not self._model_assisted(provider_id)))
        )
        eligible = tuple(
            provider_id for provider_id in self._providers.eligible("ocr", _RECOGNIZE) if provider_id in declaring
        )
        return eligible, declaring

    async def svg_text(
        self, invocation: Invocation, artifact_id: str, *, timeout: float
    ) -> tuple[Document, dict[str, Any], str] | Issue:
        """The text the first eligible processor that reads SVG finds in the artifact, with its public processing
        record and its ID. Nothing is stored: the text is answered as it is read."""
        eligible, declaring = self.serving(_CAPABILITY, "svg")
        if not eligible:
            if declaring:
                return _issue("provider_unavailable", "no content processor for SVG is available", retryable=True)
            return _issue("unsupported_capability", "no configured content processor reads SVG text")
        provider_id = eligible[0]
        max_output = int(self._providers.limits(provider_id)["max_output_bytes"])

        def accept(result: object, staging: RequestStaging) -> tuple[Document, dict[str, Any], str] | Issue:
            answer = self._accepted(result, provider_id, staging, max_output)
            if isinstance(answer, Issue):
                return answer
            raw, record = answer
            document = self._validated(raw, provider_id)
            if document is None or document.format != "svg":
                _LOGGER.warning("provider %s: an SVG's text does not validate", provider_id)
                return _issue("internal_error", "the content processor returned an invalid result", provider_id)
            return document, public_processing(record, provider_id, self._wall()), provider_id

        return await self._called(
            invocation,
            artifact_id,
            provider_id,
            "svg",
            timeout,
            "content processor",
            lambda provider, resource, execution: provider.read(
                pc.ReadRequest(content=pc.ContentRequest(resource=resource), representation="structured"), execution
            ),
            accept,
        )

    async def recognized_frames(
        self,
        invocation: Invocation,
        artifact_id: str,
        format: str,
        frames: Sequence[int],
        *,
        region: pc.Region | None,
        languages: tuple[str, ...],
        provider: str | None,
        timeout: float,
    ) -> tuple[pc.OCRResult, tuple[Issue, ...], str] | Issue:
        """The text the OCR processor ``provider``, or the first serving that recognizes ``format``, reads in
        ``frames`` of the image, or in one ``region`` of each; with the processor's issues and its ID."""
        eligible, declaring = self.ocr_serving(format, provider)
        if not eligible:
            if declaring:
                return _issue("provider_unavailable", "no OCR processor for this image is available", retryable=True)
            named = f"named {provider!r} " if provider is not None else ""
            return _issue("unsupported_capability", f"no configured OCR processor {named}recognizes {format} images")
        provider_id = eligible[0]
        wanted = frozenset(frames)

        def accept(result: object, staging: RequestStaging) -> tuple[pc.OCRResult, tuple[Issue, ...], str] | Issue:
            invalid = _issue("internal_error", "the OCR processor returned an invalid result", provider_id)
            if not isinstance(result, pc.ProviderResult):
                return invalid
            if result.outcome not in ("completed", "partial") or not isinstance(result.value, pc.OCRResult):
                return _refusal(result, provider_id, "the OCR processor")
            value = result.value
            if value.processing.kind != "ocr":
                return invalid
            for block in value.blocks:
                locator = block.locator
                placed = locator.region is None or locator.region.coordinate_space == "pixels"
                if locator.type != "frame" or locator.frame not in wanted or not placed:
                    return invalid
            return value, _provider_issues(result, provider_id), provider_id

        selection = pc.Selection(frames=tuple(frames), region=region)
        return await self._called(
            invocation,
            artifact_id,
            provider_id,
            format,
            timeout,
            "OCR processor",
            lambda processor, resource, execution: processor.recognize(
                pc.OCRRequest(resource=resource, selection=selection, languages=languages), execution
            ),
            accept,
        )

    async def images(
        self,
        invocation: Invocation,
        original_id: str,
        capability: str,
        request: Callable[[pc.ContentRequest], Any],
        *,
        timeout: float,
        max_items: int | None = None,
        format: str = "pdf",
    ) -> MadeImages | Issue:
        """The images the first eligible processor of ``format`` content for ``capability`` makes of the original,
        read back from staging after their digests are verified.

        ``request`` builds the processor's request from the original's content request; ``max_items`` lowers the
        instance's item limit for it. A PDF's images are located by page; an Office file's by slide, sheet or the
        whole document. Nothing is published.
        """
        name = "PDF" if format == "pdf" else format
        eligible, declaring = self.serving(capability, format)
        if not eligible:
            if declaring:
                return _issue("provider_unavailable", f"no content processor for {name} is available", retryable=True)
            return _issue("unsupported_capability", f"no configured content processor offers {capability} for {name}")
        located = ("page",) if format == "pdf" else ("slide", "sheet", "whole")
        provider_id = eligible[0]
        found = self._store.describe(invocation.context, original_id).artifact
        if found is None:
            return _issue("not_found", "no artifact with this URI is available to this context")
        resource = pc.InputResource(
            handle="original_" + secrets.token_urlsafe(8),
            media_type=found["media_type"],
            size_bytes=found["size_bytes"],
            sha256=found["sha256"],
            format=format,  # type: ignore[arg-type]
        )
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            return _issue("provider_unavailable", "the content processor is not available", provider_id, retryable=True)
        method = getattr(provider, METHOD_BY_CAPABILITY[capability])
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        limits = self._providers.limits(provider_id)
        max_bytes = int(limits["max_temp_bytes"])
        async with RequestStaging(max_temp_bytes=max_bytes) as staging:
            execution = self._execution(invocation, original_id, provider_id, resource, staging, seconds, cancellation)
            if max_items is not None:
                execution = replace(execution, limits=replace(execution.limits, max_items=max_items))
            result: object = None
            with anyio.move_on_after(seconds) as scope:
                try:
                    result = await method(request(pc.ContentRequest(resource=resource)), execution)
                except anyio.get_cancelled_exc_class():
                    cancellation.cancel()
                    raise
                except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                    _LOGGER.warning("provider %s: making images failed (%s)", provider_id, type(error).__name__)
                    return _issue("internal_error", "the content processor failed", provider_id)
            if scope.cancelled_caught:
                cancellation.cancel()
                return _issue("timeout", "the content processor did not answer in time", provider_id, retryable=True)
            invalid = _issue("internal_error", "the content processor returned an invalid result", provider_id)
            if not isinstance(result, pc.ProviderResult):
                return invalid
            if result.outcome not in ("completed", "partial") or not isinstance(result.value, pc.DerivedResult):
                if result.issues:
                    first = result.issues[0]
                    return _issue(first.code, first.message, provider_id, retryable=bool(first.retryable))
                return invalid
            images: list[DerivedImage] = []
            for item in result.value.items:
                staged = item.staged
                if staged.media_type not in IMAGE_MEDIA_TYPES or item.locator.type not in located:
                    return invalid
                try:
                    staging.verify(staged)
                except StagingIntegrityError:
                    _LOGGER.warning("provider %s: a staged image does not match", provider_id)
                    return _issue("integrity_error", "an image failed verification", provider_id)
                with staging.open(staged.handle) as stream:
                    data = stream.read(max_bytes + 1)
                record = public_processing(item.processing, provider_id, self._wall())
                images.append(DerivedImage(data, staged.media_type, item.locator, record, item.name))
            return MadeImages(provider_id, images, result.value.coverage, result.value.continuation)

    def _accepted(
        self,
        result: object,
        provider_id: str,
        staging: RequestStaging,
        max_output_bytes: int,
        kinds: tuple[str, ...] = ("deterministic",),
    ) -> tuple[bytes, pc.Processing] | Issue:
        invalid = _issue("internal_error", "the content processor returned an invalid result", provider_id)
        if not isinstance(result, pc.ProviderResult):
            return invalid
        if result.outcome not in ("completed", "partial"):
            if not result.issues:
                return invalid
            first = result.issues[0]
            return Issue(IssueCode(first.code), first.message, retryable=first.retryable, provider=provider_id)
        value = result.value
        if not isinstance(value, pc.ReadResult) or len(value.passages) != 1:
            return invalid
        (passage,) = value.passages
        staged = passage.staged
        if (
            staged is None
            or passage.locator.type != "whole"
            or staged.media_type != STRUCTURED_MEDIA_TYPE
            or staged.size_bytes > max_output_bytes
            or passage.processing.kind not in kinds
        ):
            return invalid
        try:
            staging.verify(staged)
        except StagingIntegrityError:
            _LOGGER.warning("provider %s: the staged structured representation does not match", provider_id)
            return _issue("integrity_error", "the structured representation failed verification", provider_id)
        with staging.open(staged.handle) as stream:
            raw = stream.read(max_output_bytes + 1)
        return raw, passage.processing

    async def held(self, invocation: Invocation, artifact_id: str, locator: Mapping[str, Any]) -> HeldText | Issue:
        """The stored text ``artifact_id`` holds or stands for, as far as ``locator`` names it, never asking a
        processor (TC-038): a ``text`` artifact or its ``structured`` sibling, a recognized image frame, or for an
        original, its newest held text for the locator's page or sheet, or the frame it names, or else its whole
        text. Nothing held answers ``artifact_unavailable``."""
        context = invocation.context
        descriptor = self._store.record_of(context, artifact_id)
        if descriptor is None or descriptor["availability"] == "released":
            issue = self._store.describe(context, artifact_id).issue
            return issue if issue is not None else _issue("not_found", "no artifact with this URI is available")
        if descriptor["availability"] != "available":
            refused = refusal_issue(str(descriptor["availability"]))
            return refused if refused is not None else _NOTHING_HELD
        if descriptor["representation"] == "original":
            return await self._held_of_original(invocation, descriptor, locator)
        return await self._held_from(invocation, descriptor)

    async def _held_of_original(
        self, invocation: Invocation, original: dict[str, Any], locator: Mapping[str, Any]
    ) -> HeldText | Issue:
        context = invocation.context
        original_id = str(original["artifact_id"])
        children = self._store.children_of(context, original_id)
        if str(original["media_type"]).startswith("image/"):
            wanted = int(locator.get("frame", 1))
            for child in children:
                if _material(child).get("source_artifact_id") != original_id:
                    continue
                held = await self._held_from(invocation, child)
                if isinstance(held, HeldText) and held.frame == wanted:
                    return held
            return _NOTHING_HELD
        page, sheet = locator.get("page"), locator.get("sheet")
        texts = [child for child in children if child["representation"] == "text"]
        if page is not None or sheet is not None:
            # A page's or sheet's own text; a locator naming one never reads another's, nor the whole text.
            candidates = [
                child
                for child in texts
                if _material(child).get("page") == page and _material(child).get("sheet") == sheet
            ]
        else:
            candidates = [
                child for child in texts if "page" not in _material(child) and "sheet" not in _material(child)
            ]
        for child in candidates:
            held = await self._held_from(invocation, child)
            if isinstance(held, HeldText):
                return held
        return _NOTHING_HELD

    async def _held_from(self, invocation: Invocation, descriptor: dict[str, Any]) -> HeldText | Issue:
        """The stored text of the derived artifact ``descriptor`` names, read back through the store."""
        context = invocation.context
        original_id = str(descriptor["parent_artifact_ids"][0])
        capture = self._store.capture_of(context, original_id)
        processing = descriptor.get("processing") or {}
        if capture is None:
            return _NOTHING_HELD
        if descriptor["representation"] == "structured" and "source_artifact_id" in _material(descriptor):
            return await self._held_frame(invocation, descriptor, capture)
        cited: dict[str, Any] | None
        structured: dict[str, Any] | None
        if descriptor["representation"] == "text":
            cited, structured = descriptor, self._store.derived_of(context, original_id, "structured", processing)
        else:
            cited, structured = self._store.derived_of(context, original_id, "text", processing), descriptor
        if cited is None or structured is None:
            return _NOTHING_HELD
        try:
            async with self._store.deliver(context, structured["artifact_id"]) as delivery:
                raw = await delivery.read_all()
        except ArtifactRefused as refused:
            return refused.issue
        handle = self._store.blob_of(context, structured["artifact_id"])
        parsed = self._parsed_of(raw, str(processing.get("provider")), str(structured["sha256"]), handle)
        if parsed is None:
            return _issue("integrity_error", "the stored structured representation no longer validates")
        return HeldText(cited, capture, parsed[1])

    async def _held_frame(
        self, invocation: Invocation, descriptor: dict[str, Any], capture: dict[str, Any]
    ) -> HeldText | Issue:
        try:
            async with self._store.deliver(invocation.context, descriptor["artifact_id"]) as delivery:
                raw = await delivery.read_all()
        except ArtifactRefused as refused:
            return refused.issue
        try:
            frame = json.loads(raw)["frame"]
        except ValueError, KeyError, TypeError:
            frame = None
        blocks = parse_frame(raw, frame) if isinstance(frame, int) else None
        if blocks is None:
            return _issue("integrity_error", "a stored recognized frame no longer validates")
        document = Document(
            "text",
            {},
            tuple(
                Block("paragraph", block.text, source="ocr", confidence=block.confidence, uncertain=True)
                for block in blocks
            ),
            (),
            (),
            (),
            False,
        )
        return HeldText(descriptor, capture, Representation.of(document), blocks, frame)

    def _parsed_of(
        self, raw: bytes, provider_id: str, sha256: str, handle: str | None
    ) -> tuple[Document, Representation] | None:
        """The validated document ``raw`` holds and its representation, from the recently used ones when present.

        ``handle`` names the stored bytes ``raw`` was read from."""
        key = (provider_id, sha256)
        kept = self._parsed.get(key)
        if kept is not None:
            self._parsed.move_to_end(key)
            if handle is not None:
                self._parsed_from[key].add(handle)
            return kept[0], kept[1]
        document = self._validated(raw, provider_id)
        if document is None:
            return None
        parsed = (document, Representation.of(document))
        self._keep(key, parsed, len(raw), handle)
        return parsed

    def _keep(
        self, key: tuple[str, str], parsed: tuple[Document, Representation], size: int, handle: str | None
    ) -> None:
        """Keep ``parsed`` as read from the stored bytes ``handle``; nothing is kept without live bytes."""
        budget = _PARSED_MEMORY // _RESIDENT_PER_BYTE
        if size > budget or handle is None:
            return
        self._parsed[key] = (*parsed, size)
        self._parsed_from.setdefault(key, set()).add(handle)
        while len(self._parsed) > _PARSED_KEPT or sum(item[2] for item in self._parsed.values()) > budget:
            dropped, _ = self._parsed.popitem(last=False)
            del self._parsed_from[dropped]

    def _bytes_ended(self, handle: str) -> None:
        """Forget every kept document whose last stored bytes were ``handle``."""
        for key, handles in list(self._parsed_from.items()):
            handles.discard(handle)
            if not handles:
                del self._parsed_from[key]
                self._parsed.pop(key, None)

    def _validated(self, raw: bytes, provider_id: str) -> Document | None:
        """The document ``raw`` holds when it passes the closed reply validator, under the instance's item limit."""
        try:
            parsed = parse_reply(raw, max_items=int(self._providers.limits(provider_id)["max_items"]))
        except ProtocolViolation:
            return None
        return parsed if isinstance(parsed, Document) else None

    def _derived(
        self,
        context: InvocationContext,
        original_id: str,
        structured: dict[str, Any],
        text: dict[str, Any],
        document: Document,
        representation: Representation,
    ) -> Derived | Issue:
        capture = self._store.capture_of(context, original_id)
        if capture is None:
            return _issue("not_found", "no artifact with this URI is available to this context")
        return Derived(structured, text, document, representation, capture)
