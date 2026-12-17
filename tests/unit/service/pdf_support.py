"""A stand-in for the PDF parser worker and a provider set with the ``pdf`` processor, for the service's page tests."""

from __future__ import annotations

import copy
import io
from pathlib import Path
from typing import Any

from artifact_support import APP_A, Harness, chunks, facts, invocation
from PIL import Image

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import ocr_provider
from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import (
    Attachment,
    Block,
    DocTable,
    Document,
    HostFailure,
    Inspected,
    Media,
    OutlineEntry,
    PageFact,
    PageFailure,
    PlacedImage,
    Rendered,
    RenderedImage,
    TableCell,
    parse_frame,
)
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
PDF_BYTES = b"%PDF-1.7\n% a stand-in: the worker is replaced, so these bytes are never parsed\n"


def page_blocks(page: int, *, ocr: bool = False) -> tuple[Block, ...]:
    if ocr:
        return (
            Block(
                "paragraph",
                f"Scanned text of page {page}",
                page=page,
                region=(72.0, 72.0, 300.0, 20.0),
                source="ocr",
                confidence=0.9,
                uncertain=True,
            ),
        )
    return (
        Block("paragraph", f"Page {page}", page=page, region=(72.0, 60.0, 80.0, 16.0)),
        Block("paragraph", f"Body of page {page} names Ohm Ω.", page=page, region=(72.0, 90.0, 300.0, 12.0)),
    )


def picture(size: tuple[int, int], format: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, format=format)
    return out.getvalue()


