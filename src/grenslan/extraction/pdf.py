"""PDF in the parser worker with PyMuPDF: inspection, and the native text and tables of selected pages (PC-043).

Opening reads the cross-reference table and page tree, not page content. A
PDF that needs a password is ``Unsupported``: Grenslan has none to give. One
that MuPDF cannot open, that has no pages, or whose page tree names a page
that is not there is ``Malformed``. MuPDF repairs some damaged files as it
opens them; the reply says so, and what it reports for those is what it
could recover.

Reading takes only the requested pages. Each page's text blocks come in
the content's own order, which keeps a column's lines together, with their
boxes in PDF points from the page's top-left corner. Ruled tables found on
the page replace the text blocks inside them with one ``table_row`` block
per row and a table of cells. A page wider or taller than
``MAX_PAGE_POINTS``, or whose content streams expand past
``max_expansion`` bytes, is reported as a page failure and the other pages
are still read. Text whose characters the font does not map (U+FFFD or the
private use area) is marked uncertain: its characters are not the source's.
"""

from __future__ import annotations

import io
import math
import zlib
from collections.abc import Sequence
from typing import Any, Literal

from grenslan.extraction.document import DocumentBuilder, LimitExceeded, Malformed, Unsupported, clean
from grenslan.extraction.protocol import MAX_PAGE_POINTS, METADATA_CHARS, NAME_CHARS

type PageKind = Literal["native", "scanned", "mixed"]
type Box = tuple[float, float, float, float]

# A page with at least this many characters of usable text has a text layer worth reading natively.
NATIVE_CHARACTERS = 20
# Images covering at least this share of a page make a page with little text a scan.
SCANNED_COVERAGE = 0.5
# Characters a font could not map, at least this share of a text's non-space characters, make it unmapped.
UNMAPPED_SHARE = 0.1
_INFLATE_CHUNK = 1 << 16


def _text(value: object) -> str | None:
    text = clean(value if isinstance(value, str) else None)[:METADATA_CHARS]
    return text or None


def _language(document: Any) -> str | None:
    kind, value = document.xref_get_key(document.pdf_catalog(), "Lang")
    if kind != "string":
        return None
    return _text(value)


def _pages(document: Any) -> int:
    """The page count, after finding every page in the page tree: MuPDF takes the count from the tree's root."""
    pages = int(document.page_count)
    if pages < 1:
        raise Malformed("the PDF has no pages")
    for number in range(pages):
        document.page_xref(number)
    return pages


def _page_facts(
    document: Any, pages: int, max_items: int, selected: Sequence[int] | None = None
) -> list[dict[str, object]]:
    """The facts of the ``selected`` pages that exist, or of the first pages; at most ``max_items`` either way."""
    numbers = [number for number in selected if 1 <= number <= pages] if selected else range(1, pages + 1)
    facts: list[dict[str, object]] = []
    for number in list(numbers)[:max_items]:
        page = document[number - 1]
        text = page.get_text("text")
        facts.append(
            {
                "page": number,
                "width": round(float(page.rect.width), 2),
                "height": round(float(page.rect.height), 2),
                "kind": page_kind(page),
                "text_chars": sum(1 for character in text if not character.isspace()),
            }
        )
    return facts


def _outline(document: Any, pages: int, max_items: int) -> tuple[list[dict[str, object]], bool]:
    """The outline's entries that point at a page, in order, at most ``max_items``; and whether more were left."""
    entries: list[dict[str, object]] = []
    for level, title, page in document.get_toc(simple=True):
        if not 1 <= page <= pages or not 1 <= level <= 64 or not (label := _text(title)):
            continue
        if len(entries) == max_items:
            return entries, True
        entries.append({"level": level, "title": label, "page": page})
    return entries, False


def sections_of(outline: Sequence[Any], page_count: int) -> tuple[tuple[str, str, int, int], ...]:
    """Each outline entry as a section: its id ("1", "2", ... in outline order), title, first and last page.

    A section runs to the page on which the next entry of the same or a higher level begins, since that entry
    may begin partway down the page, or to the document's last page.
    """
    sections = []
    for index, entry in enumerate(outline):
        last = page_count
        for following in outline[index + 1 :]:
            if following.level <= entry.level:
                last = max(entry.page, following.page)
                break
        sections.append((str(index + 1), entry.title, entry.page, last))
    return tuple(sections)


