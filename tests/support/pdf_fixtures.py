"""PDF test documents, generated deterministically in memory so that no binary fixture of unknown origin is committed.

Each builder returns the PDF's bytes. The module's constants are the text the generator put on the pages, against
which extraction is measured: native text must come back exactly, recognized text within a character error rate.
"""

# ruff: noqa: RUF001 - the minus sign and Greek letters are the technical characters under test

from __future__ import annotations

import functools
import io
import random
import zlib
from pathlib import Path

import pymupdf
from PIL import Image, ImageFilter

FONT_FILE = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
FONT = {"fontname": "dejavu", "fontfile": str(FONT_FILE)}

LEFT = "Left column paragraph one. The pressure is 101.325 kPa at 25 °C. " * 6
RIGHT = "Right column text follows. Resistance Ω = 4.7 kΩ ± 5 %. " * 6
SYMBOLS = ("°C", "kΩ", "±", "²", "∑", "≤", "∞", "10⁻³", "H₂O", "µm", "≠", "−")
SYMBOL_LINE = "E = mc²; ∑ᵢ xᵢ ≤ ∞; α = 0.05; 10⁻³ m³/s; H₂O; µm; ≈; ≠; 25 °C; 4.7 kΩ ± 5 %; T = −40"
TABLE_ROWS = (
    ("Sample", "Mass (g)", "Temp (°C)", "Note"),
    ("A-1", "12.50", "21.0", "ok"),
    ("A-2", "", "22.5", "missing mass"),
    ("B-1", "9.75", "−40.0", "cold"),
)
BORDERLESS_ROWS = (
    ("Run", "Voltage (V)", "Current (mA)", "Status"),
    ("1", "3.30", "12.4", "pass"),
    ("2", "3.29", "", "no reading"),
    ("3", "5.00", "41.9", "pass"),
    ("4", "−0.02", "0.0", "fault"),
)
SCANNED_TEXT = (
    "This page was scanned. Invoice number 48213 dated 2026-03-04. Total due 1,250.00 USD. "
    "Payment is expected within thirty days of the invoice date."
)
MIXED_NATIVE = "Native first page of a mixed document, with enough text to be read without recognition."
OUTLINE = ((1, "Introduction", 1), (2, "Scope", 2), (1, "Methods", 3), (2, "Sampling", 3), (1, "Results", 5))


def _native_columns(page: pymupdf.Page, number: int) -> None:
    page.insert_text((72, 60), f"Heading of page {number}", fontsize=16, **FONT)
    page.insert_textbox(pymupdf.Rect(72, 80, 290, 700), LEFT, fontsize=10, **FONT)
    page.insert_textbox(pymupdf.Rect(310, 80, 530, 700), RIGHT, fontsize=10, **FONT)


@functools.cache
def native_two_column() -> bytes:
    document = pymupdf.open()
    for number in range(1, 4):
        _native_columns(document.new_page(), number)
    return bytes(document.tobytes())


def _cell(page: pymupdf.Page, rect: pymupdf.Rect, text: str, *, border: bool = True, size: float = 10) -> None:
    if border:
        page.draw_rect(rect, color=(0, 0, 0), width=0.7)
    page.insert_textbox(pymupdf.Rect(rect.x0 + 3, rect.y0 + 4, rect.x1 - 3, rect.y1), text, fontsize=size, **FONT)


@functools.cache
def table_symbols() -> bytes:
    """A ruled table with an empty cell and a negative value, then a line of technical symbols."""
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 60), "Table 1. Measurements", fontsize=14, **FONT)
    for row, cells in enumerate(TABLE_ROWS):
        for column, text in enumerate(cells):
            x, y = 72 + column * 110, 80 + row * 22
            _cell(page, pymupdf.Rect(x, y, x + 110, y + 22), text)
    page.insert_text((72, 200), SYMBOL_LINE, fontsize=11, **FONT)
    return bytes(document.tobytes())


@functools.cache
def table_borderless() -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 60), "Table 2. Borderless results", fontsize=13, **FONT)
    for row, cells in enumerate(BORDERLESS_ROWS):
        for column, text in enumerate(cells):
            x, y = 72 + column * 115, 80 + row * 18
            _cell(page, pymupdf.Rect(x, y, x + 115, y + 18), text, border=False, size=9)
    page.draw_line((72, 98), (532, 98), width=0.8)
    return bytes(document.tobytes())