async def checking(media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
    """The confined ``check`` operation, run in this process: the stand-in for the worker the service starts."""
    reply, attachments = handle({**kwargs["fields"], "operation": "check", "media_type": media_type}, body)
    return parse_frame(encode_reply(reply, attachments), max_items=100)


class PdfWorker:
    """Answers each request with the requested pages: two blocks per page, or one recognized block for ``ocr``.

    ``count`` pages exist; ``failures`` maps a page to the failure code the worker reports for it; ``tables`` puts a
    two-by-two table on the named pages; ``outline`` and ``kinds`` shape inspection.
    """

    def __init__(
        self,
        count: int = 300,
        *,
        failures: dict[int, str] | None = None,
        tables: frozenset[int] = frozenset(),
        outline: tuple[OutlineEntry, ...] = (),
        kinds: dict[int, str] | None = None,
        broken: HostFailure | None = None,
        mislabel: bool = False,
        embedded: tuple[tuple[int, str, int], ...] = (),
    ) -> None:
        self.count = count
        self.failures = failures or {}
        self.tables = tables
        self.outline = outline
        self.kinds = kinds or {}
        self.broken = broken
        self.mislabel = mislabel
        self.embedded = embedded
        self.calls: list[dict[str, Any]] = []

    def _rendered(self, fields: dict[str, Any]) -> Rendered:
        """A small image per page: its size is the page box, or the region, at the dpi asked, as the renderer's is.
        With ``mislabel`` the bytes are JPEG while the reply says PNG."""
        x, y, width, height = fields.get("region", [0.0, 0.0, 612.0, 792.0])
        dpi = int(fields["dpi"])
        images, attachments = [], []
        for page in fields["pages"]:
            columns, rows = max(1, round(width * dpi / 72)), max(1, round(height * dpi / 72))
            data = picture((columns, rows), "JPEG" if self.mislabel or fields["image_format"] == "jpeg" else "PNG")
            media_type = "image/jpeg" if fields["image_format"] == "jpeg" else "image/png"
            images.append(RenderedImage(page, (x, y, width, height), dpi, columns, rows))
            attachments.append(Attachment(f"page-{page}.png", media_type, data))
        return Rendered(tuple(images), tuple(attachments))

    def _media(self, fields: dict[str, Any], max_items: int) -> Media:
        """``embedded`` as (page, format, side) images: each a square of ``side`` pixels drawn at the same place."""
        wanted = fields.get("pages")
        listed = [entry for entry in self.embedded if wanted is None or entry[0] in wanted]
        images: list[PlacedImage] = []
        oversized: list[PlacedImage] = []
        attachments: list[Attachment] = []
        start = int(fields["start"])
        for index, (page, format, side) in enumerate(listed):
            if index < start:
                continue
            if len(images) + len(oversized) >= max_items:
                return Media(tuple(images), tuple(oversized), index, tuple(attachments))
            placed = PlacedImage(page, (72.0, 80.0, 120.0, 80.0), f"Im{index + 1}")
            if side * side > int(fields["max_pixels"]):
                oversized.append(placed)
                continue
            media_type = f"image/{format.lower()}"
            if fields["media_types"] and media_type not in fields["media_types"]:
                continue
            images.append(placed)
            attachments.append(Attachment(f"image-{index + 1}.png", media_type, picture((side, side), format)))
        return Media(tuple(images), tuple(oversized), None, tuple(attachments))

    @property
    def parsed_pages(self) -> list[list[int]]:
        return [list(call["pages"]) for call in self.calls if call.get("operation", "parse") == "parse"]

    async def __call__(
        self, media_type: str, format: str | None, body: bytes, **kwargs: Any
    ) -> Document | Inspected | Rendered | Media | HostFailure:
        self.calls.append({"media_type": media_type, "body": body, **kwargs})
        if self.broken is not None:
            return self.broken
        if kwargs.get("operation") == "render":
            return self._rendered(kwargs["fields"])
        if kwargs.get("operation") == "media":
            return self._media(kwargs["fields"], kwargs["limits"].items)
        if kwargs.get("operation") == "inspect":
            # As the worker does: the named pages, or the first pages up to the item limit.
            listed = kwargs.get("pages") or range(1, min(self.count, kwargs["limits"].items) + 1)
            facts = tuple(
                PageFact(page, 612.0, 792.0, self.kinds.get(page, "native"), 40)
                for page in listed
                if page <= self.count
            )
            return Inspected(
                "pdf", {"title": "Stand-in"}, {"pages": self.count}, None, False, False, (), facts, self.outline
            )
        pages = list(kwargs["pages"])
        ocr = kwargs.get("operation") == "ocr"
        blocks: list[Block] = []
        tables: list[DocTable] = []
        failures: list[PageFailure] = []
        for page in pages:
            if page > self.count:
                failures.append(PageFailure(page, "unsupported", f"the document has {self.count} pages"))
                continue
            if page in self.failures:
                failures.append(PageFailure(page, self.failures[page], "the page could not be read"))  # type: ignore[arg-type]
                continue
            blocks.extend(page_blocks(page, ocr=ocr or self.kinds.get(page) == "scanned"))
            if page in self.tables:
                first = len(blocks) + 1
                blocks.append(Block("table_row", "Load\tUnit", page=page, region=(72.0, 200.0, 200.0, 20.0)))
                blocks.append(Block("table_row", "5\tkN", page=page, region=(72.0, 220.0, 200.0, 20.0)))
                cells = tuple(
                    TableCell(
                        row,
                        column,
                        text,
                        header=row == 1,
                        region=(72.0 + 100 * (column - 1), 180.0 + 20 * row, 100.0, 20.0),
                    )
                    for (row, column), text in {(1, 1): "Load", (1, 2): "Unit", (2, 1): "5", (2, 2): "kN"}.items()
                )
                tables.append(DocTable(first, 2, 2, cells))
        return Document(
            "pdf",
            {},
            tuple(blocks),
            (),
            (),
            (),
            False,
            tables=tuple(tables),
            page=pages[0] if len(pages) == 1 else None,
            page_failures=tuple(failures),
        )


OCR_INSTANCE = {
    "family": "ocr",
    "implementation": "tesseract",
    "enabled": True,
    "limits": {},
    "ocr": {"model_assisted": False, "languages": ["eng"]},
}


def add_ocr(data: dict[str, Any]) -> dict[str, Any]:
    """``data`` with the ``tesseract`` instance ``reader`` serving recognition."""
    data["providers"]["reader"] = copy.deepcopy(OCR_INSTANCE)
    data["routing"]["ocr"] = ["reader"]
    return data


def recognize_with(monkeypatch: Any, worker: PdfWorker) -> None:
    """Answer the ``tesseract`` provider's requests with ``worker``, as if Tesseract and its data were installed."""
    monkeypatch.setattr(ocr_provider, "run_extraction", worker)
    monkeypatch.setattr(ocr_provider, "_engine_version", lambda: "5.5.4")
    monkeypatch.setattr(ocr_provider, "missing_languages", lambda languages, *rest: [])
    monkeypatch.setattr(ocr_provider, "tessdata_directory", lambda languages, *rest: Path("/tessdata"))


def with_pdf(*, ocr: bool = False, **limits: int) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    data["providers"]["pdf"] = {"family": "content", "implementation": "pdf", "enabled": True, "limits": limits}
    data["routing"]["content"] = ["pdf"]
    return add_ocr(data) if ocr else data


async def pdf_providers(*, ocr: bool = False, **limits: int) -> ProviderSet:
    registry = builtin_registry()
    config = validate_provider_config(with_pdf(ocr=ocr, **limits), registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver)


async def pdf_original(h: Harness, context: Any = APP_A, data: bytes = PDF_BYTES) -> dict[str, Any]:
    capture = h.store.open_capture(context, facts("https://example.test/report.pdf"))
    published = await h.store.publish(invocation(context), capture, chunks([data]), media_type="application/pdf")
    assert published.artifact is not None
    return published.artifact
