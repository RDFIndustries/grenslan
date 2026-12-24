"""The ``tesseract`` OCRProvider: Tesseract, in process through ``tesserocr``, inside the confined parser worker
(PC-047).

It recognizes PDF pages, or one region of a page, and answers blocks of recognized text in Tesseract's reading
order, each with its page region in points and its confidence (the mean of its words', ``tesseract-word-mean``).
Its languages are the instance's ``ocr.languages`` (English by default), or a request's own; each must be
installed as Tesseract language data, which the image provides from Debian. Recognized text is never the
document's own: the processing record is ``kind: "ocr"`` and names the engine, its version and the languages.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
from pathlib import Path
from typing import Any, cast

from grenslan import __version__
from grenslan.extraction.ocr import (
    LANGUAGE,
    OCR_FRAME_WINDOW,
    TESSDATA_DIRECTORIES,
    missing_languages,
    tessdata_directory,
)
from grenslan.extraction.protocol import CONFIDENCE_METHODS, PROTOCOL_VERSION
from grenslan.extraction.replies import Document, HostFailure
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
    CapabilityDeclaration,
    ContentRequest,
    Coverage,
    Format,
    Health,
    Issue,
    LifecycleContext,
    Locator,
    OCRBlock,
    OCRRequest,
    OCRResult,
    Processing,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    Region,
)
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings

IMPLEMENTATION_ID = "tesseract"
DEFAULT_LANGUAGES = ("eng",)
FORMATS: tuple[Format, ...] = ("pdf", "png", "jpeg", "webp", "tiff", "gif", "svg")
SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
SETTINGS_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}
MANIFEST = Path(__file__).with_name("tesseract.manifest.json")
LIMITATIONS = (
    "Recognized text is never the document's own: every block is uncertain, with Tesseract's mean word confidence.",
    "Pages are rasterized at 300 dpi, or less where a page would exceed max_pixels.",
    "Only languages installed as Tesseract language data are read; English and script detection are installed.",
    "A region of a PDF is recognized on one page, in PDF points; a region of an image is in its displayed pixels "
    "or normalized, on each frame read.",
    "An image is read as displayed, after its EXIF orientation; at most 8 frames are read in one request.",
    "An SVG is drawn by MuPDF for recognition, without its stylesheets.",
    "Handwriting is not recognized.",
)


def _engine_version() -> str | None:
    try:
        return importlib.metadata.version("tesserocr")
    except importlib.metadata.PackageNotFoundError:
        return None


def ocr_processing(languages: tuple[str, ...], engine: str) -> Processing:
    """How the ``tesseract`` provider recognized text: its version, its protocol's, the engine's and the languages."""
    return Processing(
        method="ocr",
        kind="ocr",
        implementation_id=IMPLEMENTATION_ID,
        material_configuration=(
            ("implementation_version", __version__),
            ("protocol", PROTOCOL_VERSION),
            ("engine", "tesseract"),
            ("tesserocr", engine),
            ("languages", "+".join(languages)),
        ),
    )


class TesseractProvider:
    def __init__(self, languages: tuple[str, ...], max_concurrency: int, probe: WorkerLimits) -> None:
        self._languages = languages
        self._slots = asyncio.Semaphore(max_concurrency)
        self._probe_limits = probe
        self._health = Health(state="ready")

    @property
    def languages(self) -> tuple[str, ...]:
        """The instance's languages: what it recognizes by default, and what ``pdf-layout`` recognizes in."""
        return self._languages

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="ocr",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=(CapabilityDeclaration(capability="ocr.recognize", formats=FORMATS, limitations=LIMITATIONS),),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=IMPLEMENTATION_ID,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        problem = None
        if _engine_version() is None:
            problem = "tesserocr is not installed: the image's layout extra provides it"
        elif missing := missing_languages(self._languages, TESSDATA_DIRECTORIES):
            problem = f"Tesseract language data is not installed for: {', '.join(missing)}"
        else:
            problem = await confinement_problem(self._probe_limits, context.deadline_monotonic)
        if problem is None:
            self._health = Health(state="ready")
            return ProviderResult(outcome="completed", value=self._health)
        issue = Issue(code="provider_unavailable", message=problem)
        self._health = Health(state="unavailable", unavailable_capabilities=("ocr.recognize",), issues=(issue,))
        return ProviderResult(outcome="failed", value=self._health, issues=(issue,))

    async def health(self, context: LifecycleContext) -> Health:
        return self._health

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    def _fields(self, request: OCRRequest) -> tuple[list[int], dict[str, object]] | ProviderResult[Any]:
        """The pages and worker fields for the request, or the failed result that explains why there are none.

        A PDF's pages are passed as pages; an image's frames, and its region, travel in the fields."""
        if request.resource.format not in FORMATS:
            return failed("failed", "unsupported_capability", "the tesseract provider recognizes PDFs and images only")
        selection = request.selection
        image = request.resource.format != "pdf"
        if selection is None or not (selection.frames if image else selection.pages):
            named = "an image names the frames" if image else "a PDF names the pages"
            return failed("failed", "invalid_request", f"OCR of {named} to recognize")
        if image and len(selection.frames) > OCR_FRAME_WINDOW:
            return failed(
                "failed", "invalid_request", f"OCR reads at most {OCR_FRAME_WINDOW} frames of an image at once"
            )
        languages = request.languages or self._languages
        if not all(LANGUAGE.fullmatch(language) for language in languages):
            return failed("failed", "invalid_request", "OCR languages are Tesseract language codes, such as eng")
        if missing := missing_languages(languages, TESSDATA_DIRECTORIES):
            return failed(
                "failed",
                "unsupported_capability",
                f"Tesseract language data is not installed for: {', '.join(missing)}",
            )
        tessdata = tessdata_directory(languages, TESSDATA_DIRECTORIES)
        if tessdata is None:
            return failed(
                "failed", "invalid_request", "no one Tesseract language-data directory holds every requested language"
            )
        fields: dict[str, object] = {"languages": list(languages), "tessdata": str(tessdata)}
        if image:
            fields["frames"] = list(selection.frames)
            if selection.region is not None:
                region = selection.region
                if region.coordinate_space not in ("pixels", "normalized"):
                    return failed(
                        "failed", "invalid_request", "a region of an image is in pixels or normalized, not points"
                    )
                fields["region"] = [region.coordinate_space, region.x, region.y, region.width, region.height]
            return [], fields
        if selection.region is not None:
            region = selection.region
            if len(selection.pages) != 1 or region.coordinate_space != "points":
                return failed("failed", "invalid_request", "a region is recognized on one page, in PDF points")
            fields["region"] = [region.x, region.y, region.width, region.height]
        return list(selection.pages), fields

    async def recognize(self, request: OCRRequest, context: ProviderExecutionContext) -> ProviderResult[OCRResult]:
        engine = _engine_version()
        if engine is None:
            return failed("failed", "provider_unavailable", "tesserocr is not installed")
        planned = self._fields(request)
        if isinstance(planned, ProviderResult):
            return planned
        pages, fields = planned
        limits = worker_limits(context.limits)
        content = await read_content(ContentRequest(request.resource), context, limits.input_bytes)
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
                    operation="ocr",
                    pages=pages or None,
                    fields=fields,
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
        if not isinstance(reply, Document) or any(block.source != "ocr" for block in reply.blocks):
            return failed("failed", "extraction_failed", "the worker answered OCR with something other than OCR text")
        if any(block.confidence is None for block in reply.blocks):
            return failed("failed", "extraction_failed", "the worker answered recognized text without its confidence")
        blocks = tuple(
            OCRBlock(
                text=block.text,
                locator=Locator(
                    type="frame",
                    frame=block.page,
                    region=Region("pixels", *block.region) if block.region is not None else None,
                )
                if pages == []
                else Locator(
                    type="page",
                    page=block.page if block.page is not None else pages[0],
                    region=Region("points", *block.region) if block.region is not None else None,
                ),
                reading_order=order,
                confidence=block.confidence,
                confidence_method=CONFIDENCE_METHODS[0],
            )
            for order, block in enumerate(reply.blocks)
        )
        languages = tuple(cast(list[str], fields["languages"]))
        result = OCRResult(
            blocks=blocks,
            processing=ocr_processing(languages, engine),
            coverage=Coverage(
                complete=not reply.truncated,
                description="The recognized text reached the output limit; later blocks are omitted."
                if reply.truncated
                else None,
            ),
        )
        notes = tuple(Issue(code="unsupported_capability", message=note) for note in reply.notes)
        return ProviderResult(outcome="completed", value=result, issues=notes)


def create(instance: InstanceSettings) -> TesseractProvider:
    refuse_network_settings(instance, "Tesseract OCR provider")
    settings = instance.settings.get("ocr") or {}
    languages = tuple(settings.get("languages") or DEFAULT_LANGUAGES)
    if settings.get("model_assisted"):
        raise ConfigurationProblem("/ocr/model_assisted", "the tesseract provider does not use model assistance")
    for language in languages:
        if not LANGUAGE.fullmatch(language):
            raise ConfigurationProblem("/ocr/languages", f"{language!r} is not a Tesseract language code")
    return TesseractProvider(languages, int(instance.limits["max_concurrency"]), probe_limits(instance))


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="ocr",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
