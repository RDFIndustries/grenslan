"""The ``pdf``, ``image`` and ``office`` content providers: binary content in the parser worker.

Each implements ``InspectProcessor`` for its own formats: the worker reports
the content's format, its document metadata, its page, sheet, slide or frame
count, a PDF's pages and outline and, for an image, its dimensions, mode,
resolution and frames (``grenslan.extraction.pdf``, ``.image``, ``.office``).
The ``pdf`` provider also reads the structured representation of selected
pages, by the native text layer or by recognition (``ocr``); the service
stores each page apart. The others offer inspection only. As with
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
import importlib.metadata
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast

from grenslan import __version__
from grenslan.extraction.pdf import sections_of
from grenslan.extraction.protocol import PROTOCOL_VERSION
from grenslan.extraction.replies import (
    Document,
    HostFailure,
    Inspected,
    Media,
    PlacedImage,
    Rendered,
    RenderedImage,
    Transformed,
    document_bytes,
)
from grenslan.extraction.representation import Representation, Scope, SelectionError, foreign_selectors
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
from grenslan.extraction.svg import EXTERNAL_NOT_LOADED, STYLESHEETS_NOT_APPLIED
from grenslan.extraction.tables import tables_of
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
    Derived,
    DerivedResult,
    FindRequest,
    FindResult,
    Format,
    Health,
    ImageInfo,
    Inspection,
    Issue,
    LifecycleContext,
    Locator,
    Match,
    MediaRequest,
    Metadata,
    Passage,
    Processing,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    ReadRequest,
    ReadResult,
    Region,
    RenderRequest,
    Selection,
    StructureNode,
    TableResult,
    TransformRequest,
)
from grenslan.providers.registry import Implementation, InstanceSettings

SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
CAPABILITIES: tuple[Capability, ...] = ("content.inspect",)
STRUCTURED_MEDIA_TYPE = "application/json"
SETTINGS_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}


@dataclass(frozen=True, slots=True)
class Family:
    """One inspecting provider: what it is called, what it accepts and what it cannot do."""

    implementation_id: str
    processor: str
    formats: tuple[Format, ...]
    limitations: tuple[str, ...]
    capabilities: tuple[Capability, ...] = CAPABILITIES
    capability_formats: Mapping[Capability, tuple[Format, ...]] = field(default_factory=dict)
    """The formats of a capability offered for fewer than all the family's formats."""
    limitation_capabilities: Mapping[str, tuple[Capability, ...]] = field(default_factory=dict)
    """The capabilities a limitation describes, for one that does not describe them all."""

    def limitations_of(self, capability: Capability) -> tuple[str, ...]:
        """The limitations that describe ``capability``."""
        return tuple(
            item for item in self.limitations if capability in self.limitation_capabilities.get(item, self.capabilities)
        )

    @property
    def manifest(self) -> Path:
        return Path(__file__).with_name(f"{self.implementation_id}.manifest.json")


