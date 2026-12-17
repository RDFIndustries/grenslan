"""The parser worker's entry point: one request on standard input, one reply on standard output, then exit.

Run as ``python -m grenslan.extraction.host`` inside ``grenslan.workers.confine``
with no network, a private read-only root and CPU and memory limits
(``grenslan.extraction.worker``). It makes itself non-dumpable before reading
the request, and exits with the launcher's confinement-unavailable status if it
cannot. It opens no file or socket of its own, apart from Tesseract's
language data, which it reads from the read-only system directory. A
parser exception is answered as ``malformed`` with the exception's type only:
no traceback, and no part of the content, reaches the service.
"""

from __future__ import annotations

import logging
import os
import sys
import warnings
from typing import TYPE_CHECKING, BinaryIO

from grenslan.extraction.detect import declared_format, decode, detect
from grenslan.extraction.document import DocumentBuilder, InvalidRequest, LimitExceeded, Malformed, Unsupported

if TYPE_CHECKING:
    from grenslan.extraction.ooxml import OfficeFormat
from grenslan.extraction.protocol import (
    FORMATS,
    IMAGE_FORMATS,
    MAX_ATTACHMENTS,
    OFFICE_FORMATS,
    OPERATIONS,
    PROTOCOL_VERSION,
    FailureCode,
    ProtocolViolation,
    decode_request,
    encode_reply,
    unsupported,
)

MAX_HEADER_BYTES = 4096
_PR_SET_DUMPABLE = 4
# The launcher's status for a worker that cannot be confined (``grenslan.workers.confine.NAMESPACE_UNAVAILABLE``),
# kept here so that the worker does not import the launcher.
CONFINEMENT_UNAVAILABLE = 70
# The largest body the host reads; the service sends at most the provider's max_input_bytes.
MAX_BODY_BYTES = 1 << 30


def _failure(code: FailureCode, message: str) -> dict[str, object]:
    return {"protocol": PROTOCOL_VERSION, "status": "error", "code": code, "message": message}


def _bounded_int(header: dict[str, object], name: str, default: int) -> int:
    value = header.get(name, default)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else default


def _parse(format: str, body: bytes, media_type: str, builder: DocumentBuilder, max_depth: int) -> None:
    """Fill ``builder`` with ``body`` parsed as ``format``; raises a ``ParseProblem`` subclass."""
    if format in ("html", "xhtml"):
        from grenslan.extraction.html import extract_html

        extract_html(body, builder)
        return
    if format == "xml":
        from grenslan.extraction.structured import extract_xml

        extract_xml(body, builder, max_depth)
        return
    try:
        text = decode(body, media_type)
    except (UnicodeDecodeError, LookupError) as error:
        raise Malformed("the content is not valid text in its character set") from error
    if format == "json":
        from grenslan.extraction.structured import extract_json

        extract_json(text, builder, max_depth)
    elif format == "markdown":
        from grenslan.extraction.markdown import extract_markdown

        extract_markdown(text, builder, max_depth)
    elif format in ("csv", "tsv"):
        from grenslan.extraction.plain import extract_delimited

        extract_delimited(text, builder, "," if format == "csv" else "\t")
    else:
        from grenslan.extraction.plain import extract_text

        extract_text(text, builder)


def _requested_pages(header: dict[str, object], max_items: int) -> list[int] | None:
    pages = header.get("pages")
    if not isinstance(pages, list) or not 0 < len(pages) <= max_items:
        return None
    if not all(isinstance(page, int) and not isinstance(page, bool) and page >= 1 for page in pages):
        return None
    return pages


def _paged(header: dict[str, object], body: bytes, max_items: int, max_output: int) -> dict[str, object]:
    """The requested pages of a PDF, read by the requested method."""
    from grenslan.extraction.pdf import parse_pdf

    pages = _requested_pages(header, max_items)
    if pages is None:
        return _failure("malformed", "a PDF request names the pages to read, at most max_items of them")
    method = header.get("method", "native")
    builder = DocumentBuilder(
        "pdf", output_bytes=max_output, max_items=max_items, page=pages[0] if len(pages) == 1 else None
    )
    parse_pdf(body, pages, builder, method=str(method), max_expansion=_bounded_int(header, "max_expansion", 64 << 20))
    return builder.reply()