def inspect_pdf(body: bytes, max_items: int = 1000, selected: Sequence[int] | None = None) -> dict[str, object]:
    """The facts of an inspection reply for a PDF; raises ``LimitExceeded``, ``Malformed`` or ``Unsupported``.

    Page facts and outline entries are listed up to ``max_items`` each, ``listing_truncated`` saying when more
    were left out. With ``selected``, the page facts are those pages', so a page past the listing is classified.
    """
    import pymupdf  # only PDF requests pay for importing MuPDF
    from pymupdf import mupdf

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        document = pymupdf.open(stream=body, filetype="pdf")
    except (pymupdf.FileDataError, mupdf.FzErrorBase, RuntimeError, ValueError) as error:
        raise Malformed("the content is not a PDF that can be opened") from error
    with document:
        if document.needs_pass:
            raise Unsupported("the PDF is encrypted and needs a password")
        try:
            pages = _pages(document)
            source = document.metadata or {}
            language = _language(document)
            repaired = bool(document.is_repaired)
            facts = _page_facts(document, pages, max_items, selected)
            outline, outline_cut = _outline(document, pages, max_items)
        except (mupdf.FzErrorLimit, mupdf.FzErrorSystem) as error:
            raise LimitExceeded("the PDF needs more memory or nesting than the limits allow") from error
        except (mupdf.FzErrorBase, RuntimeError, ValueError, IndexError) as error:
            raise Malformed("the PDF's page tree or metadata could not be read") from error
        metadata = {
            name: text
            for name, text in (
                ("title", _text(source.get("title"))),
                ("author", _text(source.get("author"))),
                ("language", language),
            )
            if text
        }
        return {
            "format": "pdf",
            "metadata": metadata,
            "counts": {"pages": pages},
            "image": None,
            "encrypted": bool(document.is_encrypted),
            "repaired": repaired,
            "pages": facts,
            "outline": outline,
            "listing_truncated": outline_cut or pages > len(facts),
        }


def open_pdf(body: bytes) -> Any:
    import pymupdf  # only PDF requests pay for importing MuPDF
    from pymupdf import mupdf

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    pymupdf.no_recommend_layout()
    try:
        document = pymupdf.open(stream=body, filetype="pdf")
    except (pymupdf.FileDataError, mupdf.FzErrorBase, RuntimeError, ValueError) as error:
        raise Malformed("the content is not a PDF that can be opened") from error
    if document.needs_pass:
        document.close()
        raise Unsupported("the PDF is encrypted and needs a password")
    return document


def _is_unmapped(character: str) -> bool:
    code = ord(character)
    return code == 0xFFFD or 0xE000 <= code <= 0xF8FF or code >= 0xF0000


def unmapped(text: str) -> bool:
    """Whether at least a tenth of the text's non-space characters are ones its font could not map."""
    characters = [character for character in text if not character.isspace()]
    if not characters:
        return False
    return sum(map(_is_unmapped, characters)) >= UNMAPPED_SHARE * len(characters)


def _image_coverage(page: Any) -> float:
    """The share of the page that images cover, overlaps counted once per image, at most 1."""
    area = page.rect.width * page.rect.height
    if area <= 0:
        return 0.0
    covered = 0.0
    for info in page.get_image_info():
        box = page.rect & info["bbox"]
        if not box.is_empty:
            covered += box.width * box.height
    return min(1.0, float(covered / area))


def page_kind(page: Any) -> PageKind:
    """``native`` when the text layer is usable and images cover little; ``scanned`` when the page is mostly an
    image with little usable text, or its text is unmapped; ``mixed`` otherwise. A blank page is ``native``."""
    text = page.get_text("text")
    if unmapped(text):
        return "scanned"
    characters = sum(1 for character in text if not character.isspace())
    coverage = _image_coverage(page)
    if characters >= NATIVE_CHARACTERS:
        return "native" if coverage < SCANNED_COVERAGE else "mixed"
    if coverage >= SCANNED_COVERAGE:
        return "scanned"
    return "native" if coverage == 0 else "mixed"


def _inflated_size(raw: bytes, limit: int) -> int:
    """How many bytes a Flate stream expands to, counted without holding them, stopping past ``limit``."""
    inflater = zlib.decompressobj()
    total = 0
    pending = raw
    while pending and total <= limit:
        total += len(inflater.decompress(pending, _INFLATE_CHUNK))
        pending = inflater.unconsumed_tail
    return total


