"""Tesseract OCR of PDF pages and regions, run in process through ``tesserocr`` inside the parser worker.

A page, or one region of it, is rasterized with PyMuPDF at up to ``OCR_DPI`` and read with Tesseract's automatic
page segmentation (``PSM_AUTO``). That setting reads a ruled table's cells, in row order, as the ``tesseract``
program does; single-block segmentation (6) does not. The words Tesseract finds are grouped into its blocks and
lines, in its reading order, and each block's confidence is the mean of its words' confidences scaled to 0 to 1
(``tesseract-word-mean``). Recognized text is never the document's own: every block is ``source="ocr"`` and
uncertain.

Only the language data under ``tessdata`` is read, from the read-only system directory the worker binds.
"""

from __future__ import annotations

import glob
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from grenslan.extraction.document import DocumentBuilder, Malformed, Unsupported
from grenslan.extraction.replies import Block

if TYPE_CHECKING:
    from PIL import Image

OCR_DPI = 300
PSM_AUTO = 3
TESSDATA_DIRECTORIES = ("/usr/share/tesseract-ocr/*/tessdata",)
"""Where Debian's ``tesseract-ocr-*`` packages put language data; the first directory holding every language wins."""
LANGUAGE = re.compile(r"[a-z][a-z0-9_]{1,31}")
"""A Tesseract language code, as Debian names its ``tesseract-ocr-<code>`` packages (``eng``, ``chi_sim``)."""
MAX_LANGUAGES = 8


@dataclass(frozen=True, slots=True)
class OcrWord:
    """A word Tesseract found: its text, its box in image pixels (x0, y0, x1, y1), its confidence (0 to 100), and
    the block and line it belongs to."""

    text: str
    box: tuple[float, float, float, float]
    confidence: float
    block: int = 0
    line: int = 0


def tessdata_directory(languages: Sequence[str], directories: Iterable[str] = TESSDATA_DIRECTORIES) -> Path | None:
    """The first language-data directory holding every one of ``languages``, or None."""
    for pattern in directories:
        for directory in sorted(glob.glob(pattern), reverse=True):
            path = Path(directory)
            if all((path / f"{language}.traineddata").is_file() for language in languages):
                return path
    return None


def missing_languages(languages: Sequence[str], directories: Iterable[str] = TESSDATA_DIRECTORIES) -> list[str]:
    """Those of ``languages`` that no language-data directory holds."""
    found = {
        path.stem
        for pattern in directories
        for directory in glob.glob(pattern)
        for path in Path(directory).glob("*.traineddata")
    }
    return [language for language in languages if language not in found]


def valid_languages(languages: object) -> list[str]:
    """The request's languages; raises ``Malformed`` unless they are one to ``MAX_LANGUAGES`` language codes."""
    if (
        not isinstance(languages, list)
        or not 0 < len(languages) <= MAX_LANGUAGES
        or not all(isinstance(language, str) and LANGUAGE.fullmatch(language) for language in languages)
    ):
        raise Malformed(f"OCR languages are one to {MAX_LANGUAGES} Tesseract language codes")
    return list(languages)


def recognize(
    image: Image.Image, languages: Sequence[str], *, tessdata: Path, dpi: int, psm: int = PSM_AUTO
) -> list[OcrWord]:
    """The words Tesseract reads in ``image``, in its reading order; raises ``Unsupported`` if the languages cannot
    be loaded from ``tessdata``."""
    import tesserocr

    try:
        api = tesserocr.PyTessBaseAPI(path=f"{tessdata}/", lang="+".join(languages), psm=psm)
    except RuntimeError as error:
        raise Unsupported("Tesseract could not load the requested languages") from error
    words: list[OcrWord] = []
    with api:
        api.SetImage(image)
        api.SetSourceResolution(dpi)
        api.Recognize()
        level = tesserocr.RIL.WORD
        block = line = -1
        iterator = api.GetIterator()
        if iterator is None:
            return words
        for item in tesserocr.iterate_level(iterator, level):
            if item.IsAtBeginningOf(tesserocr.RIL.BLOCK):
                block += 1
            if item.IsAtBeginningOf(tesserocr.RIL.TEXTLINE):
                line += 1
            text = item.GetUTF8Text(level)
            box = item.BoundingBox(level)
            if not text or not text.strip() or box is None:
                continue
            x0, y0, x1, y1 = (float(value) for value in box)
            words.append(OcrWord(text.strip(), (x0, y0, x1, y1), float(item.Confidence(level)), block, line))
    return words


