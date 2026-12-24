"""PDF, image and Office test content, built in memory so that no binary fixture is committed."""

from __future__ import annotations

import io
import random
import zipfile
from collections.abc import Callable
from typing import Any

import docx
import openpyxl
import pptx
import pymupdf
from docx.oxml import parse_xml
from PIL import Image


def pdf(pages: int = 3, *, title: str = "Report", author: str = "A. Writer", language: str | None = "en") -> bytes:
    document = pymupdf.open()
    for number in range(pages):
        document.new_page().insert_text((72, 72), f"Page {number + 1}")
    document.set_metadata({"title": title, "author": author})
    if language is not None:
        document.xref_set_key(document.pdf_catalog(), "Lang", f"({language})")
    return bytes(document.tobytes())


def large_pdf(pages: int = 80) -> bytes:
    """About 430 KiB a page: each page has an incompressible picture and the line ``Marker page N``.

    The bytes are the same on every call, and nothing in the file is compressed.
    """
    noise = random.Random(497)  # noqa: S311 - fixture bytes, not a secret
    document = pymupdf.open()
    for number in range(1, pages + 1):
        picture = Image.frombytes("RGB", (380, 380), noise.randbytes(380 * 380 * 3))
        out = io.BytesIO()
        picture.save(out, format="PNG", compress_level=0)
        page = document.new_page()
        page.insert_text((72, 72), f"Marker page {number}")
        page.insert_image(pymupdf.Rect(72, 100, 452, 480), stream=out.getvalue())
    document.set_metadata({"title": "Large report", "author": "A. Writer"})
    return bytes(document.tobytes(garbage=0, deflate=False))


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