PDF = Family(
    "pdf",
    "PDF processor",
    ("pdf",),
    (
        "Text is the PDF's own text layer in its content order; text a font does not map is marked uncertain.",
        "Only ruled tables are found; a table without rules is read as text.",
        "Sections are the PDF's outline entries; a PDF without an outline has no sections.",
        "A page larger than 14,400 points on a side, or whose content expands past max_expansion_bytes, is not read.",
        "A PDF that needs a password is not processed.",
        "A damaged PDF is reported as far as MuPDF can repair it as it opens, with incomplete coverage.",
        "Title, author and language are the document's own claims, as its metadata states them.",
    ),
    ("content.inspect", "content.read", "content.find", "content.tables", "content.render", "content.media"),
)
_ONE_FRAME = "Animated and multi-frame images are transformed one frame at a time."
_METADATA_KEPT = (
    "Transformed images keep their embedded metadata, including location; a format that cannot hold an item "
    "drops it and says so."
)
_SVG_TEXT_ONLY = "Only an SVG's text is read; a raster image's text is read by OCR."
_RESOLUTION = "Resolution is reported only where the file states it."
_HEADERS_ONLY = (
    "Inspection reads headers, not pixel data: a file cut short inside its pixel data, or a GIF cut short after "
    "its first frame, is reported from what its headers say."
)
IMAGE = Family(
    "image",
    "image processor",
    ("png", "jpeg", "webp", "tiff", "gif", "svg"),
    (
        "SVG is rendered by MuPDF without its stylesheets: colors and visibility may differ from a browser's.",
        _ONE_FRAME,
        "An SVG that declares entities, nests deeper than max_recursion or expands too many <use> references is "
        "not processed; external files and addresses it names are never loaded.",
        _METADATA_KEPT,
        _SVG_TEXT_ONLY,
        "An image claiming more pixels than max_pixels is refused before it is decoded.",
        _RESOLUTION,
        _HEADERS_ONLY,
        "WebP needs about 8 bytes of max_memory_bytes per pixel to open; a larger image fails as malformed.",
    ),
    ("content.inspect", "content.read", "content.transform"),
    {"content.read": ("svg",)},
    {
        _ONE_FRAME: ("content.transform",),
        _METADATA_KEPT: ("content.transform",),
        _SVG_TEXT_ONLY: ("content.read",),
        _RESOLUTION: ("content.inspect",),
        _HEADERS_ONLY: ("content.inspect",),
    },
)
_OFFICE_MEDIA = (
    "Images are extracted from the file as stored; one over max_pixels, or a metafile, is listed and not extracted, "
    "and linked images are listed, never fetched."
)
_OFFICE_SHEETS = (
    "A sheet is read up to the reply bound; a larger sheet is read partially, in row order, and says through which row."
)
_OFFICE_HIDDEN = (
    "Hidden sheets, slides, rows and columns are left out unless a sheet or slide is named; answers say what was "
    "left out."
)
_OFFICE_FORMULAS = (
    "Formulas are returned as written with the value the file stored; a formula the file stores no value for has none."
)
OFFICE = Family(
    "office",
    "Office processor",
    ("docx", "xlsx", "pptx"),
    (
        "Text, tables and images are read from the file as stored: nothing is laid out, recalculated or rendered; "
        "to render one, convert it to PDF outside Grenslan and upload the PDF.",
        "Only DOCX, XLSX and PPTX (and their macro-enabled forms) are processed; legacy binary formats are not.",
        "Macros, OLE objects, ActiveX controls, external links and data connections are counted, never run, opened "
        "or followed.",
        "An archive with more entries than max_items, expanding past max_expansion_bytes, or with an XML part that "
        "declares a document type, is refused.",
        _OFFICE_FORMULAS,
        _OFFICE_HIDDEN,
        _OFFICE_SHEETS,
        _OFFICE_MEDIA,
        "A DOCX has no page count: pages are decided when the document is laid out, not by the file.",
    ),
    ("content.inspect", "content.read", "content.find", "content.tables", "content.media"),
    {},
    {
        _OFFICE_MEDIA: ("content.media",),
        _OFFICE_SHEETS: ("content.read", "content.find", "content.tables"),
        _OFFICE_HIDDEN: ("content.inspect", "content.read", "content.find", "content.tables", "content.media"),
        _OFFICE_FORMULAS: ("content.read", "content.tables"),
    },
)
FAMILIES = (PDF, IMAGE, OFFICE)
_REPAIRED = "The content was damaged and repaired as it was opened; what is reported is what could be recovered."
_LISTING_CUT = "The document has more pages or outline entries than the processing item limit; the rest are not listed."


def _office_structure(office: Mapping[str, Any]) -> tuple[StructureNode, ...]:
    """A DOCX's headings as sections; an XLSX's sheets, each labeled hidden or visible, then its defined names
    and table parts; a PPTX's slides, each labeled hidden or visible."""
    nodes = [
        StructureNode(type="section", locator=Locator(type="section", section=str(number)), label=item["title"] or None)
        for number, item in enumerate(office.get("sections", ()), start=1)
    ]
    for item in office.get("sheets", ()):
        locator = Locator(type="sheet", sheet=item["name"], cells=item.get("dimension"))
        nodes.append(StructureNode(type="sheet", locator=locator, label="hidden" if item["hidden"] else "visible"))
    names: tuple[tuple[Literal["named_range", "table"], str], ...] = (
        ("named_range", "named_ranges"),
        ("table", "tables"),
    )
    for kind, key in names:
        nodes.extend(
            StructureNode(
                type=kind, locator=Locator(type="sheet", sheet=item["sheet"], cells=item["cells"]), label=item["name"]
            )
            for item in office.get(key, ())
        )
    nodes.extend(
        StructureNode(
            type="slide",
            locator=Locator(type="slide", slide=item["number"]),
            label="hidden" if item["hidden"] else "visible",
        )
        for item in office.get("slides", ())
    )
    return tuple(nodes)


_INERT_WORDS = (
    ("macros", "macro project", "not run"),
    ("ole_objects", "embedded object", "not opened"),
    ("activex", "ActiveX control", "not run"),
    ("external_links", "external link", "not followed"),
    ("data_connections", "data connection", "not refreshed"),
    ("embedded_fonts", "embedded font", "not loaded"),
)


def inert_description(inert: Mapping[str, int]) -> str | None:
    """What an Office file holds that is never run, opened or followed, in a sentence; None when it holds none."""
    parts = []
    for key, noun, treatment in _INERT_WORDS:
        count = int(inert.get(key, 0))
        if count:
            amount = f"a {noun}" if count == 1 and key == "macros" else f"{count} {noun}{'s' if count != 1 else ''}"
            parts.append(f"{amount} ({treatment})")
    if not parts:
        return None
    listed = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
    return f"The file holds {listed}."