def blocks(words: Sequence[OcrWord], *, scale: float, origin: tuple[float, float]) -> list[Block]:
    """Words grouped into Tesseract's blocks, in block order, each block's lines on lines of their own; boxes
    become page regions in points (``scale`` points per pixel, offset by the rasterized area's ``origin``)."""
    grouped: dict[int, dict[int, list[OcrWord]]] = {}
    for word in words:
        grouped.setdefault(word.block, {}).setdefault(word.line, []).append(word)
    found: list[Block] = []
    for number in sorted(grouped):
        lines = grouped[number]
        members = [word for line in sorted(lines) for word in lines[line]]
        text = "\n".join(" ".join(word.text for word in lines[line]) for line in sorted(lines))
        x0 = min(word.box[0] for word in members)
        y0 = min(word.box[1] for word in members)
        x1 = max(word.box[2] for word in members)
        y1 = max(word.box[3] for word in members)
        scores = [min(max(word.confidence, 0.0), 100.0) for word in members]
        region = (origin[0] + x0 * scale, origin[1] + y0 * scale, (x1 - x0) * scale, (y1 - y0) * scale)
        confidence = round(sum(scores) / len(scores) / 100, 4)
        found.append(Block("paragraph", text, region=region, source="ocr", confidence=confidence, uncertain=True))
    return found


def _image(pixmap: Any) -> Image.Image:
    from PIL import Image

    return Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)


def recognize_area(page: Any, area: Any, *, languages: Sequence[str], tessdata: Path, max_pixels: int) -> list[Block]:
    """Tesseract's blocks in ``area`` (a PyMuPDF rectangle) of ``page``, rasterized at ``OCR_DPI`` or the
    highest resolution within ``max_pixels``, with regions in the page's points."""
    import pymupdf

    from grenslan.extraction.pdf import effective_dpi

    dpi = effective_dpi((area.width, area.height), OCR_DPI, max_pixels, None, None)
    pixmap = page.get_pixmap(dpi=dpi, clip=area, colorspace=pymupdf.csGRAY, alpha=False)
    words = recognize(_image(pixmap), languages, tessdata=tessdata, dpi=dpi)
    return blocks(words, scale=area.width / pixmap.width, origin=(area.x0, area.y0))


def recognize_pages(
    body: bytes,
    pages: Sequence[int],
    region: tuple[float, float, float, float] | None,
    builder: DocumentBuilder,
    *,
    languages: Sequence[str],
    tessdata: Path,
    max_pixels: int,
) -> None:
    """Recognize each of ``pages`` of the PDF in ``body``, or the one ``region`` of its single page, into
    ``builder``; raises ``Malformed``, ``Unsupported`` or ``LimitExceeded``."""
    import pymupdf

    from grenslan.extraction.pdf import open_pdf

    with open_pdf(body) as document:
        for number in pages:
            if not 0 < number <= document.page_count:
                raise Malformed(f"the document has {document.page_count} pages")
            page = document[number - 1]
            area = page.rect
            if region is not None:
                x, y, width, height = region
                area = pymupdf.Rect(x, y, x + width, y + height) & page.rect
                if area.is_empty:
                    raise Malformed("the region lies outside the page")
            found = recognize_area(page, area, languages=languages, tessdata=tessdata, max_pixels=max_pixels)
            for block in found:
                if not builder.add(
                    block.kind,
                    block.text,
                    page=number,
                    region=block.region,
                    source="ocr",
                    confidence=block.confidence,
                    uncertain=True,
                ):
                    return