@functools.cache
def table_merged() -> bytes:
    """Header cells "Q1" and "Q2" each span two columns; "Region" spans two rows; one cell is empty."""
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 60), "Table 3. Merged headers", fontsize=13, **FONT)
    x = (72, 162, 242, 322, 402, 482)
    y = (80, 100, 120, 156, 176)
    _cell(page, pymupdf.Rect(x[0], y[0], x[1], y[2]), "Region", size=9)
    _cell(page, pymupdf.Rect(x[1], y[0], x[3], y[1]), "Q1", size=9)
    _cell(page, pymupdf.Rect(x[3], y[0], x[5], y[1]), "Q2", size=9)
    for index, text in enumerate(("Units", "Revenue (k$)", "Units", "Revenue (k$)")):
        _cell(page, pymupdf.Rect(x[1 + index], y[1], x[2 + index], y[2]), text, size=9)
    data = (("North", "120", "1,450.5", "131", "1,602.0"), ("South", "98", "1,101.2", "", "1,190.8"))
    for row, cells in enumerate(data):
        for column, text in enumerate(cells):
            _cell(page, pymupdf.Rect(x[column], y[2 + row], x[column + 1], y[3 + row]), text, size=9)
    return bytes(document.tobytes())


def scan_page(text_page: pymupdf.Page, dpi: int, *, skew: float = 0.0, noise: float = 0.0, quality: int = 95) -> bytes:
    """A page image as a scanner would make it: rendered, rotated, speckled, blurred and JPEG-compressed."""
    rendered = text_page.get_pixmap(dpi=dpi, colorspace="gray").tobytes("png")
    image = Image.open(io.BytesIO(rendered)).convert("L")
    if skew:
        image = image.rotate(skew, expand=True, fillcolor=255)
    if noise:
        speckle = random.Random(7)  # noqa: S311 - a fixed, reproducible speckle, not a secret
        pixels = image.load()
        assert pixels is not None
        for _ in range(int(image.width * image.height * noise)):
            pixels[speckle.randrange(image.width), speckle.randrange(image.height)] = speckle.choice((0, 255))
        image = image.filter(ImageFilter.GaussianBlur(0.6))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def _scanned_page(document: pymupdf.Document, text: str, dpi: int, **degrade: float) -> None:
    source = pymupdf.open()
    page = source.new_page()
    page.insert_textbox(pymupdf.Rect(72, 72, 520, 400), text, fontsize=14, **FONT)
    target = document.new_page(width=page.rect.width, height=page.rect.height)
    target.insert_image(target.rect, stream=scan_page(page, dpi, **degrade))  # type: ignore[arg-type]


@functools.cache
def scanned(dpi: int = 300) -> bytes:
    """One page that is only an image of text; at 150 dpi it is also skewed, speckled and compressed."""
    document = pymupdf.open()
    degrade = {} if dpi >= 300 else {"skew": 1.5, "noise": 0.003, "quality": 50}
    _scanned_page(document, SCANNED_TEXT, dpi, **degrade)
    return bytes(document.tobytes())


@functools.cache
def scanned_columns() -> bytes:
    """``native_two_column``'s first page as a 300 dpi scan."""
    source = pymupdf.open()
    page = source.new_page()
    _native_columns(page, 1)
    document = pymupdf.open()
    target = document.new_page(width=page.rect.width, height=page.rect.height)
    target.insert_image(target.rect, stream=scan_page(page, 300))
    return bytes(document.tobytes())


@functools.cache
def mixed() -> bytes:
    """A native first page, then a scanned second page."""
    document = pymupdf.open()
    document.new_page().insert_textbox(pymupdf.Rect(72, 72, 520, 200), MIXED_NATIVE, fontsize=12, **FONT)
    _scanned_page(document, SCANNED_TEXT, 300)
    return bytes(document.tobytes())


@functools.cache
def outline() -> bytes:
    """Six pages whose outline nests "Scope" under "Introduction" and "Sampling" under "Methods"."""
    document = pymupdf.open()
    for number in range(1, 7):
        document.new_page().insert_text((72, 72), f"Outline page {number}", fontsize=12)
    document.set_toc([list(entry) for entry in OUTLINE])
    return bytes(document.tobytes())


@functools.cache
def huge_page() -> bytes:
    """A normal page, a page wider than 14,400 points, and another normal page."""
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "Before the huge page", fontsize=12)
    document.new_page(width=15000, height=800).insert_text((72, 72), "Huge page", fontsize=12)
    document.new_page().insert_text((72, 72), "After the huge page", fontsize=12)
    return bytes(document.tobytes())


@functools.cache
def encrypted() -> bytes:
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "Secret", fontsize=12)
    return bytes(document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="password", owner_pw="owner"))


def malformed() -> bytes:
    return b"%PDF-1.7\n1 0 obj << /Type /Catalog /Pages 9 0 R >> endobj\nthis is not a cross-reference table\n%%EOF\n"


