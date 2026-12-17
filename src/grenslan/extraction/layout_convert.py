"""Docling's layout of the selected PDF pages, with the PDF's own characters, inside a ``layout`` child.

Loaded once in the template (``layout_server``), with the pinned models from ``models_path`` and nothing
downloaded; ``convert`` runs only in a forked child. Each page is converted on its own, so a request reads only
the pages it names. Docling decides the blocks, their reading order and the table cells; the characters in each
native block and cell are PyMuPDF's in the same region (``reconcile``), so a minus sign or superscript stays the
character the PDF holds, and a block whose region cuts characters is uncertain. A region with no characters of
the PDF's own was found by Docling's Tesseract pass and is read again by Tesseract from a 300 dpi rendering of
just that region (``ocr.recognize_area``), which reads small print far better than Docling's 216 dpi page image:
its block is ``source="ocr"`` and uncertain, with the mean of its words' confidences. Headings keep a level and tables
their merged cells as spans. Regions are in points with a top-left origin, as PyMuPDF reports them.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from grenslan.extraction.document import DocumentBuilder, Malformed
from grenslan.extraction.ocr import PSM_AUTO, recognize_area, valid_languages
from grenslan.extraction.pdf import unmapped
from grenslan.extraction.reconcile import LINE_BREAK, characters

type Char = tuple[str, tuple[float, ...]]
type Region = tuple[float, float, float, float]
type Words = list[tuple[float, Region]]
"""Recognized words or lines as (confidence from 0 to 1, box x0, y0, x1, y1 with a top-left origin)."""

type Reader = Callable[[Region], tuple[str, float] | None]
"""Recognizes a region of a page again: its text and mean confidence, or None when nothing is read there."""
MAX_PIXELS = 50_000_000
# Points around a region read again, so a glyph on its edge is read whole.
_MARGIN = 2.0

# Docling's labels as protocol block kinds, with a heading's level; every other text label is a paragraph.
_KINDS: dict[str, tuple[str, int | None]] = {
    "title": ("heading", 1),
    "section_header": ("heading", 2),
    "list_item": ("list_item", None),
}


class DoclingConverter:
    def __init__(self, config: dict[str, Any]) -> None:
        from docling.backend.docling_parse_backend import DoclingParseDocumentBackend
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, TesseractOcrOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        languages = config.get("languages")
        tessdata = config.get("tessdata")
        recognizing = isinstance(tessdata, str) and isinstance(languages, list) and bool(languages)
        self._languages = list(valid_languages(languages)) if recognizing else []
        self._tessdata = Path(tessdata) if isinstance(tessdata, str) else None
        options = PdfPipelineOptions(
            artifacts_path=Path(config["models_path"]),
            do_ocr=recognizing,
            do_table_structure=True,
            generate_parsed_pages=True,
            enable_remote_services=False,
            accelerator_options=AcceleratorOptions(
                device=AcceleratorDevice(config.get("device", "cpu")), num_threads=1
            ),
        )
        if recognizing:
            options.ocr_options = TesseractOcrOptions(
                lang=list(valid_languages(languages)), path=f"{tessdata}/", psm=PSM_AUTO
            )
        self._converter = DocumentConverter(
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=options, backend=DoclingParseDocumentBackend)
            }
        )
        self._converter.initialize_pipeline(InputFormat.PDF)

    def convert(self, header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
        from docling.datamodel.base_models import ConversionStatus, DocumentStream

        from grenslan.extraction.layout_server import document_builder
        from grenslan.extraction.pdf import open_pdf

        pages = header.get("pages")
        if not isinstance(pages, list) or not pages or not all(isinstance(page, int) and page > 0 for page in pages):
            raise Malformed("a layout request names the pages to convert")
        builder = document_builder(header)
        with open_pdf(body) as pdf:
            for number in pages:
                if number > pdf.page_count:
                    raise Malformed(f"the document has {pdf.page_count} pages")
                result = self._converter.convert(
                    DocumentStream(name="content.pdf", stream=io.BytesIO(body)),
                    page_range=(number, number),
                    raises_on_error=False,
                )
                if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
                    builder.page_failure(number, "malformed", "the page's layout could not be read")
                    continue
                parsed = result.pages[0].parsed_page if result.pages else None
                chars = page_characters(pdf[number - 1])
                reader = self._reader(pdf[number - 1], _max_pixels(header))
                if not add_page(builder, result.document, number, chars, ocr_words(parsed), reader):
                    break
        return builder.reply(), []

    def _reader(self, page: Any, max_pixels: int) -> Reader | None:
        if not self._languages or self._tessdata is None:
            return None
        languages, tessdata = self._languages, self._tessdata

        def read(region: Region) -> tuple[str, float] | None:
            import pymupdf

            x, y, width, height = region
            area = pymupdf.Rect(x - _MARGIN, y - _MARGIN, x + width + _MARGIN, y + height + _MARGIN) & page.rect
            if area.is_empty:
                return None
            found = recognize_area(page, area, languages=languages, tessdata=tessdata, max_pixels=max_pixels)
            if not found:
                return None
            text = "\n".join(block.text for block in found)
            scores = [block.confidence or 0.0 for block in found]
            return text, round(sum(scores) / len(scores), 4)

        return read


def _max_pixels(header: dict[str, object]) -> int:
    value = header.get("max_pixels")
    return value if isinstance(value, int) and 0 < value <= MAX_PIXELS else MAX_PIXELS


def page_characters(page: Any) -> list[Char]:
    """The page's characters with their boxes, in PyMuPDF's order, each line ended by ``LINE_BREAK``."""
    found: list[Char] = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                found += [(char["c"], tuple(char["bbox"])) for char in span["chars"]]
            found.append((LINE_BREAK, (0.0, 0.0, 0.0, 0.0)))
    return found


def ocr_words(parsed: Any) -> Words:
    """What Tesseract recognized on the page: its words, or its lines where Docling keeps only lines."""
    if parsed is None:
        return []
    words: Words = []
    cells = [cell for cell in parsed.word_cells if cell.from_ocr] or parsed.textline_cells
    for cell in cells:
        if not cell.from_ocr:
            continue
        box = cell.rect.to_bounding_box()
        if str(box.coord_origin.value) != "TOPLEFT":
            box = box.to_top_left_origin(page_height=parsed.dimension.height)
        words.append((float(cell.confidence), (box.l, box.t, box.r, box.b)))
    return words


def confidence(region: Region, words: Words) -> float:
    """The mean confidence of the recognized words whose centers lie in the region; 0 when there are none, as
    for text Docling recognized that Tesseract's own results do not place in the region."""
    x, y, width, height = region
    scores = [
        score
        for score, (x0, y0, x1, y1) in words
        if x <= (x0 + x1) / 2 <= x + width and y <= (y0 + y1) / 2 <= y + height
    ]
    return round(sum(scores) / len(scores), 4) if scores else 0.0