def _region(header: dict[str, object]) -> tuple[float, float, float, float] | None:
    region = header.get("region")
    if region is None:
        return None
    if (
        not isinstance(region, list)
        or len(region) != 4
        or not all(isinstance(value, int | float) and not isinstance(value, bool) and value >= 0 for value in region)
        or region[2] <= 0
        or region[3] <= 0
    ):
        raise Malformed("a region is four nonnegative numbers in points: x, y, width and height")
    return (float(region[0]), float(region[1]), float(region[2]), float(region[3]))


def _recognizing(header: dict[str, object], body: bytes) -> dict[str, object]:
    """The text Tesseract reads on the requested pages of a PDF, or in one region of a single page."""
    from pathlib import Path

    from grenslan.extraction.ocr import recognize_pages, valid_languages

    max_items = _bounded_int(header, "max_items", 1000)
    if header.get("format") in IMAGE_FORMATS:
        return _recognizing_image(header, body, max_items)
    pages = _requested_pages(header, max_items)
    if pages is None:
        return _failure("malformed", "an OCR request names the pages to read, at most max_items of them")
    region = _region(header)
    if region is not None and len(pages) != 1:
        return _failure("malformed", "a region is recognized on exactly one page")
    languages = valid_languages(header.get("languages"))
    tessdata = _tessdata(header)
    if tessdata is None:
        return _failure("malformed", "an OCR request names the absolute directory of Tesseract's language data")
    builder = DocumentBuilder(
        "pdf",
        output_bytes=_bounded_int(header, "max_output", 1 << 20),
        max_items=max_items,
        page=pages[0] if len(pages) == 1 else None,
    )
    recognize_pages(
        body,
        pages,
        region,
        builder,
        languages=languages,
        tessdata=Path(tessdata),
        max_pixels=_bounded_int(header, "max_pixels", 100_000_000),
    )
    return builder.reply()


def _tessdata(header: dict[str, object]) -> str | None:
    from pathlib import Path

    tessdata = header.get("tessdata")
    if not isinstance(tessdata, str) or not tessdata.startswith("/") or ".." in Path(tessdata).parts:
        return None
    return tessdata


def _recognizing_image(header: dict[str, object], body: bytes, max_items: int) -> dict[str, object]:
    """The text Tesseract reads in the requested frames of an image, or in one region of each."""
    from pathlib import Path

    from grenslan.extraction.ocr import OCR_FRAME_WINDOW, recognize_image, valid_languages

    frames = header.get("frames")
    if (
        not isinstance(frames, list)
        or not 0 < len(frames) <= OCR_FRAME_WINDOW
        or not all(isinstance(frame, int) and not isinstance(frame, bool) and frame > 0 for frame in frames)
    ):
        return _failure("malformed", f"an image's OCR request names 1 to {OCR_FRAME_WINDOW} frames to read")
    region = header.get("region")
    if region is not None and not isinstance(region, list):
        return _failure("malformed", "a region is a space and four numbers")
    tessdata = _tessdata(header)
    if tessdata is None:
        return _failure("malformed", "an OCR request names the absolute directory of Tesseract's language data")
    format = str(header["format"])
    builder = DocumentBuilder(format, output_bytes=_bounded_int(header, "max_output", 1 << 20), max_items=max_items)
    recognize_image(
        body,
        format,
        frames,
        region,
        builder,
        languages=valid_languages(header.get("languages")),
        tessdata=Path(tessdata),
        max_pixels=_bounded_int(header, "max_pixels", 100_000_000),
        max_items=max_items,
        max_depth=_bounded_int(header, "max_recursion", 1000),
    )
    return builder.reply()


def _optional_bound(header: dict[str, object], name: str) -> int | None:
    return _bounded_int(header, name, 0) or None


