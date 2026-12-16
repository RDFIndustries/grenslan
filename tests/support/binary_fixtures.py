"""PDF, image and Office test content, built in memory so that no binary fixture is committed."""

from __future__ import annotations

import io
import zipfile

import docx
import openpyxl
import pptx
import pymupdf
from PIL import Image


def pdf(pages: int = 3, *, title: str = "Report", author: str = "A. Writer", language: str | None = "en") -> bytes:
    document = pymupdf.open()
    for number in range(pages):
        document.new_page().insert_text((72, 72), f"Page {number + 1}")
    document.set_metadata({"title": title, "author": author})
    if language is not None:
        document.xref_set_key(document.pdf_catalog(), "Lang", f"({language})")
    return bytes(document.tobytes())


def encrypted_pdf() -> bytes:
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "Secret")
    return bytes(document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="password", owner_pw="owner"))


def image(format: str, size: tuple[int, int] = (64, 48), *, mode: str = "RGB", dpi: int = 96) -> bytes:
    buffer = io.BytesIO()
    options: dict[str, object] = {"dpi": (dpi, dpi)} if format in ("PNG", "JPEG", "TIFF") else {}
    Image.new(mode, size, "white").save(buffer, format, **options)
    return buffer.getvalue()


def animated_gif(frames: int = 3) -> bytes:
    images = [Image.new("RGB", (16, 16), (index * 60 % 256, 255 - index * 60 % 256, 0)) for index in range(frames)]
    buffer = io.BytesIO()
    images[0].save(buffer, "GIF", save_all=True, append_images=images[1:], duration=100, loop=0)
    return buffer.getvalue()


def pixel_bomb() -> bytes:
    """A small PNG whose header claims 30000 by 30000 pixels."""
    buffer = io.BytesIO()
    Image.new("1", (30000, 30000)).save(buffer, "PNG")
    return buffer.getvalue()


def docx_file(title: str = "Memo", author: str = "A. Writer") -> bytes:
    document = docx.Document()
    document.add_heading("Memo", 1)
    document.add_paragraph("Body text.")
    document.core_properties.title = title
    document.core_properties.author = author
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def xlsx_file(sheets: int = 2, title: str = "Budget") -> bytes:
    workbook = openpyxl.Workbook()
    workbook.active.title = "Sheet 1"
    workbook.active["A1"] = "=SUM(1,2)"
    for number in range(2, sheets + 1):
        workbook.create_sheet(f"Sheet {number}")
    workbook.properties.title = title
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def pptx_file(slides: int = 2, title: str = "Deck") -> bytes:
    presentation = pptx.Presentation()
    for number in range(slides):
        slide = presentation.slides.add_slide(presentation.slide_layouts[0])
        slide.shapes.title.text = f"Slide {number + 1}"
    presentation.core_properties.title = title
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def with_external_link(xlsx: bytes, target: str = "http://external.invalid/book.xlsx") -> bytes:
    """``xlsx`` with an external workbook link, which a reader must never follow."""
    source = zipfile.ZipFile(io.BytesIO(xlsx))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "xl/workbook.xml":
                data = data.replace(
                    b"</workbook>",
                    b'<externalReferences><externalReference xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
                    b'2006/relationships" r:id="rIdExt1"/></externalReferences></workbook>',
                )
            elif info.filename == "xl/_rels/workbook.xml.rels":
                data = data.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdExt1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                    b'relationships/externalLink" Target="externalLinks/externalLink1.xml"/></Relationships>',
                )
            elif info.filename == "[Content_Types].xml":
                data = data.replace(
                    b"</Types>",
                    b'<Override PartName="/xl/externalLinks/externalLink1.xml" ContentType="application/'
                    b'vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml"/></Types>',
                )
            output.writestr(info, data)
        output.writestr(
            "xl/externalLinks/externalLink1.xml",
            '<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<externalBook r:id="rId1"/></externalLink>',
        )
        output.writestr(
            "xl/externalLinks/_rels/externalLink1.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            f'externalLinkPath" Target="{target}" TargetMode="External"/></Relationships>',
        )
    return buffer.getvalue()


def zip_bomb_docx(entries: int = 0, expanded_bytes: int = 0) -> bytes:
    """A DOCX padded with many entries or one highly compressible entry."""
    source = zipfile.ZipFile(io.BytesIO(docx_file()))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
        for info in source.infolist():
            output.writestr(info, source.read(info))
        for index in range(entries):
            output.writestr(f"padding/{index}.xml", b"<x/>")
        if expanded_bytes:
            output.writestr("padding/zeros.xml", b"\x00" * expanded_bytes)
    return buffer.getvalue()