def _content_bytes(document: Any, page: Any, limit: int) -> int:
    """The decoded size of the page's content streams, or more than ``limit`` once they pass it."""
    total = 0
    for xref in page.get_contents():
        kind, value = document.xref_get_key(xref, "Filter")
        if kind == "name" and value == "/FlateDecode":
            total += _inflated_size(document.xref_stream_raw(xref), limit - total)
        else:
            total += len(document.xref_stream(xref) or b"")
        if total > limit:
            break
    return total


def _box(rect: Any) -> Box:
    x0 = min(max(float(rect[0]), 0.0), MAX_PAGE_POINTS)
    y0 = min(max(float(rect[1]), 0.0), MAX_PAGE_POINTS)
    x1 = min(max(float(rect[2]), x0), MAX_PAGE_POINTS)
    y1 = min(max(float(rect[3]), y0), MAX_PAGE_POINTS)
    return (x0, y0, x1 - x0, y1 - y0)


def _inside(box: Sequence[float], area: Sequence[float]) -> bool:
    x = (box[0] + box[2]) / 2
    y = (box[1] + box[3]) / 2
    return area[0] <= x <= area[2] and area[1] <= y <= area[3]


def _block_text(block: dict[str, Any]) -> str:
    lines = ("".join(span["text"] for span in line["spans"]).strip() for line in block["lines"])
    return " ".join(line for line in lines if line)


def _edges(values: list[float]) -> list[float]:
    """Distinct cell edges, merging those within half a point of each other."""
    merged: list[float] = []
    for value in sorted(values):
        if not merged or value - merged[-1] > 0.5:
            merged.append(value)
    return merged


def _position(edges: list[float], value: float) -> int:
    return min(range(len(edges)), key=lambda index: abs(edges[index] - value))


def _table_cells(table: Any, builder: DocumentBuilder) -> tuple[list[dict[str, object]], list[str], int, int]:
    """The table's cells with their spans and regions, its rows' texts, and its row and column counts."""
    texts = table.extract()
    boxes = [
        (row_index, column_index, box)
        for row_index, row in enumerate(table.rows)
        for column_index, box in enumerate(row.cells)
        if box is not None
    ]
    xs = _edges([value for _, _, box in boxes for value in (box[0], box[2])])
    ys = _edges([value for _, _, box in boxes for value in (box[1], box[3])])
    cells: list[dict[str, object]] = []
    rows: list[list[str]] = [[] for _ in range(max(1, len(ys) - 1))]
    for row_index, column_index, box in boxes:
        row, last_row = _position(ys, box[1]), _position(ys, box[3])
        column, last_column = _position(xs, box[0]), _position(xs, box[2])
        text = texts[row_index][column_index] or ""
        text = " ".join(text.split())
        straddles = any(
            other is not box
            and other[0] < box[2] - 0.5
            and box[0] < other[2] - 0.5
            and other[1] < box[3] - 0.5
            and box[1] < other[3] - 0.5
            for _, _, other in boxes
        )
        cells.append(
            builder.cell(
                row + 1,
                column + 1,
                text,
                header=row == 0,
                row_span=max(1, last_row - row),
                column_span=max(1, last_column - column),
                uncertain=straddles or unmapped(text),
                region=_box(box),
            )
        )
        if row < len(rows):
            rows[row].append(text)
    return cells, ["\t".join(row) for row in rows], max(1, len(ys) - 1), max(1, len(xs) - 1)


def _page_blocks(page: Any, number: int, builder: DocumentBuilder) -> None:
    """Add the page's text blocks and ruled tables, in the content's order, tables where their first text was."""
    try:
        found = list(page.find_tables().tables)
    except ValueError, RuntimeError, IndexError:
        found = []
    tables = [(table, tuple(table.bbox)) for table in found if table.row_count >= 1 and table.col_count >= 1]
    placed: set[int] = set()

    def add_table(index: int) -> bool:
        table = tables[index][0]
        placed.add(index)
        cells, rows, row_count, column_count = _table_cells(table, builder)
        first = builder.block_count + 1
        for row_text in rows:
            if not builder.add(
                "table_row", row_text, page=number, region=_box(tables[index][1]), uncertain=unmapped(row_text)
            ):
                return False
        if builder.block_count >= first:
            builder.table(first, None, row_count, column_count, cells)
        return True

    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        within = next((index for index, (_, area) in enumerate(tables) if _inside(block["bbox"], area)), None)
        if within is not None:
            if within not in placed and not add_table(within):
                return
            continue
        text = _block_text(block)
        if not builder.add("paragraph", text, page=number, region=_box(block["bbox"]), uncertain=unmapped(text)):
            return
    for index in range(len(tables)):
        if index not in placed and not add_table(index):
            return