def _structure(found: Inspected) -> tuple[StructureNode, ...]:
    """Each listed page with its size and kind, then each outline entry as a section with its page range; an
    Office file's own structure."""
    if found.office is not None:
        return _office_structure(found.office)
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
            color_space=str(facts.get("color_space", facts["mode"])),
            transparency=bool(facts["transparency"]) if "transparency" in facts else None,
            orientation=str(facts["orientation"]) if "orientation" in facts else None,
            embedded_metadata=tuple(
                (str(item["name"]), str(item["value"]))
                for item in cast(list[dict[str, str]], facts.get("metadata", []))
            ),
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
    inert = inert_description(cast(Mapping[str, int], found.office.get("inert", {}))) if found.office else None
    told = " ".join(note for note in (description, inert) if note)
    return Coverage(complete=not description, description=told or None)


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
                    capability=capability,
                    formats=self._family.capability_formats.get(capability, self._family.formats),
                    limitations=self._family.limitations_of(capability),
                )
                for capability in self._family.capabilities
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
        self._health = Health(state="unavailable", unavailable_capabilities=self._family.capabilities, issues=(issue,))
        return ProviderResult(outcome="failed", value=self._health, issues=(issue,))

    async def health(self, context: LifecycleContext) -> Health:
        return self._health

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    async def _run(
        self, request: ContentRequest, context: ProviderExecutionContext, *, images: bool = False, **work: Any
    ) -> Document | Inspected | Rendered | Media | Transformed | ProviderResult[Any]:
        """The worker's reply for the request's content, or the failed result that explains why there is none.

        A reply of ``images`` is staged rather than returned inline, so its bytes are bounded by the request's
        temporary storage, not its output limit.
        """
        limits = worker_limits(context.limits)
        if images:
            limits = replace(limits, output_bytes=context.limits.max_temp_bytes)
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
                    **work,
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
        if not isinstance(reply, Document | Inspected | Rendered | Media | Transformed):
            return failed("failed", "extraction_failed", "the parser answered with something other than was asked")
        return reply

    async def inspect(self, request: ContentRequest, context: ProviderExecutionContext) -> ProviderResult[Inspection]:
        selected = request.selection.pages if request.selection is not None else ()
        if selected and request.resource.format != "pdf":
            return failed("failed", "unsupported_capability", "only a PDF's inspection is of selected pages")
        work: dict[str, Any] = {"pages": selected} if selected else {}
        reply = await self._run(request, context, operation="inspect", **work)
        if isinstance(reply, ProviderResult):
            return reply
        if not isinstance(reply, Inspected):
            return failed("failed", "extraction_failed", "the parser answered an inspection with a document")
        if reply.format not in self._family.formats:
            return failed(
                "failed", "unsupported_capability", f"the {self._family.processor} does not process this content"
            )
        return ProviderResult(outcome="completed", value=_inspection(reply), issues=svg_issues(reply.svg))


def svg_issues(facts: Mapping[str, object] | None) -> tuple[Issue, ...]:
    """What a render of an SVG with these scan facts cannot show: its stylesheets, and what it refers to."""
    if not facts:
        return ()
    notes = (
        STYLESHEETS_NOT_APPLIED if facts.get("styled") else None,
        EXTERNAL_NOT_LOADED if facts.get("external_references") else None,
    )
    return tuple(Issue(code="unsupported_capability", message=note) for note in notes if note)


def pdf_processing(method: str) -> Processing:
    """How the ``pdf`` provider makes a page's representation by ``method``: its version, its protocol's and
    MuPDF's. A representation made under any other record is a different representation."""
    return Processing(
        method=method,
        kind="deterministic",
        implementation_id=PDF.implementation_id,
        material_configuration=(
            ("implementation_version", __version__),
            ("protocol", PROTOCOL_VERSION),
            ("pymupdf", importlib.metadata.version("pymupdf")),
        ),
    )


_WORKER_METHODS = {"native": "native"}
DEFAULT_RENDER_DPI = 150


def _page_locator(image: PlacedImage) -> Locator:
    """Where a PDF's image is drawn: its page and its box on that page in points."""
    # The provider checked both when it accepted the reply.
    assert image.page is not None  # noqa: S101
    assert image.region is not None  # noqa: S101
    return Locator(type="page", page=image.page, region=Region("points", *image.region))


def media_processing(image: PlacedImage) -> Processing:
    """How an embedded image was extracted: the extractor's versions, then the page and placement."""
    assert image.region is not None  # noqa: S101 - a PDF's images are placed on pages
    x, y, width, height = image.region
    return Processing(
        method="media",
        kind="deterministic",
        implementation_id=PDF.implementation_id,
        material_configuration=(
            *pdf_processing("native").material_configuration,
            ("page", image.page),
            ("region_x", x),
            ("region_y", y),
            ("region_width", width),
            ("region_height", height),
        ),
    )