def _raw_pdf(objects: list[bytes]) -> bytes:
    """A PDF from numbered object bodies, with a correct cross-reference table."""
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def pdf_with_missing_pages() -> bytes:
    """A page tree that claims two pages and points at an object that does not exist."""
    return _raw_pdf([b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Count 2 /Kids [999 0 R] >>"])


def pdf_without_pages() -> bytes:
    """A catalog with no page tree."""
    return _raw_pdf([b"<< /Type /Catalog >>"])


def mpo_jpeg() -> bytes:
    """A JPEG carrying a second picture in an MPF header, as phones write for gain maps."""
    buffer = io.BytesIO()
    first, second = Image.new("RGB", (32, 24), "white"), Image.new("RGB", (32, 24), "black")
    first.save(buffer, "MPO", save_all=True, append_images=[second])
    return buffer.getvalue()


def macro_enabled(package: bytes, main_part: str, content_type: str) -> bytes:
    """``package`` with its main part's content type replaced by the macro-enabled one."""
    source = zipfile.ZipFile(io.BytesIO(package))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "[Content_Types].xml":
                start = data.index(f'PartName="{main_part}"'.encode())
                begin = data.index(b'ContentType="', start) + len(b'ContentType="')
                data = data[:begin] + content_type.encode() + data[data.index(b'"', begin) :]
            output.writestr(info, data)
    return buffer.getvalue()


def truncated(data: bytes, keep: float = 0.6) -> bytes:
    return data[: int(len(data) * keep)]


def multipage_tiff(pages: int = 3) -> bytes:
    buffer = io.BytesIO()
    images = [Image.new("RGB", (64, 48), (index * 50, 0, 0)) for index in range(pages)]
    images[0].save(buffer, "TIFF", save_all=True, append_images=images[1:])
    return buffer.getvalue()


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def patch_zip(package: bytes, edits: dict[str, Callable[[bytes], bytes]], added: dict[str, bytes]) -> bytes:
    """``package`` with each named entry passed through its edit and the ``added`` entries appended."""
    source = zipfile.ZipFile(io.BytesIO(package))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
        for info in source.infolist():
            data = source.read(info)
            if info.filename in edits:
                data = edits[info.filename](data)
            output.writestr(info, data)
        for name, data in added.items():
            output.writestr(name, data)
    return buffer.getvalue()


def _append(element: Any, xml: str) -> None:
    element.append(parse_xml(xml))


def docx_rich() -> bytes:
    """A DOCX with a title, headings, a list, a spanning table with a nested table, a hyperlink, tracked changes,
    a comment, a header, a footer and a footnote."""
    document = docx.Document()
    document.core_properties.title = "Annual plan"
    document.add_heading("Annual plan", 0)
    document.add_heading("Goals", 1)
    commented = document.add_paragraph("Grow steadily.")
    document.add_comment(commented.runs, text="Check this", author="A")
    document.add_paragraph("First item", style="List Bullet")
    document.add_paragraph("Second item", style="List Bullet")
    document.add_heading("Details", 2)
    linked = document.add_paragraph("See ")
    _append(
        linked._p,
        f'<w:hyperlink xmlns:w="{_W}" xmlns:r="{_R}" r:id="rIdLink1"><w:r><w:t>the site</w:t></w:r></w:hyperlink>',
    )
    document.part.rels.get_or_add_ext_rel(
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", "https://example.invalid/"
    )
    table = document.add_table(rows=2, cols=2)
    top = table.cell(0, 0).merge(table.cell(0, 1))
    top.text = "Wide"
    table.cell(1, 0).text = "Left"
    table.cell(1, 1).text = "Right"
    inner = table.cell(1, 1).add_table(rows=1, cols=1)
    inner.cell(0, 0).text = "Inner"
    changed = document.add_paragraph()
    _append(changed._p, f'<w:r xmlns:w="{_W}"><w:t xml:space="preserve">Kept </w:t></w:r>')
    _append(
        changed._p,
        f'<w:ins xmlns:w="{_W}" w:id="91" w:author="A"><w:r><w:t xml:space="preserve">added </w:t></w:r></w:ins>',
    )
    _append(
        changed._p, f'<w:del xmlns:w="{_W}" w:id="92" w:author="A"><w:r><w:delText>removed</w:delText></w:r></w:del>'
    )
    noted = document.add_paragraph("Noted")
    _append(noted._p, f'<w:r xmlns:w="{_W}"><w:footnoteReference w:id="1"/></w:r>')
    section = document.sections[0]
    section.header.paragraphs[0].text = "Company header"
    section.footer.paragraphs[0].text = "Page footer"
    buffer = io.BytesIO()
    document.save(buffer)
    # The hyperlink's relationship id is whatever python-docx assigned; point the hyperlink at it.
    rid = next(rel.rId for rel in document.part.rels.values() if rel.reltype.endswith("/hyperlink") and rel.is_external)
    footnotes = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes xmlns:w="{_W}">'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p>'
        '</w:footnote><w:footnote w:id="1"><w:p><w:r><w:t>A footnote.</w:t></w:r></w:p></w:footnote></w:footnotes>'
    ).encode()
    return patch_zip(
        buffer.getvalue(),
        {
            "word/document.xml": lambda data: data.replace(b'r:id="rIdLink1"', f'r:id="{rid}"'.encode()),
            "word/_rels/document.xml.rels": lambda data: data.replace(
                b"</Relationships>",
                b'<Relationship Id="rIdFoot1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                b'relationships/footnotes" Target="footnotes.xml"/></Relationships>',
            ),
            "[Content_Types].xml": lambda data: data.replace(
                b"</Types>",
                b'<Override PartName="/word/footnotes.xml" ContentType="application/'
                b'vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/></Types>',
            ),
        },
        {"word/footnotes.xml": footnotes},
    )


def with_doctype(package: bytes, part: str) -> bytes:
    """``package`` with a document type declaration, and an entity, at the start of ``part``."""
    declaration = b'<!DOCTYPE x [<!ENTITY e "boom">]>'

    def declare(data: bytes) -> bytes:
        if data.startswith(b"<?xml"):
            end = data.index(b"?>") + 2
            return data[:end] + declaration + data[end:]
        return declaration + data

    names = {info.filename for info in zipfile.ZipFile(io.BytesIO(package)).infolist()}
    if part in names:
        return patch_zip(package, {part: declare}, {})
    return patch_zip(package, {}, {part: declare(b'<?xml version="1.0"?><root/>')})


def docm_file() -> bytes:
    """A macro-enabled DOCX: its main part's content type says so, and it carries a ``vbaProject.bin``."""
    return patch_zip(
        docx_file(),
        {
            "[Content_Types].xml": lambda data: data.replace(
                b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
                b"application/vnd.ms-word.document.macroEnabled.main+xml",
            )
        },
        {"word/vbaProject.bin": b"\xd0\xcf\x11\xe0 not a real project"},
    )


def docx_nested_tables(depth: int) -> bytes:
    """A DOCX whose table holds a table, ``depth`` tables deep."""
    document = docx.Document()
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Level 1"
    for level in range(2, depth + 1):
        table = table.cell(0, 0).add_table(rows=1, cols=1)
        table.cell(0, 0).text = f"Level {level}"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _workbook_bytes(workbook: openpyxl.Workbook) -> bytes:
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def xlsx_rich() -> bytes:
    """A workbook with a visible ``Sales`` sheet and a hidden ``Hidden`` one.

    Sales holds text, numbers, a date and an error; a formula storing 5.5, one storing no value and one storing the
    empty string; a merged range; a hidden row and a hidden column; a table part ``Items`` and a defined name
    ``Total``. openpyxl computes nothing, so the stored values are written into the sheet's XML.
    """
    import datetime

    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.table import Table

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Sales"
    for reference, value in {
        "A1": "Item", "B1": "Amount", "A2": "Pens", "B2": 3, "B3": 2.5, "B4": "=SUM(B2:B3)", "B5": "=B4*2",
        "B6": '=""', "C2": datetime.date(2026, 1, 2), "C3": "#DIV/0!", "A7": "Merged", "A9": "hidden row",
        "D2": "secret",
    }.items():  # fmt: skip
        sheet[reference] = value
    sheet.merge_cells("A7:B8")
    sheet.row_dimensions[9].hidden = True
    sheet.column_dimensions["D"].hidden = True
    sheet.add_table(Table(displayName="Items", ref="A1:B3"))
    workbook.defined_names["Total"] = DefinedName("Total", attr_text="Sales!$B$4")
    hidden = workbook.create_sheet("Hidden")
    hidden["A1"] = "behind"
    hidden.sheet_state = "hidden"
    return patch_zip(
        _workbook_bytes(workbook),
        {
            "xl/worksheets/sheet1.xml": lambda data: (
                data.replace(b"<f>SUM(B2:B3)</f><v></v>", b"<f>SUM(B2:B3)</f><v>5.5</v>")
                .replace(b"<f>B4*2</f><v></v>", b"<f>B4*2</f>")
                .replace(b'<c r="B6"><f>""</f><v></v></c>', b'<c r="B6" t="str"><f>""</f><v></v></c>')
            )
        },
        {},
    )


def xlsx_wide(rows: int, columns: int) -> bytes:
    """A one-sheet workbook ``Wide`` filled with numbers, ``rows`` by ``columns``."""
    workbook = openpyxl.Workbook(write_only=True)
    sheet = workbook.create_sheet("Wide")
    for row in range(rows):
        sheet.append([row * columns + column for column in range(columns)])
    return _workbook_bytes(workbook)


def _presentation_bytes(presentation: Any) -> bytes:
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def pptx_rich() -> bytes:
    """A two-slide deck: slide 1 has a title, a two-paragraph text box, a table, a group holding a text box, a
    picture, a chart and notes; slide 2 is hidden and titled ``Secret``."""
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Plan"
    box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    box.name = "Body"
    box.text_frame.text = "First point"
    box.text_frame.add_paragraph().text = "Second point"
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table
    table.cell(0, 0).merge(table.cell(0, 1))
    table.cell(0, 0).text = "Wide"
    table.cell(1, 0).text = "Left"
    table.cell(1, 1).text = "Right"
    group = slide.shapes.add_group_shape()
    group.name = "Group"
    group.shapes.add_textbox(Inches(5), Inches(1), Inches(2), Inches(1)).text_frame.text = "Grouped"
    slide.shapes.add_picture(io.BytesIO(image("PNG")), Inches(6), Inches(4))
    data = CategoryChartData()  # type: ignore[no-untyped-call]
    data.categories = ["A"]
    data.add_series("S", (1,))  # type: ignore[no-untyped-call]
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(5), Inches(2), Inches(1), data)
    slide.notes_slide.notes_text_frame.text = "Speak slowly"
    hidden = presentation.slides.add_slide(presentation.slide_layouts[5])
    hidden.shapes.title.text = "Secret"
    hidden._element.set("show", "0")
    presentation.core_properties.title = "Deck"
    return _presentation_bytes(presentation)