def parse_pages(
    document: Any, pages: Sequence[int], builder: DocumentBuilder, *, method: str, max_expansion: int
) -> None:
    """Add the blocks of ``pages`` (one-based) to ``builder``; pages that cannot be read become page failures."""
    from pymupdf import mupdf

    if method != "native":
        raise Unsupported(f"the {method} method is not offered by this worker")
    count = _pages(document)
    for number in pages:
        if not 1 <= number <= count:
            builder.page_failure(number, "unsupported", f"the document has {count} pages")
            continue
        try:
            page = document[number - 1]
            if page.rect.width > MAX_PAGE_POINTS or page.rect.height > MAX_PAGE_POINTS:
                builder.page_failure(number, "limit", f"the page is larger than {MAX_PAGE_POINTS} points on a side")
                continue
            if _content_bytes(document, page, max_expansion) > max_expansion:
                builder.page_failure(number, "limit", f"the page's content expands past {max_expansion} bytes")
                continue
            _page_blocks(page, number, builder)
        except mupdf.FzErrorLimit, mupdf.FzErrorSystem, MemoryError:
            builder.page_failure(number, "limit", "the page needs more memory or nesting than the limits allow")
        except mupdf.FzErrorBase, RuntimeError, ValueError, IndexError:
            builder.page_failure(number, "malformed", "the page could not be read")


def parse_pdf(body: bytes, pages: Sequence[int], builder: DocumentBuilder, *, method: str, max_expansion: int) -> None:
    """Read ``pages`` of the PDF in ``body`` into ``builder``; raises ``Malformed``, ``Unsupported`` or
    ``LimitExceeded`` for the document as a whole."""
    from pymupdf import mupdf

    document = open_pdf(body)
    with document:
        try:
            parse_pages(document, pages, builder, method=method, max_expansion=max_expansion)
        except (mupdf.FzErrorLimit, mupdf.FzErrorSystem) as error:
            raise LimitExceeded("the PDF needs more memory or nesting than the limits allow") from error
        except (mupdf.FzErrorBase, RuntimeError, ValueError, IndexError) as error:
            raise Malformed("the PDF's page tree could not be read") from error


RENDER_FORMATS = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}
_JPEG_QUALITY = 90


def _pixels(extent: float, dpi: int) -> int:
    return max(1, math.ceil(extent * dpi / 72 - 1e-6))


def effective_dpi(
    page_points: tuple[float, float], dpi: int, max_pixels: int, max_width: int | None, max_height: int | None
) -> int:
    """The largest dpi at most ``dpi``, and at least 1, at which a ``page_points`` area renders within every bound;
    raises ``LimitExceeded`` when even 1 dpi does not fit, so an image never exceeds a bound."""
    width, height = page_points
    for candidate in range(max(1, dpi), 0, -1):
        columns, rows = _pixels(width, candidate), _pixels(height, candidate)
        if (
            columns * rows <= max_pixels
            and (max_width is None or columns <= max_width)
            and (max_height is None or rows <= max_height)
        ):
            return candidate
    raise LimitExceeded("the page or region does not fit max_width, max_height or max_pixels even at 1 dpi")


def _encoded(pixmap: Any, format: str) -> bytes:
    if format == "png":
        return bytes(pixmap.tobytes("png"))
    from PIL import Image  # only JPEG and WebP renders pay for importing Pillow

    picture = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    out = io.BytesIO()
    picture.save(out, format="JPEG" if format == "jpeg" else "WEBP", quality=_JPEG_QUALITY)
    return out.getvalue()