def render_processing(format: str, image: RenderedImage) -> Processing:
    """How a page or region was rendered: the renderer's versions, then the page, region, dpi, format and size."""
    x, y, width, height = image.region
    return Processing(
        method="render",
        kind="deterministic",
        implementation_id=PDF.implementation_id,
        material_configuration=(
            *pdf_processing("native").material_configuration,
            ("page", image.page),
            ("region_x", x),
            ("region_y", y),
            ("region_width", width),
            ("region_height", height),
            ("dpi", image.dpi),
            ("format", format),
            ("width", image.width),
            ("height", image.height),
        ),
    )


async def _once(data: bytes) -> Any:
    yield data


def _engines(svg: bool) -> tuple[tuple[str, str | int], ...]:
    engines: tuple[tuple[str, str | int], ...] = (
        ("implementation_version", __version__),
        ("protocol", PROTOCOL_VERSION),
        ("pillow", importlib.metadata.version("pillow")),
    )
    return (*engines, ("pymupdf", importlib.metadata.version("pymupdf"))) if svg else engines


def transform_processing(facts: Mapping[str, object]) -> Processing:
    """How an image was transformed: the engines' versions, then the operation, its geometry, the output and the
    embedded metadata kept and dropped."""
    svg = facts.get("source_format") == "svg"
    region = cast(list[int], facts.get("region") or [])
    fields: list[tuple[str, Any]] = [
        *_engines(svg),
        ("operation", facts["operation"]),
        ("frame", facts["frame"]),
        ("orientation_applied", facts["orientation_applied"]),
        *zip(("region_x", "region_y", "region_width", "region_height"), region, strict=False),
        ("degrees", facts.get("degrees")),
        ("format", facts["format"]),
        ("width", facts["width"]),
        ("height", facts["height"]),
        ("metadata_kept", ",".join(cast(list[str], facts["metadata_kept"]))),
        ("metadata_dropped", ",".join(cast(list[str], facts["metadata_dropped"]))),
        ("composited_on", facts.get("composited_on")),
    ]
    return Processing(
        method="mupdf-svg+pillow-transform" if svg else "pillow-transform",
        kind="deterministic",
        implementation_id=IMAGE.implementation_id,
        material_configuration=tuple((name, value) for name, value in fields if value is not None),
    )


def svg_text_processing() -> Processing:
    """How an SVG's text is read: MuPDF's, in the image provider's worker."""
    return Processing(
        method="native",
        kind="deterministic",
        implementation_id=IMAGE.implementation_id,
        material_configuration=(
            ("implementation_version", __version__),
            ("protocol", PROTOCOL_VERSION),
            ("pymupdf", importlib.metadata.version("pymupdf")),
        ),
    )


class ImageProvider(InspectingProvider):
    """Inspects and transforms images, and reads the text an SVG holds."""

    async def transform(self, request: TransformRequest, context: ProviderExecutionContext) -> ProviderResult[Derived]:
        spec: dict[str, Any] = {"operation": request.operation, "preserve_aspect_ratio": request.preserve_aspect_ratio}
        if request.region is not None:
            region = request.region
            spec["region"] = [region.coordinate_space, region.x, region.y, region.width, region.height]
        for name in ("width", "height", "max_width", "max_height", "degrees", "format", "frame"):
            value = getattr(request, name)
            if value is not None:
                spec[name] = value
        reply = await self._run(
            ContentRequest(request.resource), context, images=True, operation="transform", fields={"transform": spec}
        )
        if isinstance(reply, ProviderResult):
            return reply
        if not isinstance(reply, Transformed) or len(reply.attachments) != 1:
            return failed("failed", "extraction_failed", "the parser answered a transform with something else")
        facts, attachment = reply.facts, reply.attachments[0]
        try:
            staged = await context.resources.stage(_once(attachment.data), attachment.media_type)
        except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
            return failed("failed", "resource_limit", f"the image could not be staged ({type(error).__name__})")
        many = cast(int, facts["frames"]) > 1
        box = cast(list[int] | None, facts.get("region"))
        locator = Locator(
            type="frame" if many else "whole",
            frame=cast(int, facts["frame"]) if many else None,
            region=Region("pixels", box[0], box[1], box[2], box[3]) if box else None,
        )
        derived = Derived(staged, locator, transform_processing(facts), (request.resource,), attachment.name)
        issues = svg_issues(facts) if facts.get("source_format") == "svg" else ()
        return ProviderResult(outcome="completed", value=derived, issues=issues)

    async def read(self, request: ReadRequest, context: ProviderExecutionContext) -> ProviderResult[ReadResult]:
        content = request.content
        if content.resource.format != "svg":
            return failed("failed", "unsupported_capability", "the image processor reads the text of an SVG only")
        if request.representation != "structured":
            return failed("failed", "unsupported_capability", "this processor reads the structured representation")
        if content.selection is not None or content.continuation is not None or request.max_chars is not None:
            return failed(
                "failed", "invalid_request", "the structured representation is read whole, without a selection or bound"
            )
        reply = await self._run(content, context, operation="parse")
        if isinstance(reply, ProviderResult):
            return reply
        if not isinstance(reply, Document) or reply.format != "svg":
            return failed("failed", "unsupported_capability", "the image processor does not process this content")
        try:
            staged = await context.resources.stage(_once(document_bytes(reply)), STRUCTURED_MEDIA_TYPE)
        except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
            return failed("failed", "resource_limit", f"the text could not be staged ({type(error).__name__})")
        result = ReadResult(
            passages=(Passage(locator=Locator(type="whole"), processing=svg_text_processing(), staged=staged),),
            coverage=Coverage(complete=not reply.truncated, inspected=(Locator(type="whole"),)),
        )
        return ProviderResult(outcome="completed", value=result)


