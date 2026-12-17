"""The ``pdf-layout`` content provider: Docling's layout with the PDF's own characters, in the ``layout`` profile.

It reads, finds and tabulates PDF pages as the ``pdf`` provider does, from a document of the selected pages, but
the document comes from the instance's ``LayoutPool`` (a confined Docling template and its forked children) rather
than from a fresh parser worker. Its blocks follow Docling's reading order and table structure; a region with no
text of the PDF's own is read by Tesseract with the languages the ``tesseract`` instance names (``use_ocr``), and
without them a page with no text of its own is reported as not read. At most ``LAYOUT_PAGES`` pages (or
``LAYOUT_PAGES_GPU`` on a GPU) are converted in one call.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from grenslan import __version__
from grenslan.extraction.families import Family, PdfProvider
from grenslan.extraction.layout_models import verify
from grenslan.extraction.layout_pool import LAYOUT_SETTINGS_SCHEMA, LayoutPool, LayoutSettings, layout_settings
from grenslan.extraction.ocr import tessdata_directory
from grenslan.extraction.protocol import PROTOCOL_VERSION, ProtocolViolation
from grenslan.extraction.replies import Document, HostFailure, parse_frame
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
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable, WorkerLimits
from grenslan.providers.contract import (
    ContentRequest,
    Health,
    Issue,
    LifecycleContext,
    Processing,
    ProviderExecutionContext,
    ProviderResult,
    Scalar,
)
from grenslan.providers.registry import Implementation, InstanceSettings

LAYOUT_PAGES = 8
LAYOUT_PAGES_GPU = 32
PDF_LAYOUT = Family(
    "pdf-layout",
    "PDF layout processor",
    ("pdf",),
    (
        "Blocks, reading order, headings and tables are Docling's layout; their characters are the PDF's own.",
        "A block or cell whose region cuts through characters is marked uncertain.",
        "Regions with no text of the PDF's own are recognized by Tesseract and marked uncertain, with a confidence.",
        "Without a tesseract instance, a page with no text of its own is reported as not read.",
        "A merged cell is kept as a span where the table model finds it; row spans are often read as one row.",
        "At most 8 pages are converted in one call on a CPU, 32 on a GPU.",
        "A PDF that needs a password is not processed.",
    ),
    ("content.read", "content.find", "content.tables"),
)


def layout_processing(languages: Sequence[str]) -> Processing:
    """How ``pdf-layout`` makes a page's representation: its version, its protocol's, Docling's, MuPDF's and, when
    regions are recognized, Tesseract's and the languages. A representation made under any other record is a
    different representation."""
    configuration: list[tuple[str, Scalar]] = [
        ("implementation_version", __version__),
        ("protocol", PROTOCOL_VERSION),
        ("docling", importlib.metadata.version("docling-slim")),
        ("pymupdf", importlib.metadata.version("pymupdf")),
    ]
    if languages:
        configuration += [
            ("engine", "tesseract"),
            ("tesserocr", importlib.metadata.version("tesserocr")),
            ("languages", "+".join(languages)),
        ]
    return Processing(
        method="layout",
        kind="deterministic",
        implementation_id=PDF_LAYOUT.implementation_id,
        material_configuration=tuple(configuration),
    )


class LayoutProvider(PdfProvider):
    def __init__(self, max_concurrency: int, probe: WorkerLimits, settings: LayoutSettings) -> None:
        super().__init__(PDF_LAYOUT, max_concurrency, probe)
        self._settings = settings
        self._languages: tuple[str, ...] = ()
        self._pool: LayoutPool | None = None
        self._replaced: list[LayoutPool] = []

    def use_ocr(self, languages: Sequence[str] | None) -> None:
        """Recognize regions with no text of their own in ``languages``, or leave them unread with None. A
        change takes effect with the next template the pool starts."""
        chosen = tuple(languages or ())
        if chosen != self._languages:
            self._languages = chosen
            if self._pool is not None:
                # Its template still holds the models; it is closed at the next request or at shutdown.
                self._replaced.append(self._pool)
            self._pool = None

    @property
    def page_limit(self) -> int:
        return LAYOUT_PAGES if self._settings.device == "cpu" else LAYOUT_PAGES_GPU

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        missing = [name for name in ("docling", "tesserocr", "torch") if importlib.util.find_spec(name) is None]
        problems = [f"{missing[0]} is not installed (the layout extra)"] if missing else []
        problems = problems or verify(Path(self._settings.models_path))
        if problems:
            issue = Issue(code="provider_unavailable", message=f"the layout models are not usable: {problems[0]}")
            capabilities = PDF_LAYOUT.capabilities
            self._health = Health(state="unavailable", unavailable_capabilities=capabilities, issues=(issue,))
            return ProviderResult(outcome="failed", value=self._health, issues=(issue,))
        return await super().initialize(context)

    async def _close_replaced(self) -> None:
        while self._replaced:
            await self._replaced.pop().close()

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        await self._close_replaced()
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
        return ProviderResult(outcome="completed", value=None)

    def _processing(self, method: str) -> Processing:
        return layout_processing(self._languages)

    def _layout_pool(self, limits: WorkerLimits) -> LayoutPool:
        if self._pool is None:
            tessdata = tessdata_directory(self._languages) if self._languages else None
            self._pool = LayoutPool(
                self._settings,
                limits,
                languages=self._languages if tessdata is not None else (),
                tessdata=str(tessdata) if tessdata is not None else None,
            )
        return self._pool

    async def _pages(
        self, content: ContentRequest, context: ProviderExecutionContext
    ) -> Document | ProviderResult[Any]:
        await self._close_replaced()
        pages = content.selection.pages if content.selection is not None else ()
        if not pages or content.continuation is not None:
            return failed("failed", "invalid_request", "a PDF is read by its pages, without continuation")
        if content.method not in ("auto", "layout"):
            message = f"this processor does not read by the {content.method} method"
            return failed("failed", "unsupported_capability", message)
        if len(pages) > self.page_limit:
            message = f"this processor converts at most {self.page_limit} pages at once"
            return failed("failed", "invalid_request", message)
        limits = worker_limits(context.limits)
        body = await read_content(content, context, limits.input_bytes)
        if isinstance(body, ProviderResult):
            return body
        header = {"format": "pdf", "pages": list(pages), "max_items": limits.items, "max_pixels": 50_000_000}
        try:
            await take_slot(self._slots, context)
            try:
                frame = await self._layout_pool(limits).convert(
                    body[0],
                    header,
                    deadline_monotonic=context.deadline_monotonic,
                    cancellation=context.cancellation,
                    # Providers are not given the caller's identity, so a GPU worker serves one request's
                    # budget: the strictest separation, at the cost of reloading the models each time.
                    owner=context.budget_handle,
                    limits=limits,
                )
            finally:
                self._slots.release()
            reply = parse_frame(frame, max_items=limits.items)
        except ExtractionUnavailable as error:
            return failed("failed", "provider_unavailable", str(error))
        except ExtractionFailed as error:
            outcome, code = WORKER_FAILURES[error.code]
            return failed(outcome, code, str(error))
        except ProtocolViolation as error:
            return failed("failed", "extraction_failed", f"the layout worker broke the protocol: {error}")
        if isinstance(reply, HostFailure):
            return failed("failed", HOST_FAILURES[reply.code], reply.message)
        if not isinstance(reply, Document) or reply.format != "pdf":
            return failed("failed", "extraction_failed", "the layout worker answered other than was asked")
        return reply


def create(instance: InstanceSettings) -> LayoutProvider:
    refuse_network_settings(instance, PDF_LAYOUT.processor)
    settings = layout_settings(instance.settings.get("adapter_settings") or {})
    return LayoutProvider(int(instance.limits["max_concurrency"]), probe_limits(instance), settings)


def implementation() -> Implementation:
    return Implementation(
        implementation_id=PDF_LAYOUT.implementation_id,
        family="content",
        factory=create,
        manifest=PDF_LAYOUT.manifest,
        settings_schema=LAYOUT_SETTINGS_SCHEMA,
    )