def render(
    body: bytes,
    pages: Sequence[int],
    region: tuple[float, float, float, float] | None,
    *,
    dpi: int,
    format: str,
    max_pixels: int,
    max_width: int | None = None,
    max_height: int | None = None,
) -> list[tuple[dict[str, object], bytes]]:
    """Each of ``pages`` (one-based), or ``region`` of it in points, as an image: its facts and its bytes.

    The dpi is lowered until the image fits ``max_pixels``, ``max_width`` and ``max_height``. Annotations are
    drawn as the file draws them; nothing in the file runs. Raises ``Unsupported`` for a page the document does
    not have or a region off the page, and ``LimitExceeded`` for a page larger than the worker reads.
    """
    import pymupdf

    if format not in RENDER_FORMATS:
        raise Unsupported(f"this worker does not render {format}")
    document = open_pdf(body)
    with document:
        count = _pages(document)
        images: list[tuple[dict[str, object], bytes]] = []
        for number in pages:
            if not 1 <= number <= count:
                raise Unsupported(f"the document has {count} pages; page {number} is not one of them")
            page = document[number - 1]
            box = page.rect
            if max(box.width, box.height) > MAX_PAGE_POINTS:
                raise LimitExceeded(f"page {number} is larger than {MAX_PAGE_POINTS} points")
            clip = box
            if region is not None:
                x, y, width, height = region
                clip = pymupdf.Rect(x, y, x + width, y + height) & box
                if clip.is_empty or clip.width <= 0 or clip.height <= 0:
                    raise Unsupported(f"the region is not on page {number}")
            used = effective_dpi((clip.width, clip.height), dpi, max_pixels, max_width, max_height)
            pixmap = page.get_pixmap(dpi=used, clip=clip, alpha=False, annots=True)
            data = _encoded(pixmap, format)
            facts: dict[str, object] = {
                "page": number,
                "region": [round(float(value), 2) for value in (clip.x0, clip.y0, clip.width, clip.height)],
                "dpi": used,
                "width": pixmap.width,
                "height": pixmap.height,
            }
            images.append((facts, data))
        return images


_KEPT_ENCODINGS = {"jpeg": "image/jpeg", "png": "image/png"}


def _placement(page: Any, xref: int) -> tuple[float, float, float, float]:
    """Where ``xref`` is first drawn on ``page``, in points; the page box when MuPDF finds no placement."""
    rects = page.get_image_rects(xref)
    box = rects[0] if rects else page.rect
    return (round(float(box.x0), 2), round(float(box.y0), 2), round(float(box.width), 2), round(float(box.height), 2))


def _image_bytes(document: Any, xref: int, mask: int) -> tuple[bytes, str]:
    """The image's own encoding when it is JPEG or PNG without a mask, otherwise PNG with any mask as alpha."""
    import pymupdf

    if not mask:
        extracted = document.extract_image(xref)
        if extracted and (media_type := _KEPT_ENCODINGS.get(str(extracted.get("ext")))):
            return bytes(extracted["image"]), media_type
    pixmap = pymupdf.Pixmap(document, xref)
    if mask:
        pixmap = pymupdf.Pixmap(pixmap, pymupdf.Pixmap(document, mask))
    if pixmap.colorspace is not None and pixmap.colorspace.n > 3:
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
    return bytes(pixmap.tobytes("png")), "image/png"


def media(
    body: bytes,
    pages: Sequence[int] | None,
    *,
    start: int,
    max_items: int,
    media_types: Sequence[str],
    max_pixels: int,
) -> tuple[list[tuple[dict[str, object], bytes, str]], int | None, list[dict[str, object]]]:
    """The images drawn on ``pages`` (every page when None), each distinct image once at its first placement.

    Images are counted in page order from 0; listing starts at ``start`` and stops after ``max_items``, returning
    the index to continue from, or None when every image was listed. An image filtered out by ``media_types``
    counts but is not listed; one over ``max_pixels`` is reported among the oversized and not decoded.
    """
    document = open_pdf(body)
    with document:
        count = _pages(document)
        numbers = list(range(1, count + 1)) if pages is None else list(pages)
        for number in numbers:
            if not 1 <= number <= count:
                raise Unsupported(f"the document has {count} pages; page {number} is not one of them")
        listed: list[tuple[dict[str, object], bytes, str]] = []
        oversized: list[dict[str, object]] = []
        seen: set[int] = set()
        index = 0
        for number in numbers:
            page = document[number - 1]
            for entry in page.get_images(full=True):
                xref, mask, width, height, name = entry[0], entry[1], entry[2], entry[3], entry[7]
                if xref in seen:
                    continue
                seen.add(xref)
                position, index = index, index + 1
                if position < start:
                    continue
                if len(listed) + len(oversized) >= max_items:
                    return listed, position, oversized
                facts: dict[str, object] = {"page": number, "region": list(_placement(page, xref))}
                if isinstance(name, str) and (label := clean(name)[:NAME_CHARS]):
                    facts["label"] = label
                if int(width) * int(height) > max_pixels:
                    oversized.append(facts)
                    continue
                data, media_type = _image_bytes(document, xref, int(mask))
                if media_types and media_type not in media_types:
                    continue
                listed.append((facts, data, media_type))
        return listed, None, oversized