def _region(box: Any, height: float) -> Region:
    if str(box.coord_origin.value) != "TOPLEFT":
        box = box.to_top_left_origin(page_height=height)
    return (box.l, box.t, box.r - box.l, box.b - box.t)


def add_page(
    builder: DocumentBuilder,
    document: Any,
    number: int,
    chars: Sequence[Char],
    words: Words,
    reader: Reader | None = None,
) -> bool:
    """Add the page's blocks and tables in Docling's reading order; False once the reply is full."""
    from docling_core.types.doc.common.content_layer import ContentLayer
    from docling_core.types.doc.items.table.table import TableItem

    page = document.pages.get(number)
    if page is None:
        return True
    height = page.size.height
    # Page headers, footers and page numbers are Docling's "furniture": the PDF's text all the same, so kept.
    layers = {ContentLayer.BODY, ContentLayer.FURNITURE}
    for item, _level in document.iterate_items(included_content_layers=layers):
        provenance = [prov for prov in getattr(item, "prov", []) if prov.page_no == number]
        if not provenance:
            continue
        region = _region(provenance[0].bbox, height)
        if isinstance(item, TableItem):
            if not _add_table(builder, item, number, region, height, chars):
                return False
            continue
        docling_text = getattr(item, "text", None)
        if not docling_text:
            continue
        native, ambiguous = characters(region, chars)
        kind, level = _KINDS.get(str(getattr(item.label, "value", item.label)), ("paragraph", None))
        # Characters the font does not map are not the source's text: the region is recognized when OCR is
        # configured, and otherwise kept, marked uncertain.
        garbled = bool(native) and unmapped(native)
        if native and not (garbled and reader is not None):
            added = builder.add(kind, native, level=level, page=number, region=region, uncertain=ambiguous or garbled)
        else:
            again = reader(region) if reader is not None else None
            text, score = again if again is not None else (docling_text, confidence(region, words))
            added = builder.add(
                kind, text, level=level, page=number, region=region, source="ocr", confidence=score, uncertain=True
            )
        if not added:
            return False
    return True


def _add_table(
    builder: DocumentBuilder, item: Any, number: int, region: Region, height: float, chars: Sequence[Char]
) -> bool:
    """A table's rows as blocks and its cells, each with the PDF's characters where it has them."""
    data = item.data
    rows: dict[int, list[str]] = {}
    cells: list[dict[str, object]] = []
    for cell in data.table_cells:
        text, uncertain = cell.text or "", False
        cell_region = _region(cell.bbox, height) if cell.bbox is not None else None
        if cell_region is not None:
            native, ambiguous = characters(cell_region, chars)
            text, uncertain = (native, ambiguous or unmapped(native)) if native else (text, bool(text))
        row, column = cell.start_row_offset_idx, cell.start_col_offset_idx
        cells.append(
            builder.cell(
                row + 1,
                column + 1,
                text,
                header=bool(cell.column_header),
                row_span=max(1, cell.end_row_offset_idx - row),
                column_span=max(1, cell.end_col_offset_idx - column),
                uncertain=uncertain,
                region=cell_region,
            )
        )
        rows.setdefault(row, []).append(text)
    first = builder.block_count + 1
    for row in sorted(rows):
        if not builder.add("table_row", "\t".join(rows[row]), page=number, region=region):
            return False
    if builder.block_count >= first and data.num_rows >= 1 and data.num_cols >= 1:
        builder.table(first, None, data.num_rows, data.num_cols, cells)
    return True
