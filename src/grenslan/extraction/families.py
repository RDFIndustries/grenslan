"""The ``pdf``, ``image`` and ``office`` content providers: inspection of binary content in the parser worker.

Each implements ``InspectProcessor`` for its own formats and nothing more:
the worker reports the content's format, its document metadata, its page,
sheet, slide or frame count and, for an image, its dimensions, mode,
resolution and frames (``grenslan.extraction.pdf``, ``.image``, ``.office``).
Reading, finding and processing the content itself are not offered. As with
``native-text``, the captured bytes are bounded by ``max_input_bytes``
before a worker starts, nothing is parsed in the service process, at most the
instance's ``max_concurrency`` workers run at once, and the provider takes no
endpoint, credential or network scope.

The worker detects the format by content. Content of a format the provider
does not declare is ``unsupported_capability``, whatever the worker made of
it, so a route that sends text to the PDF provider gets no inspection.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from grenslan import __version__
from grenslan.extraction.pdf import sections_of
from grenslan.extraction.replies import HostFailure, Inspected
from grenslan.extraction.running import (
    HOST_FAILURES,
    WORKER_FAILURES,
    failed,
    probe_limits,
    read_content,
    refuse_network_settings,
    take_slot,
    worker_limits,
)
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
    Format,
    Health,
    ImageInfo,
    Inspection,
    Issue,
    LifecycleContext,
    Locator,
    Metadata,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    Region,
    StructureNode,
)
from grenslan.providers.registry import Implementation, InstanceSettings

SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
CAPABILITIES: tuple[Capability, ...] = ("content.inspect",)
SETTINGS_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}
_INSPECTION_ONLY = "Only inspection is offered: the content's text, tables and images are not read or found."


@dataclass(frozen=True, slots=True)
class Family:
    """One inspecting provider: what it is called, what it accepts and what it cannot do."""

    implementation_id: str
    processor: str
    formats: tuple[Format, ...]
    limitations: tuple[str, ...]

    @property
    def manifest(self) -> Path:
        return Path(__file__).with_name(f"{self.implementation_id}.manifest.json")


PDF = Family(
    "pdf",
    "PDF processor",
    ("pdf",),
    (
        _INSPECTION_ONLY,
        "A PDF that needs a password is not processed.",
        "A damaged PDF is reported as far as MuPDF can repair it as it opens, with incomplete coverage.",
        "Title, author and language are the document's own claims, as its metadata states them.",
    ),
)
IMAGE = Family(
    "image",
    "image processor",
    ("png", "jpeg", "webp", "tiff", "gif"),
    (
        _INSPECTION_ONLY,
        "SVG is not inspected.",
        "An image claiming more pixels than max_pixels is refused before it is decoded.",
        "Resolution is reported only where the file states it.",
        "Inspection reads headers, not pixel data: a file cut short inside its pixel data, or a GIF cut short after "
        "its first frame, is reported from what its headers say.",
        "WebP needs about 8 bytes of max_memory_bytes per pixel to open; a larger image fails as malformed.",
    ),
)
OFFICE = Family(
    "office",
    "Office processor",
    ("docx", "xlsx", "pptx"),
    (
        _INSPECTION_ONLY,
        "Only DOCX, XLSX and PPTX (and their macro-enabled forms) are processed; legacy binary formats are not.",
        "Macros, external links and formulas are never run, followed or evaluated.",
        "An archive with more entries than max_items or expanding past max_expansion_bytes is refused.",
        "A DOCX has no page count: pages are decided when the document is laid out, not by the file.",
    ),
)
FAMILIES = (PDF, IMAGE, OFFICE)
_REPAIRED = "The content was damaged and repaired as it was opened; what is reported is what could be recovered."
_LISTING_CUT = "The document has more pages or outline entries than the processing item limit; the rest are not listed."


def _structure(found: Inspected) -> tuple[StructureNode, ...]:
    """Each listed page with its size and kind, then each outline entry as a section with its page range."""
    pages = tuple(
        StructureNode(
            type="page",
            locator=Locator(type="page", page=fact.page, region=Region("points", 0, 0, fact.width, fact.height)),
            label=fact.kind,
        )
        for fact in found.pages_detail
    )
    sections = tuple(
        StructureNode(
            type="section",
            locator=Locator(type="section", section=section, page=first),
            label=title,
            count=last - first + 1,
        )
        for section, title, first, last in sections_of(found.outline, found.counts.get("pages", 0))
    )
    return pages + sections


def _inspection(found: Inspected) -> Inspection:
    author = found.metadata.get("author")
    metadata = Metadata(
        title=found.metadata.get("title"),
        authors=(author,) if author else (),
        language=found.metadata.get("language"),
        page_count=found.counts.get("pages"),
        sheet_count=found.counts.get("sheets"),
        slide_count=found.counts.get("slides"),
    )
    image = None
    if found.image is not None:
        facts = found.image
        image = ImageInfo(
            width=int(facts["width"]),  # type: ignore[call-overload]
            height=int(facts["height"]),  # type: ignore[call-overload]
            color_space=str(facts["mode"]),
            dpi_x=float(facts["dpi_x"]) if "dpi_x" in facts else None,  # type: ignore[arg-type]
            dpi_y=float(facts["dpi_y"]) if "dpi_y" in facts else None,  # type: ignore[arg-type]
            frame_count=found.counts.get("frames"),
        )
    return Inspection(
        detected_format=found.format,  # type: ignore[arg-type]
        metadata=metadata,
        coverage=_coverage(found),
        structure=_structure(found),
        image=image,
    )


def _coverage(found: Inspected) -> Coverage:
    notes = (_REPAIRED if found.repaired else None, _LISTING_CUT if found.listing_truncated else None)
    description = " ".join(note for note in notes if note)
    return Coverage(complete=not description, description=description or None)


class InspectingProvider:
    def __init__(self, family: Family, max_concurrency: int, probe: WorkerLimits) -> None:
        self._family = family
        self._slots = asyncio.Semaphore(max_concurrency)
        self._probe_limits = probe
        self._health = Health(state="ready")

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=self._family.implementation_id,
            family="content",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=tuple(
                CapabilityDeclaration(
                    capability=capability, formats=self._family.formats, limitations=self._family.limitations
                )
                for capability in CAPABILITIES
            ),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=self._family.implementation_id,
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
        limits = worker_limits(context.limits)
        content = await read_content(request, context, limits.input_bytes)
        if isinstance(content, ProviderResult):
            return content
        body, media_type = content
        try:
            await take_slot(self._slots, context)
            try:
                reply = await run_extraction(
                    media_type,
                    request.resource.format,
                    body,
                    limits=limits,
                    deadline_monotonic=context.deadline_monotonic,
                    cancellation=context.cancellation,
                    operation="inspect",
                )
            finally:
                self._slots.release()
        except ExtractionUnavailable as error:
            return failed("failed", "provider_unavailable", str(error))
        except ExtractionFailed as error:
            outcome, code = WORKER_FAILURES[error.code]
            return failed(outcome, code, str(error))
        if isinstance(reply, HostFailure):
            return failed("failed", HOST_FAILURES[reply.code], reply.message)
        if not isinstance(reply, Inspected):
            return failed("failed", "extraction_failed", "the parser answered an inspection with a document")
        if reply.format not in self._family.formats:
            return failed(
                "failed", "unsupported_capability", f"the {self._family.processor} does not process this content"
            )
        return ProviderResult(outcome="completed", value=_inspection(reply))


def create(family: Family, instance: InstanceSettings) -> InspectingProvider:
    refuse_network_settings(instance, family.processor)
    return InspectingProvider(family, int(instance.limits["max_concurrency"]), probe_limits(instance))


def implementation(family: Family) -> Implementation:
    return Implementation(
        implementation_id=family.implementation_id,
        family="content",
        factory=lambda instance: create(family, instance),
        manifest=family.manifest,
        settings_schema=SETTINGS_SCHEMA,
    )