def _raw_pdf(objects: list[bytes]) -> bytes:
    """A PDF written object by object, for structures no PDF library would write on purpose."""
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)
    return bytes(out)


def _stream(data: bytes, entries: bytes = b"") -> bytes:
    return b"<< /Length %d %s>>\nstream\n" % (len(data), entries) + data + b"\nendstream"


_PAGES = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
_CATALOG = b"<< /Type /Catalog /Pages 2 0 R >>"


@functools.cache
def unmapped_font() -> bytes:
    """A page whose only font maps every character to the private use area: text with no usable characters."""
    content = b"BT /F1 12 Tf 72 700 Td (ABCDEFGHIJKLMNOPQRSTUVWXYZ) Tj 0 -20 Td (ABCDEFGHIJKLMNOPQRSTUVWXYZ) Tj ET"
    names = b" ".join(b"/g%d" % index for index in range(26))
    procs = b" ".join(b"/g%d 6 0 R" % index for index in range(26))
    cmap = (
        b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Unmapped def "
        b"1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfrange <41> <5A> <E000> endbfrange "
        b"endcmap CMapName currentdict /CMap defineresource pop end end"
    )
    font = (
        b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 10 10] /FontMatrix [0.1 0 0 0.1 0 0] /CharProcs << "
        + procs
        + b" >> /Encoding << /Type /Encoding /Differences [65 "
        + names
        + b"] >> /FirstChar 65 /LastChar 90 /Widths ["
        + b"10 " * 26
        + b"] /ToUnicode 7 0 R >>"
    )
    page = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>"
    )
    return _raw_pdf(
        [_CATALOG, _PAGES, page, _stream(content), font, _stream(b"0 0 0 0 10 10 d1 0 0 10 10 re f"), _stream(cmap)]
    )


def object_loop() -> bytes:
    """A page tree whose second level names the root as its child."""
    return _raw_pdf(
        [
            _CATALOG,
            b"<< /Type /Pages /Kids [3 0 R] /Count 2 >>",
            b"<< /Type /Pages /Parent 2 0 R /Kids [2 0 R] /Count 1 >>",
        ]
    )


@functools.cache
def stream_bomb(expanded_bytes: int = 256 << 20) -> bytes:
    """One page whose content stream is a few hundred kilobytes compressed and ``expanded_bytes`` decompressed."""
    compressor = zlib.compressobj(9)
    chunk = b" " * (1 << 20)
    data = b"".join(compressor.compress(chunk) for _ in range(expanded_bytes >> 20)) + compressor.flush()
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>"
    return _raw_pdf([_CATALOG, _PAGES, page, _stream(data, b"/Filter /FlateDecode ")])


def _picture(size: tuple[int, int], color: tuple[int, int, int], format: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format)
    return buffer.getvalue()


@functools.cache
def image_heavy() -> bytes:
    """Two pages: a PNG and a JPEG on page 1, the same PNG placed again on page 2, and a large image on page 2."""
    document = pymupdf.open()
    png = _picture((120, 80), (200, 30, 30), "PNG")
    jpeg = _picture((90, 60), (30, 30, 200), "JPEG")
    first = document.new_page()
    first.insert_text((72, 60), "Figures", fontsize=12)
    first.insert_image(pymupdf.Rect(72, 80, 192, 160), stream=png)
    first.insert_image(pymupdf.Rect(220, 80, 310, 140), stream=jpeg)
    # Read before the next page is added: adding a page leaves the earlier page object without its document.
    xref = first.get_images()[0][0]
    second = document.new_page()
    second.insert_image(pymupdf.Rect(72, 80, 192, 160), xref=xref)
    second.insert_image(pymupdf.Rect(72, 200, 472, 500), stream=_picture((2000, 1500), (30, 160, 30), "PNG"))
    return bytes(document.tobytes())


@functools.cache
def pages(count: int = 300) -> bytes:
    """``count`` pages, page N headed "Page N" with a line that names it."""
    document = pymupdf.open()
    for number in range(1, count + 1):
        page = document.new_page()
        page.insert_text((72, 72), f"Page {number}", fontsize=16)
        page.insert_text((72, 100), f"This is the body text of page number {number}.", fontsize=11)
    return bytes(document.tobytes())


def character_error_rate(found: str, expected: str) -> float:
    """The edit distance between the texts, whitespace collapsed, over the expected text's length."""
    a, b = " ".join(found.split()), " ".join(expected.split())
    previous = list(range(len(b) + 1))
    for i, left in enumerate(a, 1):
        current = [i]
        for j, right in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (left != right)))
        previous = current
    return previous[-1] / max(1, len(b))