def pptx_nested_groups(depth: int) -> bytes:
    """A one-slide deck whose text box is inside ``depth`` nested groups."""
    from pptx.util import Inches

    presentation = pptx.Presentation()
    shapes = presentation.slides.add_slide(presentation.slide_layouts[6]).shapes
    for _ in range(depth):
        shapes = shapes.add_group_shape().shapes
    shapes.add_textbox(Inches(1), Inches(1), Inches(1), Inches(1)).text_frame.text = "Deep"
    return _presentation_bytes(presentation)


def pptm_file() -> bytes:
    """A macro-enabled deck: its main part's content type says so, and it carries a ``vbaProject.bin``."""
    return patch_zip(
        pptx_file(),
        {
            "[Content_Types].xml": lambda data: data.replace(
                b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
            )
        },
        {"ppt/vbaProject.bin": b"\xd0\xcf\x11\xe0 not a real project"},
    )


def docx_with_images() -> bytes:
    """A DOCX with a small PNG, a JPEG, a PNG claiming 30000 by 30000 pixels, and a picture linked from outside."""
    from docx.shared import Inches

    document = docx.Document()
    document.add_paragraph("Pictures follow.")
    document.add_picture(io.BytesIO(image("PNG")), width=Inches(1))
    document.add_picture(io.BytesIO(image("JPEG")), width=Inches(1))
    document.add_picture(io.BytesIO(pixel_bomb()), width=Inches(1))
    linked = document.add_picture(io.BytesIO(image("PNG", (8, 8))), width=Inches(1))
    blip = linked._inline.xpath(".//a:blip")[0]
    embedded = blip.get(f"{{{_R}}}embed")
    del blip.attrib[f"{{{_R}}}embed"]
    blip.set(f"{{{_R}}}link", "rIdLinked1")
    document.part.drop_rel(embedded)
    buffer = io.BytesIO()
    document.save(buffer)
    return patch_zip(
        buffer.getvalue(),
        {
            "word/_rels/document.xml.rels": lambda data: data.replace(
                b"</Relationships>",
                b'<Relationship Id="rIdLinked1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                b'relationships/image" Target="https://example.invalid/x.png" TargetMode="External"/>'
                b"</Relationships>",
            )
        },
        {},
    )


def office_with_inert_content() -> bytes:
    """A macro-enabled DOCX with an OLE embedding, an ActiveX control, a data connection, an embedded font and a
    link to an external file."""
    return patch_zip(
        docm_file(),
        {
            "word/_rels/document.xml.rels": lambda data: data.replace(
                b"</Relationships>",
                b'<Relationship Id="rIdAttached1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                b'relationships/attachedTemplate" Target="file:///templates/normal.dotm" TargetMode="External"/>'
                b"</Relationships>",
            )
        },
        {
            "word/embeddings/oleObject1.bin": b"\xd0\xcf\x11\xe0 not a real object",
            "word/activeX/activeX1.xml": b'<?xml version="1.0"?><ax:ocx xmlns:ax="urn:x"/>',
            "word/activeX/activeX1.bin": b"\x00\x01",
            "word/connections.xml": b'<?xml version="1.0"?><connections xmlns="urn:x"/>',
            "word/fonts/font1.odttf": b"\x00\x01",
        },
    )
