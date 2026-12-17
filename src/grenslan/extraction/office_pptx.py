"""PPTX reading in the parser worker: slides in order, each object named, speaker notes after their slide (PC-045).

Every slide is read, a hidden one included with each of its blocks marked
``hidden``, so the service decides whether to show it. A slide's title comes
first as a level-1 heading, then its shapes in their order on the slide: each
paragraph of a text frame, each table as ``table_row`` blocks with its spans,
and the contents of groups, walked without recursion and no deeper than
``max_depth``. Each block names its object by the shape's name and id; notes
are named ``notes``. Charts and diagrams are counted, not read; pictures carry
no text here (``document_media`` extracts them). The package was checked
(``grenslan.extraction.office``) before this module opens it.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from typing import Any

from lxml import etree

from grenslan.extraction.document import DocumentBuilder, LimitExceeded, Malformed, clean
from grenslan.extraction.protocol import MAX_SPAN, METADATA_CHARS

_CHART_URIS = frozenset({
    "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "http://schemas.openxmlformats.org/drawingml/2006/diagram",
})  # fmt: skip
_CONTENT_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"


def _open(body: bytes) -> Any:
    import pptx  # only PPTX requests pay for importing python-pptx

    try:
        return pptx.Presentation(io.BytesIO(body))
    except (KeyError, ValueError, zipfile.BadZipFile, etree.XMLSyntaxError) as error:
        raise Malformed("the PPTX file's structure could not be read") from error


def _hidden(slide: Any) -> bool:
    return slide._element.get("show") in ("0", "false")


def _name(shape: Any) -> str:
    return f"{shape.name} #{shape.shape_id}"


def _is_chart(shape: Any) -> bool:
    graphic = shape._element.find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}graphicData")
    return graphic is not None and graphic.get("uri") in _CHART_URIS


def _shapes(shapes: Any, max_depth: int) -> Iterator[Any]:
    """The shapes in slide order, a group's contents in place of the group, no deeper than ``max_depth`` groups."""
    from pptx.shapes.group import GroupShape

    pending: list[Iterator[Any]] = [iter(shapes)]
    while pending:
        shape = next(pending[-1], None)
        if shape is None:
            pending.pop()
            continue
        # Asking a shape its type raises for a valid shape with no geometry, so a group is told by its class.
        if isinstance(shape, GroupShape):
            if len(pending) > max_depth:
                raise LimitExceeded(f"the slide's groups nest deeper than {max_depth} levels")
            pending.append(iter(shape.shapes))
            continue
        yield shape


def _paragraphs(frame: Any) -> list[str]:
    texts = (paragraph.text.replace("\v", "\n").strip() for paragraph in frame.paragraphs)
    return [text for text in texts if text]


class _Slide:
    def __init__(self, builder: DocumentBuilder, number: int, hidden: bool) -> None:
        self._builder = builder
        self._number = number
        self._hidden = hidden

    def add(self, kind: str, text: str, shape: str, **extra: Any) -> bool:
        return self._builder.add(kind, text, slide=self._number, shape=shape, hidden=self._hidden, split=True, **extra)

    def table(self, shape: Any) -> bool:
        table = shape.table
        rows, columns = len(table.rows), len(table.columns)
        cells = []
        first = None
        for row in range(rows):
            texts = []
            for column in range(columns):
                cell = table.cell(row, column)
                if cell.is_spanned:
                    continue
                text = "\n".join(_paragraphs(cell.text_frame))
                texts.append(text)
                cells.append(
                    self._builder.cell(
                        row + 1,
                        column + 1,
                        text,
                        header=row == 0 and table.first_row,
                        row_span=min(cell.span_height, MAX_SPAN, rows - row),
                        column_span=min(cell.span_width, MAX_SPAN, columns - column),
                    )
                )
            before = self._builder.block_count
            if not self.add("table_row", "\t".join(texts), _name(shape)):
                return False
            if first is None and self._builder.block_count > before:
                first = before + 1
        if first is not None and rows and columns:
            self._builder.table(first, None, rows, columns, cells)
        return True


def read_pptx(body: bytes, builder: DocumentBuilder, max_depth: int) -> None:
    """Fill ``builder`` with every slide of the PPTX in ``body``, hidden ones marked."""
    presentation = _open(body)
    charts = 0
    for number, slide in enumerate(presentation.slides, start=1):
        reader = _Slide(builder, number, _hidden(slide))
        title = slide.shapes.title
        if title is not None and title.has_text_frame:
            text = " ".join(_paragraphs(title.text_frame))
            if not reader.add("heading", text, _name(title), level=1):
                return
        for shape in _shapes(slide.shapes, max_depth):
            if title is not None and shape.shape_id == title.shape_id:
                continue
            if getattr(shape, "has_table", False) and shape.has_table:
                if not reader.table(shape):
                    return
            elif getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                for text in _paragraphs(shape.text_frame):
                    if not reader.add("paragraph", text, _name(shape)):
                        return
            elif _is_chart(shape):
                charts += 1
        if slide.has_notes_slide:
            frame = slide.notes_slide.notes_text_frame
            for text in _paragraphs(frame) if frame is not None else []:
                if not reader.add("paragraph", text, "notes"):
                    return
    if charts:
        builder.notes.append(f"The presentation has {charts} charts or diagrams; they are not read.")


def pptx_facts(body: bytes, max_items: int) -> dict[str, object]:
    """Each slide's number, title and hidden state, up to ``max_items``, and counts of its charts, pictures,
    embedded objects and notes pages, from the package."""
    presentation = _open(body)
    slides: list[dict[str, object]] = []
    total = 0
    for number, slide in enumerate(presentation.slides, start=1):
        total = number
        if len(slides) >= max_items:
            continue
        title = slide.shapes.title
        text = " ".join(_paragraphs(title.text_frame)) if title is not None and title.has_text_frame else ""
        item: dict[str, object] = {"number": number, "hidden": _hidden(slide)}
        if heading := clean(text)[:METADATA_CHARS]:
            item["title"] = heading
        slides.append({key: item[key] for key in ("number", "title", "hidden") if key in item})
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names = archive.namelist()
        types = archive.read("[Content_Types].xml")
    from defusedxml import ElementTree as SafeTree

    overrides = [
        item.get("ContentType", "")
        for item in SafeTree.fromstring(types, forbid_dtd=True).iter(f"{_CONTENT_TYPES}Override")
    ]
    facts: dict[str, object] = {
        "slides": slides,
        "charts": sum(1 for kind in overrides if kind.endswith("drawingml.chart+xml")),
        "media": sum(1 for name in names if name.startswith("ppt/media/")),
        "ole_objects": sum(1 for name in names if name.startswith("ppt/embeddings/")),
        "notes": sum(1 for kind in overrides if kind.endswith("presentationml.notesSlide+xml")),
    }
    if total > len(slides):
        facts["listing_truncated"] = True
    return facts
