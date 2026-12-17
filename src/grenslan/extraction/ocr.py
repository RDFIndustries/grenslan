"""Tesseract OCR of PDF pages, images and their frames, run in process through ``tesserocr`` inside the parser
worker.

A page, or one region of it, is rasterized with PyMuPDF at up to ``OCR_DPI`` and read with Tesseract's automatic
page segmentation (``PSM_AUTO``). That setting reads a ruled table's cells, in row order, as the ``tesseract``
program does; single-block segmentation (6) does not. The words Tesseract finds are grouped into its blocks and
lines, in its reading order, and each block's confidence is the mean of its words' confidences scaled to 0 to 1
(``tesseract-word-mean``). Recognized text is never the document's own: every block is ``source="ocr"`` and
uncertain.

An image is read as it is displayed: each named frame is decoded, turned by its EXIF orientation and made
grayscale; an SVG is drawn by MuPDF at 300 dpi (``SVG_OCR_SCALE`` of its CSS pixels) within ``max_pixels``. A
small raster image, under 1,000 pixels on both sides, is read at twice its size. Block regions are in the
displayed image's pixels, and each block's page is its frame.

Only the language data under ``tessdata`` is read, from the read-only system directory the worker binds.
"""

from __future__ import annotations

import glob
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from grenslan.extraction.document import DocumentBuilder, InvalidRequest, LimitExceeded, Malformed, Unsupported
from grenslan.extraction.replies import Block

if TYPE_CHECKING:
    from PIL import Image

OCR_DPI = 300
OCR_FRAME_WINDOW = 8
"""The most frames of an image one OCR request reads, as for a PDF's pages."""
SVG_OCR_SCALE = OCR_DPI / 96
_UPSCALE_BELOW = 1000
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


@dataclass
class _Frames:
    """An image's frames. ``read(frame)`` gives the frame made ready for Tesseract (upright by its own
    orientation, grayscale) and the frame's displayed size; its raster may be larger than that size (an SVG is
    drawn at ``SVG_OCR_SCALE``). Frames are read at ``dpi``."""

    count: int
    notes: list[str]
    read: Any
    dpi: int | None = None


def _svg_frames(body: bytes, *, max_pixels: int, max_items: int, max_depth: int) -> _Frames:
    from grenslan.extraction.image_transform import grayscale
    from grenslan.extraction.svg import EXTERNAL_NOT_LOADED, STYLESHEETS_NOT_APPLIED, open_svg, rasterize_svg, svg_size

    document, facts = open_svg(body, max_items=max_items, max_depth=max_depth)
    with document:
        width, height = svg_size(document)
        raster = grayscale(rasterize_svg(document, max_pixels=max_pixels, scale=SVG_OCR_SCALE))
    notes = [
        note
        for note, there in ((STYLESHEETS_NOT_APPLIED, facts.styled), (EXTERNAL_NOT_LOADED, facts.external_references))
        if there
    ]
    displayed = (max(1, round(width)), max(1, round(height)))
    return _Frames(1, notes, lambda _frame: (raster, displayed), OCR_DPI)


def _raster_frames(body: bytes, *, max_pixels: int) -> _Frames:
    import warnings

    from PIL import Image

    from grenslan.extraction.image import orientation_of
    from grenslan.extraction.image_transform import grayscale, upright

    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(body), formats=["PNG", "JPEG", "WEBP", "TIFF", "GIF"])
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise LimitExceeded(f"the image has more than {max_pixels} pixels") from error
    except (OSError, ValueError, SyntaxError) as error:
        raise Malformed("the image could not be read") from error
    dpi = image.info.get("dpi")
    stated = round(float(dpi[0])) if isinstance(dpi, tuple) and dpi and float(dpi[0]) >= 1 else None

    def read(frame: int) -> tuple[Any, tuple[int, int]]:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                image.seek(frame - 1)
                if image.width * image.height > max_pixels:
                    raise LimitExceeded(f"frame {frame} of the image has more than {max_pixels} pixels")
                orientation = orientation_of(image)
                raster = grayscale(upright(image.copy(), orientation))
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
            raise LimitExceeded(f"frame {frame} of the image has more than {max_pixels} pixels") from error
        except (OSError, ValueError, SyntaxError, EOFError) as error:
            raise Malformed(f"frame {frame} of the image could not be read") from error
        return raster, raster.size

    return _Frames(int(getattr(image, "n_frames", 1)), [], read, stated)


def recognize_image(
    body: bytes,
    format: str,
    frames: Sequence[int],
    region: Sequence[object] | None,
    builder: DocumentBuilder,
    *,
    languages: Sequence[str],
    tessdata: Path,
    max_pixels: int,
    max_items: int,
    max_depth: int,
) -> None:
    """Recognize each of ``frames`` of the image in ``body``, or one ``region`` of each (``[space, x, y, width,
    height]`` of the displayed image, in ``pixels`` or ``normalized``), into ``builder``, whose ``notes`` gain what
    the reading could not do; raises ``InvalidRequest``, ``Malformed``, ``Unsupported`` or ``LimitExceeded``."""
    from grenslan.extraction.image_transform import crop_box, frames_message

    if format == "svg":
        source = _svg_frames(body, max_pixels=max_pixels, max_items=max_items, max_depth=max_depth)
    else:
        source = _raster_frames(body, max_pixels=max_pixels)
    builder.notes.extend(source.notes)
    for frame in frames:
        if not 1 <= frame <= source.count:
            raise InvalidRequest(f"{frames_message(source.count)}; frame {frame} is not one of them")
    for frame in frames:
        raster, displayed = source.read(frame)
        left, top, right, bottom = crop_box(region, displayed) if region is not None else (0, 0, *displayed)
        factor = raster.width / displayed[0]
        area = raster.crop((round(left * factor), round(top * factor), round(right * factor), round(bottom * factor)))
        dpi = source.dpi or OCR_DPI
        if max(area.size) < _UPSCALE_BELOW and area.width * area.height * 4 <= max_pixels:
            area = area.resize((area.width * 2, area.height * 2))
            factor, dpi = factor * 2, dpi * 2
        words = recognize(area, languages, tessdata=tessdata, dpi=min(max(dpi, 70), 2400))
        for block in blocks(words, scale=1 / factor, origin=(left, top)):
            if not builder.add(
                block.kind,
                block.text,
                page=frame,
                region=block.region,
                source="ocr",
                confidence=block.confidence,
                uncertain=True,
            ):
                return