class PdfProvider(InspectingProvider):
    """Inspects PDFs, reads the structured representation of selected pages, and finds text and tables in them.

    The service stores each page's representation and answers the document tools from it; ``find`` and
    ``extract_tables`` serve a caller of the provider interface directly, over the pages it selects.
    """

    def _processing(self, method: str) -> Processing:
        """The processing record of a representation this provider makes by ``method``."""
        return pdf_processing(method)

    async def _pages(
        self, content: ContentRequest, context: ProviderExecutionContext
    ) -> Document | ProviderResult[Any]:
        """The worker's document of the selected pages, read by the request's method."""
        pages = content.selection.pages if content.selection is not None else ()
        method = "native" if content.method == "auto" else content.method
        if not pages or content.continuation is not None:
            return failed("failed", "invalid_request", "a PDF is read by its pages, without continuation")
        if method not in _WORKER_METHODS:
            return failed("failed", "unsupported_capability", f"this processor does not read by the {method} method")
        reply = await self._run(content, context, operation="parse", pages=pages, method=_WORKER_METHODS[method])
        if isinstance(reply, ProviderResult):
            return reply
        if not isinstance(reply, Document) or reply.format != "pdf":
            return failed("failed", "unsupported_capability", "the PDF processor does not process this content")
        return reply

    async def find(self, request: FindRequest, context: ProviderExecutionContext) -> ProviderResult[FindResult]:
        if request.match_mode != "literal" or not request.query or request.max_matches < 1:
            return failed("failed", "invalid_request", "this processor finds a nonempty literal text")
        parsed = await self._pages(request.content, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        representation = Representation.of(parsed)
        scope = representation.select(None)
        found, following = representation.find(
            scope, request.query, request.case_sensitive, request.max_matches, request.context_chars
        )
        matches = []
        for item in found:
            uncertain, confidence, method = representation.certainty(item.block)
            matches.append(
                Match(
                    text=representation.text[item.start : item.end],
                    locator=representation.locator(item.block, item.start, item.end),
                    context_before=item.before or None,
                    context_after=item.after or None,
                    uncertain=uncertain,
                    confidence=confidence,
                    confidence_method=method,
                )
            )
        coverage = Coverage(complete=following is None and not parsed.truncated and not parsed.page_failures)
        return ProviderResult(outcome="completed", value=FindResult(matches=tuple(matches), coverage=coverage))

    async def extract_tables(
        self, request: ContentRequest, context: ProviderExecutionContext
    ) -> ProviderResult[TableResult]:
        parsed = await self._pages(request, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        representation = Representation.of(parsed)
        method = "native" if request.method == "auto" else request.method
        processing = self._processing(method)
        result, _ = tables_of(representation, representation.select(None), processing, context.limits.max_items)
        return ProviderResult(outcome="completed", value=result)

    async def render(self, request: RenderRequest, context: ProviderExecutionContext) -> ProviderResult[DerivedResult]:
        content = request.content
        selection = content.selection
        pages = selection.pages if selection is not None else ()
        if not pages or content.continuation is not None:
            return failed("failed", "invalid_request", "a render names the pages to render, without continuation")
        region = selection.region if selection is not None else None
        if region is not None and region.coordinate_space != "points":
            return failed("failed", "invalid_request", "this processor renders a region given in points")
        fields: dict[str, Any] = {
            "pages": list(pages),
            # Not "format": the worker's header names the content's format by that key.
            "image_format": request.format,
            "dpi": request.dpi or DEFAULT_RENDER_DPI,
            "max_pixels": context.limits.max_pixels,
        }
        if region is not None:
            fields["region"] = [region.x, region.y, region.width, region.height]
        if request.max_width is not None:
            fields["max_width"] = request.max_width
        if request.max_height is not None:
            fields["max_height"] = request.max_height
        reply = await self._run(content, context, images=True, operation="render", fields=fields)
        if isinstance(reply, ProviderResult):
            return reply
        if not isinstance(reply, Rendered) or len(reply.images) != len(reply.attachments):
            return failed("failed", "extraction_failed", "the renderer answered with something other than images")
        items = []
        for image, attachment in zip(reply.images, reply.attachments, strict=True):
            try:
                staged = await context.resources.stage(_once(attachment.data), attachment.media_type)
            except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
                return failed(
                    "failed", "resource_limit", f"a rendered page could not be staged ({type(error).__name__})"
                )
            processing = render_processing(request.format, image)
            box = Region("points", *image.region)
            locator = Locator(type="page", page=image.page, region=box)
            items.append(Derived(staged, locator, processing, (content.resource,), attachment.name))
        coverage = Coverage(complete=True, inspected=tuple(item.locator for item in items))
        return ProviderResult(outcome="completed", value=DerivedResult(items=tuple(items), coverage=coverage))

    async def extract_media(
        self, request: MediaRequest, context: ProviderExecutionContext
    ) -> ProviderResult[DerivedResult]:
        """The embedded images of the selected pages, or every page, each once at its first placement.

        The content request's ``continuation`` is the index of the image to start from, as this method returned
        it. Images over ``max_pixels`` are not extracted: coverage names where they are drawn.
        """
        content = request.content
        selection = content.selection
        if selection is not None and selection.region is not None:
            return failed("failed", "invalid_request", "embedded images are selected by page, not by region")
        start = 0
        if content.continuation is not None:
            if not content.continuation.isdigit():
                return failed("failed", "invalid_request", "the continuation is not one this processor returned")
            start = int(content.continuation)
        fields: dict[str, Any] = {
            "start": start,
            "max_pixels": context.limits.max_pixels,
            "media_types": list(request.media_types),
        }
        if selection is not None and selection.pages:
            fields["pages"] = list(selection.pages)
        reply = await self._run(content, context, images=True, operation="media", fields=fields)
        if isinstance(reply, ProviderResult):
            return reply
        if (
            not isinstance(reply, Media)
            or len(reply.images) != len(reply.attachments)
            or any(image.page is None or image.region is None for image in (*reply.images, *reply.oversized))
        ):
            return failed("failed", "extraction_failed", "the extractor answered with something other than images")
        items = []
        for image, attachment in zip(reply.images, reply.attachments, strict=True):
            try:
                staged = await context.resources.stage(_once(attachment.data), attachment.media_type)
            except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
                return failed("failed", "resource_limit", f"an image could not be staged ({type(error).__name__})")
            locator = _page_locator(image)
            processing = media_processing(image)
            items.append(Derived(staged, locator, processing, (content.resource,), image.name))
        oversized = tuple(_page_locator(image) for image in reply.oversized)
        coverage = Coverage(
            complete=not oversized,
            inspected=tuple(item.locator for item in items),
            omitted=oversized,
            description=f"{len(oversized)} images are larger than max_pixels and were not extracted."
            if oversized
            else None,
        )
        following = str(reply.following) if reply.following is not None else None
        result = DerivedResult(items=tuple(items), coverage=coverage, continuation=following)
        return ProviderResult(outcome="completed", value=result)

    async def read(self, request: ReadRequest, context: ProviderExecutionContext) -> ProviderResult[ReadResult]:
        content = request.content
        method = "native" if content.method == "auto" else content.method
        if request.representation != "structured":
            return failed("failed", "unsupported_capability", "this processor reads the structured representation")
        if request.max_chars is not None:
            return failed("failed", "invalid_request", "a PDF's structured representation is read by its pages")
        reply = await self._pages(content, context)
        if isinstance(reply, ProviderResult):
            return reply
        try:
            staged = await context.resources.stage(_once(document_bytes(reply)), STRUCTURED_MEDIA_TYPE)
        except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
            return failed("failed", "resource_limit", f"the pages could not be staged ({type(error).__name__})")
        result = ReadResult(
            passages=(Passage(locator=Locator(type="whole"), processing=self._processing(method), staged=staged),),
            coverage=Coverage(complete=not reply.truncated and not reply.page_failures),
        )
        return ProviderResult(outcome="completed", value=result)


_OFFICE_LIBRARIES = {"docx": "python-docx", "xlsx": "openpyxl", "pptx": "python-pptx"}


def office_processing(format: str, sheet: str | None = None) -> Processing:
    """How the ``office`` provider reads a DOCX or PPTX whole, or one sheet of an XLSX: its version, its
    protocol's and the reading library's. A representation made under any other record is a different one."""
    library = _OFFICE_LIBRARIES[format]
    configuration: tuple[tuple[str, str | int], ...] = (
        ("implementation_version", __version__),
        ("protocol", PROTOCOL_VERSION),
        (library, importlib.metadata.version(library)),
    )
    if sheet is not None:
        configuration = (*configuration, ("sheet", sheet))
    return Processing(
        method="native",
        kind="deterministic",
        implementation_id=OFFICE.implementation_id,
        material_configuration=configuration,
    )


def office_media_processing(format: str, image: PlacedImage) -> Processing:
    """How the ``office`` provider extracted an image, as the file stores it or decoded and written as PNG, then
    where the file places it: its slide or sheet, and the object."""
    base = office_processing(format)
    placement: tuple[tuple[str, str | int], ...] = tuple(
        (name, value)
        for name, value in (("slide", image.slide), ("sheet", image.sheet), ("object", image.object))
        if value is not None
    )
    return replace(base, method="embedded", material_configuration=(*base.material_configuration, *placement))


def _office_locator(image: PlacedImage) -> Locator:
    """Where an Office file places an image: its slide or sheet, or the whole document, and the object."""
    if image.slide is not None:
        return Locator(type="slide", slide=image.slide, object=image.object)
    if image.sheet is not None:
        return Locator(type="sheet", sheet=image.sheet, object=image.object)
    return Locator(type="whole", object=image.object)


def _office_scope(representation: Representation, selection: Selection | None) -> Scope | ProviderResult[Any]:
    """The part of an Office document a request selects, or why the selection is refused."""
    format = representation.document.format
    if selection is not None:
        foreign = [name for name in foreign_selectors(format) if getattr(selection, name, None)]
        if foreign:
            return failed("failed", "invalid_request", f"{format} content cannot be selected by {', '.join(foreign)}")
    try:
        return representation.select(selection)
    except SelectionError as error:
        return failed("failed", "invalid_request", str(error))


def _office_notes(reply: Document, scope: Scope, *more: str | None) -> str | None:
    """The coverage description of an Office answer: the document's notes and what the selection left out."""
    notes = (*more, *reply.notes, *scope.skipped)
    return " ".join(note for note in notes if note)[:1000] or None


class OfficeProvider(InspectingProvider):
    """Inspects DOCX, XLSX and PPTX files, reads a document or presentation whole and a workbook one sheet at a
    time, and extracts the images they place.

    The service stores each representation and answers the document tools from it; ``find`` and
    ``extract_tables`` serve a caller of the provider interface directly, over the same reading.
    """

    async def _parse(
        self, content: ContentRequest, context: ProviderExecutionContext
    ) -> tuple[Document, str | None] | ProviderResult[Any]:
        """The worker's document of the content, and the sheet read for an XLSX."""
        format = content.resource.format
        if format not in OFFICE.formats:
            return failed("failed", "unsupported_capability", "the Office processor does not process this content")
        if content.continuation is not None or content.method not in ("auto", "native"):
            return failed("failed", "invalid_request", "an Office file is read natively, without continuation")
        sheet = content.selection.sheet if content.selection is not None else None
        if format == "xlsx" and not sheet:
            return failed("failed", "invalid_request", "an XLSX file is read one named sheet at a time")
        fields = {"sheet": sheet} if format == "xlsx" else None
        reply = await self._run(content, context, operation="parse", fields=fields)
        if isinstance(reply, ProviderResult):
            return reply
        if not isinstance(reply, Document) or reply.format != format:
            return failed("failed", "unsupported_capability", "the Office processor does not process this content")
        return reply, sheet if format == "xlsx" else None

    async def read(self, request: ReadRequest, context: ProviderExecutionContext) -> ProviderResult[ReadResult]:
        if request.representation != "structured":
            return failed("failed", "unsupported_capability", "this processor reads the structured representation")
        if request.max_chars is not None:
            return failed("failed", "invalid_request", "an Office file's structured representation is read whole")
        parsed = await self._parse(request.content, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        reply, sheet = parsed
        try:
            staged = await context.resources.stage(_once(document_bytes(reply)), STRUCTURED_MEDIA_TYPE)
        except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
            return failed("failed", "resource_limit", f"the document could not be staged ({type(error).__name__})")
        processing = office_processing(reply.format, sheet)
        result = ReadResult(
            passages=(Passage(locator=Locator(type="whole"), processing=processing, staged=staged),),
            coverage=Coverage(complete=not reply.truncated),
        )
        return ProviderResult(outcome="completed", value=result)

    async def find(self, request: FindRequest, context: ProviderExecutionContext) -> ProviderResult[FindResult]:
        if request.match_mode != "literal" or not request.query or request.max_matches < 1:
            return failed("failed", "invalid_request", "this processor finds a nonempty literal text")
        parsed = await self._parse(request.content, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        reply, _ = parsed
        representation = Representation.of(reply)
        scope = _office_scope(representation, request.content.selection)
        if isinstance(scope, ProviderResult):
            return scope
        found, following = representation.find(
            scope,
            request.query,
            request.case_sensitive,
            request.max_matches,
            request.context_chars,
        )
        matches = tuple(
            Match(
                text=representation.text[item.start : item.end],
                locator=representation.locator(item.block, item.start, item.end),
                context_before=item.before or None,
                context_after=item.after or None,
            )
            for item in found
        )
        coverage = Coverage(complete=following is None and not reply.truncated, description=_office_notes(reply, scope))
        return ProviderResult(outcome="completed", value=FindResult(matches=matches, coverage=coverage))

    async def extract_tables(
        self, request: ContentRequest, context: ProviderExecutionContext
    ) -> ProviderResult[TableResult]:
        parsed = await self._parse(request, context)
        if isinstance(parsed, ProviderResult):
            return parsed
        reply, sheet = parsed
        representation = Representation.of(reply)
        processing = office_processing(reply.format, sheet)
        scope = _office_scope(representation, request.selection)
        if isinstance(scope, ProviderResult):
            return scope
        result, _ = tables_of(representation, scope, processing, context.limits.max_items)
        description = _office_notes(reply, scope, result.coverage.description)
        return ProviderResult(
            outcome="completed", value=replace(result, coverage=replace(result.coverage, description=description))
        )

    async def extract_media(
        self, request: MediaRequest, context: ProviderExecutionContext
    ) -> ProviderResult[DerivedResult]:
        """The images the file places, of the selected slides or sheet, or all, each once at its first placement.

        The content request's ``continuation`` is the index of the image to start from, as this method returned
        it. Images over ``max_pixels``, and metafiles, are not extracted, and linked images are never fetched:
        coverage names both.
        """
        content = request.content
        format = content.resource.format
        if format not in OFFICE.formats:
            return failed("failed", "unsupported_capability", "the Office processor does not process this content")
        selection = content.selection
        if selection is not None and (selection.region is not None or selection.pages):
            return failed("failed", "invalid_request", "an Office file's images are selected by slide or sheet")
        start = 0
        if content.continuation is not None:
            if not content.continuation.isdigit():
                return failed("failed", "invalid_request", "the continuation is not one this processor returned")
            start = int(content.continuation)
        fields: dict[str, Any] = {
            "start": start,
            "max_pixels": context.limits.max_pixels,
            "media_types": list(request.media_types),
        }
        if selection is not None and selection.slides:
            fields["slides"] = list(selection.slides)
        if selection is not None and selection.sheet:
            fields["sheet"] = selection.sheet
        reply = await self._run(content, context, images=True, operation="media", fields=fields)
        if isinstance(reply, ProviderResult):
            return reply
        if (
            not isinstance(reply, Media)
            or len(reply.images) != len(reply.attachments)
            or any(image.object is None for image in (*reply.images, *reply.oversized))
        ):
            return failed("failed", "extraction_failed", "the extractor answered with something other than images")
        items = []
        for image, attachment in zip(reply.images, reply.attachments, strict=True):
            try:
                staged = await context.resources.stage(_once(attachment.data), attachment.media_type)
            except Exception as error:  # noqa: BLE001 - any failure of the request's own staging is a result
                return failed("failed", "resource_limit", f"an image could not be staged ({type(error).__name__})")
            processing = office_media_processing(format, image)
            items.append(Derived(staged, _office_locator(image), processing, (content.resource,), image.name))
        oversized = tuple(_office_locator(image) for image in reply.oversized)
        notes = []
        if oversized:
            notes.append(
                f"{len(oversized)} images are larger than max_pixels or are not raster images and were not extracted."
            )
        notes.extend(reply.notes)  # ahead of the linked images, whose list may fill the description
        if reply.external:
            notes.append(f"Linked images are never fetched: {', '.join(reply.external)}.")
        coverage = Coverage(
            complete=not oversized,
            inspected=tuple(item.locator for item in items),
            omitted=oversized,
            description=" ".join(notes)[:1000] or None,
        )
        following = str(reply.following) if reply.following is not None else None
        result = DerivedResult(items=tuple(items), coverage=coverage, continuation=following)
        return ProviderResult(outcome="completed", value=result)


def create(family: Family, instance: InstanceSettings) -> InspectingProvider:
    refuse_network_settings(instance, family.processor)
    kinds: dict[str, type[InspectingProvider]] = {"pdf": PdfProvider, "image": ImageProvider, "office": OfficeProvider}
    kind = kinds.get(family.implementation_id, InspectingProvider)
    return kind(family, int(instance.limits["max_concurrency"]), probe_limits(instance))


def implementation(family: Family) -> Implementation:
    return Implementation(
        implementation_id=family.implementation_id,
        family="content",
        factory=lambda instance: create(family, instance),
        manifest=family.manifest,
        settings_schema=SETTINGS_SCHEMA,
    )