def _rendering(header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
    """Images of the requested pages of a PDF, or of one region of each, within the pixel bounds."""
    from grenslan.extraction.pdf import RENDER_FORMATS, render

    max_items = _bounded_int(header, "max_items", 1000)
    pages = _requested_pages(header, min(max_items, MAX_ATTACHMENTS))
    if pages is None:
        return _failure("malformed", f"a render names the pages to render, at most {MAX_ATTACHMENTS} of them"), []
    format = str(header.get("image_format", "png"))
    images = render(
        body,
        pages,
        _region(header),
        dpi=_bounded_int(header, "dpi", 150),
        format=format,
        max_pixels=_bounded_int(header, "max_pixels", 50_000_000),
        max_width=_optional_bound(header, "max_width"),
        max_height=_optional_bound(header, "max_height"),
    )
    attachments = [
        {"name": f"page-{facts['page']}.{format}", "media_type": RENDER_FORMATS[format], "size": len(data), **facts}
        for facts, data in images
    ]
    reply = {"protocol": PROTOCOL_VERSION, "status": "ok", "operation": "render", "attachments": attachments}
    return reply, [data for _, data in images]


def _transforming(header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
    """One image made from the content's chosen frame by the requested crop, resize, thumbnail, rotation or
    conversion."""
    from grenslan.extraction.image_transform import transform_image

    spec = header.get("transform")
    if not isinstance(spec, dict):
        return _failure("malformed", "a transform request names its operation"), []
    facts, data = transform_image(
        body,
        spec,
        max_pixels=_bounded_int(header, "max_pixels", 50_000_000),
        max_items=_bounded_int(header, "max_items", 1000),
        max_depth=_bounded_int(header, "max_recursion", 1000),
    )
    attachment = {"name": f"image.{facts['format']}", "size": len(data), **facts}
    reply = {"protocol": PROTOCOL_VERSION, "status": "ok", "operation": "transform", "attachments": [attachment]}
    return reply, [data]


def _office(header: dict[str, object], body: bytes) -> OfficeFormat | None:
    """The Office format of a ZIP ``body``, after the archive's bounds and its XML parts' prologs are checked;
    None for any other archive. Raises the ``ParseProblem`` that refuses the package."""
    from grenslan.extraction.office import check_archive, refuse_declarations
    from grenslan.extraction.ooxml import office_format

    max_items = _bounded_int(header, "max_items", 1000)
    max_expansion = _bounded_int(header, "max_expansion", 64 << 20)
    office = office_format(body, max_entries=max_items, max_part_bytes=min(max_expansion, 1 << 20))
    if office is None:
        return None
    check_archive(body, max_entries=max_items, max_expansion=max_expansion)
    refuse_declarations(body, max_part_bytes=min(max_expansion, 1 << 20))
    return office


def _office_document(header: dict[str, object], body: bytes, format: OfficeFormat) -> dict[str, object]:
    """A DOCX or PPTX whole, or the one sheet of an XLSX the request names."""
    max_items = _bounded_int(header, "max_items", 1000)
    builder = DocumentBuilder(format, output_bytes=_bounded_int(header, "max_output", 1 << 20), max_items=max_items)
    max_depth = _bounded_int(header, "max_recursion", 1000)
    if format == "docx":
        from grenslan.extraction.office_docx import read_docx

        read_docx(body, builder, max_depth)
    elif format == "pptx":
        from grenslan.extraction.office_pptx import read_pptx

        read_pptx(body, builder, max_depth)
    else:
        sheet = header.get("sheet")
        if not isinstance(sheet, str) or not sheet:
            return _failure("malformed", "an XLSX request names the sheet to read")
        from grenslan.extraction.office_xlsx import read_sheet

        read_sheet(body, sheet, builder)
    return builder.reply()


def _office_media(
    header: dict[str, object], body: bytes, format: OfficeFormat
) -> tuple[dict[str, object], list[bytes]]:
    from grenslan.extraction.office_media import office_media

    slides = header.get("slides")
    if slides is not None and not (
        isinstance(slides, list)
        and all(isinstance(item, int) and not isinstance(item, bool) and item >= 1 for item in slides)
    ):
        return _failure("malformed", "a media request names its slides as one-based numbers"), []
    sheet = header.get("sheet")
    if sheet is not None and not isinstance(sheet, str):
        return _failure("malformed", "a media request names its sheet"), []
    wanted = header.get("media_types", [])
    if not isinstance(wanted, list) or not all(isinstance(item, str) for item in wanted):
        return _failure("malformed", "media_types is a list of media types"), []
    listed, following, oversized, external, notes = office_media(
        body,
        format,
        start=_bounded_int(header, "start", 0),
        max_items=min(_bounded_int(header, "max_items", 1000), MAX_ATTACHMENTS),
        media_types=wanted,
        max_pixels=_bounded_int(header, "max_pixels", 50_000_000),
        slides=slides,
        sheet=sheet,
    )
    attachments = [
        {"name": f"image-{index + 1}.{media_type.split('/')[1]}", "media_type": media_type, "size": len(data), **facts}
        for index, (facts, data, media_type) in enumerate(listed)
    ]
    reply = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "operation": "media",
        "attachments": attachments,
        "oversized": oversized,
        "following": following,
        "external": external,
        "notes": notes,
    }
    return reply, [data for _, data, _ in listed]


def _embedded(header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
    """The images embedded in the requested pages of a PDF, or every page, or placed in an Office file, from the
    requested index."""
    from grenslan.extraction.pdf import media

    kind = detect(body, "").binary
    if kind == "zip":
        office = _office(header, body)
        if office is None:
            return unsupported("the archive is not a DOCX, XLSX or PPTX file"), []
        return _office_media(header, body, office)
    if kind != "pdf":
        return unsupported(f"this worker does not extract images from {kind or 'text'} content"), []
    max_items = min(_bounded_int(header, "max_items", 1000), MAX_ATTACHMENTS)
    pages = None
    if "pages" in header:
        pages = _requested_pages(header, _bounded_int(header, "max_items", 1000))
        if pages is None:
            return _failure("malformed", "a media request names its pages as one-based numbers"), []
    wanted = header.get("media_types", [])
    if not isinstance(wanted, list) or not all(isinstance(item, str) for item in wanted):
        return _failure("malformed", "media_types is a list of media types"), []
    listed, following, oversized = media(
        body,
        pages,
        start=_bounded_int(header, "start", 0),
        max_items=max_items,
        media_types=wanted,
        max_pixels=_bounded_int(header, "max_pixels", 50_000_000),
    )
    attachments = [
        {"name": f"image-{index + 1}.{media_type.split('/')[1]}", "media_type": media_type, "size": len(data), **facts}
        for index, (facts, data, media_type) in enumerate(listed)
    ]
    reply = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "operation": "media",
        "attachments": attachments,
        "oversized": oversized,
        "following": following,
    }
    return reply, [data for _, data, _ in listed]


def _checking(header: dict[str, object], body: bytes) -> dict[str, object]:
    """Each image of a batch checked on its own: what it decodes as, within the pixel bound."""
    from grenslan.extraction.image import check_image

    listed = header.get("images")
    if not isinstance(listed, list) or len(listed) > MAX_ATTACHMENTS:
        return _failure("malformed", f"a check lists at most {MAX_ATTACHMENTS} images")
    sizes = [item.get("size") if isinstance(item, dict) else None for item in listed]
    if not all(isinstance(size, int) and not isinstance(size, bool) and size >= 0 for size in sizes):
        return _failure("malformed", "each image of a check has a size")
    if sum(sizes) != len(body):  # type: ignore[arg-type]
        return _failure("malformed", "the images' sizes do not add up to the body")
    max_pixels = _bounded_int(header, "max_pixels", 50_000_000)
    found = []
    offset = 0
    for size in sizes:
        found.append(check_image(body[offset : offset + size], max_pixels))  # type: ignore[operator]
        offset += size  # type: ignore[operator]
    return {"protocol": PROTOCOL_VERSION, "status": "ok", "operation": "check", "images": found}


def _document(header: dict[str, object], body: bytes) -> dict[str, object]:
    media_type = header.get("media_type")
    media_type = media_type if isinstance(media_type, str) else ""
    max_items = _bounded_int(header, "max_items", 1000)
    max_depth = _bounded_int(header, "max_recursion", 1000)
    max_output = _bounded_int(header, "max_output", 1 << 20)
    requested = header.get("format")
    if requested in OFFICE_FORMATS or (requested is None and detect(body, media_type).binary == "zip"):
        office = _office(header, body)
        if office is None:
            return unsupported("the archive is not a DOCX, XLSX or PPTX file")
        if requested is not None and requested != office:
            return unsupported(f"the content is {office}, not {requested}")
        return _office_document(header, body, office)
    if "pages" in header and (requested == "pdf" or (requested is None and detect(body, media_type).binary == "pdf")):
        return _paged(header, body, max_items, max_output)
    if requested == "svg" or (requested is None and detect(body, media_type).binary == "svg"):
        return _svg_document(body, max_items, max_depth, max_output)
    if requested is not None and requested not in FORMATS:
        return unsupported("the requested format is not one this worker processes")
    detection = detect(body, media_type)
    if detection.format is None:
        return unsupported(f"the content is {detection.binary} data, which this worker does not process")
    format = str(requested or detection.format)

    def parsed(format: str) -> dict[str, object]:
        builder = DocumentBuilder(format, output_bytes=max_output, max_items=max_items)
        _parse(format, body, media_type, builder, max_depth)
        return builder.reply()

    if format == "json" and requested is None and declared_format(media_type) != "json":
        # A JSON start is only a candidate: content that does not parse, or nests too deeply to, is text.
        try:
            return parsed("json")
        except Malformed, LimitExceeded:
            declared = declared_format(media_type)
            return parsed(declared if declared in ("markdown", "csv", "tsv") else "text")
    return parsed(format)


def _svg_document(body: bytes, max_items: int, max_depth: int, max_output: int) -> dict[str, object]:
    """An SVG's text, line by line, exactly as the file holds it."""
    from grenslan.extraction.svg import open_svg, svg_text

    document, _ = open_svg(body, max_items=max_items, max_depth=max_depth)
    builder = DocumentBuilder("svg", output_bytes=max_output, max_items=max_items)
    with document:
        for line in svg_text(document):
            if not builder.add("paragraph", line):
                break
    return builder.reply()


def _svg_inspection(body: bytes, max_items: int, max_depth: int) -> dict[str, object]:
    """An SVG's size in CSS pixels, and what the guard noted about its styles and external references."""
    import math

    from grenslan.extraction.svg import open_svg, svg_size

    document, facts = open_svg(body, max_items=max_items, max_depth=max_depth)
    with document:
        width, height = svg_size(document)
    return {
        "format": "svg",
        "metadata": {},
        "counts": {"frames": 1},
        "image": {
            "width": max(1, math.ceil(width)),
            "height": max(1, math.ceil(height)),
            "mode": "RGBA",
            "color_space": "rgba",
            "transparency": True,
            "orientation": "normal",
            "metadata": [],
            "metadata_truncated": False,
        },
        "svg": {"styled": facts.styled, "external_references": facts.external_references},
        "encrypted": False,
        "repaired": False,
    }


def _inspection(header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
    """What the binary content is, without extracting it; text content is ``unsupported`` here, as it is parsed."""
    detection = detect(body, header.get("media_type") if isinstance(header.get("media_type"), str) else "")  # type: ignore[arg-type]
    kind = detection.binary
    max_items = _bounded_int(header, "max_items", 1000)
    if kind == "pdf":
        from grenslan.extraction.pdf import inspect_pdf

        selected = None
        if "pages" in header:
            selected = _requested_pages(header, max_items)
            if selected is None:
                return _failure("malformed", "pages is a list of page numbers, at most max_items long"), []
        facts = inspect_pdf(body, max_items, selected)
    elif kind in ("png", "jpeg", "gif", "tiff", "webp"):
        from grenslan.extraction.image import inspect_image

        facts = inspect_image(body, _bounded_int(header, "max_pixels", 50_000_000), max_items)
    elif kind == "svg":
        facts = _svg_inspection(body, max_items, _bounded_int(header, "max_recursion", 1000))
    elif kind == "zip":
        from grenslan.extraction.office import inspect_office

        office = _office(header, body)
        if office is None:
            return unsupported("the archive is not a DOCX, XLSX or PPTX file"), []
        facts = inspect_office(body, office, max_items)
    else:
        return unsupported(f"this worker does not inspect {kind or 'text'} content"), []
    return {"protocol": PROTOCOL_VERSION, "status": "ok", "operation": "inspect", "attachments": [], **facts}, []


_DETECTED_BINARY = ("pdf", "png", "jpeg", "gif", "tiff", "webp", "svg")


def _detection(header: dict[str, object], body: bytes) -> dict[str, object]:
    """Which adopted format the body is, by its signature or start; an archive is Office only by its content types.

    Text formats are told apart as parsing would tell them, from the declared media type where content cannot;
    nothing is parsed, so content that starts like JSON is reported as JSON.
    """
    media_type = header.get("media_type")
    detection = detect(body, media_type if isinstance(media_type, str) else "")
    if detection.format is not None:
        return _detected(detection.format)
    if detection.binary in _DETECTED_BINARY:
        return _detected(str(detection.binary))
    if detection.binary == "zip":
        from grenslan.extraction.ooxml import office_format

        max_expansion = _bounded_int(header, "max_expansion", 64 << 20)
        office = office_format(
            body, max_entries=_bounded_int(header, "max_items", 1000), max_part_bytes=min(max_expansion, 1 << 20)
        )
        if office is not None:
            return _detected(office)
        return unsupported("the archive is not a DOCX, XLSX or PPTX file")
    return unsupported(f"the content is {detection.binary or 'unknown'} data, which is no supported format")


def _detected(format: str) -> dict[str, object]:
    return {"protocol": PROTOCOL_VERSION, "status": "ok", "operation": "detect", "format": format}


def handle(header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
    """Carry out the request's operation on the body: the reply object and its attachments, or why there are none."""
    operation = header.get("operation", "parse")
    if operation not in OPERATIONS:
        return _failure("malformed", "the request names an operation this worker does not perform"), []
    if header.get("selection") is not None:
        return _failure("unsupported", "this worker does not process a selection of the content"), []
    try:
        if operation == "inspect":
            return _inspection(header, body)
        if operation == "detect":
            return _detection(header, body), []
        if operation == "render":
            return _rendering(header, body)
        if operation == "media":
            return _embedded(header, body)
        if operation == "check":
            return _checking(header, body), []
        if operation == "ocr":
            return _recognizing(header, body), []
        if operation == "transform":
            return _transforming(header, body)
        return _document(header, body), []
    except Malformed as error:
        return _failure("malformed", str(error)), []
    except Unsupported as error:
        return _failure("unsupported", str(error)), []
    except LimitExceeded as error:
        return _failure("limit", str(error)), []
    except InvalidRequest as error:
        return _failure("invalid", str(error)), []
    except RecursionError:
        return _failure("limit", "the content nests deeper than the parser can follow"), []
    except MemoryError:
        return _failure("limit", "the content needs more memory than the limit"), []
    except Exception as error:  # noqa: BLE001 - every parser failure is reported, never raised
        return _failure("malformed", f"the parser failed: {type(error).__name__}"), []


def make_undumpable() -> None:
    """Close this process's memory to every other process of its user (``PR_SET_DUMPABLE`` 0).

    Workers of one user share the user's identity; a non-dumpable worker cannot be traced and its
    ``/proc/<pid>/mem`` cannot be opened by them, whatever the host's Yama setting. A forked child keeps the
    flag, but a program the worker executes is dumpable again (``execve`` resets it), so a program run on content
    needs confinement of its own. Raises ``OSError`` if the kernel refuses.
    """
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def reply_channel() -> BinaryIO:
    """The reply channel: the original standard output, moved to a descriptor of its own. Standard output then
    goes to standard error, so text a parsing library prints is drained there and never enters the reply."""
    sys.stdout.flush()
    stream = sys.stdout.buffer
    try:
        descriptor = stream.fileno()
    except OSError, ValueError:
        descriptor = None
    if descriptor != 1:
        # Standard output is not the process's descriptor 1, as when the host runs inside a test: there is no
        # worker channel to protect, so the stream is the reply channel as it is.
        return stream
    channel = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    return channel


def main(max_body: int = MAX_BODY_BYTES) -> int:
    try:
        make_undumpable()
    except OSError:
        return CONFINEMENT_UNAVAILABLE
    channel = reply_channel()
    warnings.simplefilter("ignore")
    logging.disable(logging.CRITICAL)
    attachments: list[bytes]
    try:
        header, body = decode_request(sys.stdin.buffer, MAX_HEADER_BYTES, max_body)
    except ProtocolViolation as error:
        reply, attachments = _failure("malformed", f"the request is invalid: {error}"), []
    else:
        reply, attachments = handle(header, body)
    channel.write(encode_reply(reply, attachments))
    channel.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
