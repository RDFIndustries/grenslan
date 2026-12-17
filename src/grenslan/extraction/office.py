"""DOCX, XLSX and PPTX in the parser worker: the package checks every read starts with, and inspection (PC-045).

The archive is checked before any library opens it: at most ``max_entries``
entries, and at most ``max_expansion`` bytes uncompressed in all. Then every
XML part's prolog is scanned, and a part that declares a document type refuses
the whole file: genuine Office XML has none, and none is ever processed. Workbooks
are opened read-only without their external links and without evaluating
anything, so a link or formula is never followed. Macros are never run; the
libraries do not run them.
"""

from __future__ import annotations

import codecs
import io
import posixpath
import re
import zipfile
from typing import IO, Any, cast
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as SafeTree
from defusedxml import DefusedXmlException
from lxml import etree

from grenslan.extraction.document import LimitExceeded, Malformed, Unsupported, clean
from grenslan.extraction.ooxml import OfficeFormat
from grenslan.extraction.protocol import METADATA_CHARS


def check_archive(body: bytes, *, max_entries: int, max_expansion: int) -> None:
    """Refuse an archive with too many entries or too much uncompressed content, before reading any entry."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            entries = archive.infolist()
    except (zipfile.BadZipFile, OSError, ValueError) as error:
        raise Malformed("the Office file is not a readable archive") from error
    if len(entries) > max_entries:
        raise LimitExceeded(f"the archive has more than {max_entries} entries")
    if sum(entry.file_size for entry in entries) > max_expansion:
        raise LimitExceeded(f"the archive expands to more than {max_expansion} bytes")


_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
KIND = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
"""The start of every Office relationship type."""
_CHUNK = 1 << 16
_MACRO_DOCUMENT = "application/vnd.ms-word.document.macroEnabled.main+xml"


def _prolog_end(text: str) -> int | None:
    """Where the root element starts in ``text``, the start of an XML part; None when the prolog may continue past
    what has been read. Raises ``Unsupported`` at a markup declaration before the root, such as a document type."""
    position = 0
    while True:
        while position < len(text) and text[position] in " \t\r\n\ufeff":
            position += 1
        rest = text[position:]
        if not rest or (len(rest) < 4 and "<!--".startswith(rest)):
            return None
        if rest[0] != "<":
            return position  # Not markup: nothing an XML parser would read as a declaration.
        if rest.startswith(("<?", "<!--")):
            closing = "?>" if rest.startswith("<?") else "-->"
            end = rest.find(closing, 2)
            if end < 0:
                return None
            if position == 0 and rest.startswith("<?xml"):
                _check_encoding(rest[: end + len(closing)])
            position += end + len(closing)
            continue
        if rest.startswith("<!"):
            raise Unsupported("Office XML parts that declare a document type are not processed")
        return position


_ENCODING = re.compile(r"""\bencoding\s*=\s*["']([^"']*)["']""")
_ENCODINGS = frozenset({"utf-8", "utf8", "utf-16", "utf16", "utf-16le", "utf-16be"})
_OTHER_ENCODING = "Office XML parts in encodings other than UTF-8 and UTF-16 are not processed"
_UTF32 = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"<\x00\x00\x00", b"\x00\x00\x00<")


def _check_encoding(declaration: str) -> None:
    """Refuse an XML declaration naming an encoding other than UTF-8 or UTF-16: OOXML allows only those, and a
    parser reading another could see a declaration this scan did not."""
    named = _ENCODING.search(declaration)
    if named is not None and named.group(1).strip().lower() not in _ENCODINGS:
        raise Unsupported(_OTHER_ENCODING)


def _decoder(start: bytes) -> Any:
    if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return codecs.getincrementaldecoder("utf-16")()
    if start.startswith(b"<\x00") or start.startswith(b"\x00<"):
        return codecs.getincrementaldecoder("utf-16-le" if start.startswith(b"<") else "utf-16-be")()
    return codecs.getincrementaldecoder("utf-8-sig")()


def _is_markup(start: bytes) -> bool:
    """Whether a part's first bytes start markup: an image or a macro project does not, and is not scanned.

    A part encoded as UTF-32 is refused here, before it is taken for UTF-16 or for something that is not markup.
    """
    if start.startswith(_UTF32):
        raise Unsupported(_OTHER_ENCODING)
    if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE, b"<\x00", b"\x00<")):
        return True
    return start.removeprefix(codecs.BOM_UTF8).lstrip(b" \t\r\n").startswith(b"<")


def _scan_part(part: IO[bytes], max_part_bytes: int) -> None:
    first = part.read(min(_CHUNK, max_part_bytes + 1))
    if not _is_markup(first):
        return
    decoder = _decoder(first)
    text = ""
    seen = 0
    chunk = first
    while chunk:
        seen += len(chunk)
        try:
            text += decoder.decode(chunk)
        except UnicodeDecodeError as error:
            raise Malformed("an Office XML part is not valid text") from error
        if _prolog_end(text) is not None:
            return
        if seen > max_part_bytes:
            raise LimitExceeded("an Office XML part's prolog is longer than the limit")
        chunk = part.read(min(_CHUNK, max_part_bytes - seen + 1))
    try:
        text += decoder.decode(b"", final=True)
    except UnicodeDecodeError as error:
        raise Malformed("an Office XML part is not valid text") from error
    _prolog_end(text)


def refuse_declarations(body: bytes, *, max_part_bytes: int) -> None:
    """Refuse a package any of whose XML parts declares a document type, reading only each part's prolog.

    Every entry whose content starts as markup is scanned, whatever its name, so a part no library reads is
    refused as well. Raises ``Unsupported`` for a declaration, ``LimitExceeded`` for a prolog longer than
    ``max_part_bytes``, and ``Malformed`` for a part that cannot be read or decoded.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                with archive.open(info) as part:
                    _scan_part(part, max_part_bytes)
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, EOFError) as error:
        raise Malformed("the Office file is not a readable archive") from error


def open_docx(stream: IO[bytes]) -> Any:
    """The python-docx document in ``stream``, a DOCX or a macro-enabled DOCM.

    python-docx refuses a macro-enabled main part by its content type; that part has the same shape, so it is
    read as a document part. The macros themselves are a separate part that is never read.
    """
    from docx.opc.constants import CONTENT_TYPE
    from docx.opc.part import PartFactory
    from docx.package import Package
    from docx.parts.document import DocumentPart

    PartFactory.part_type_for.setdefault(_MACRO_DOCUMENT, DocumentPart)
    part = Package.open(stream).main_document_part
    if not isinstance(part, DocumentPart) or part.content_type not in (CONTENT_TYPE.WML_DOCUMENT_MAIN, _MACRO_DOCUMENT):
        raise ValueError("the package's main part is not a word-processing document")
    return part.document


def parse_part(data: bytes) -> Element:
    try:
        return cast(Element, SafeTree.fromstring(data, forbid_dtd=True))
    except DefusedXmlException as error:
        raise Unsupported("Office XML parts that declare a document type are not processed") from error
    except ParseError as error:
        raise Malformed("an Office XML part is not well-formed XML") from error


class OfficePackage:
    """The parts of an Office package by name, and where their relationships point."""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.archive = archive
        self.names = set(archive.namelist())

    def read(self, name: str) -> bytes:
        try:
            return self.archive.read(name)
        except (KeyError, zipfile.BadZipFile, OSError, ValueError, NotImplementedError) as error:
            raise Malformed("an Office part could not be read") from error

    def relationships(self, part: str) -> list[tuple[str, str, str, bool]]:
        """``part``'s relationships: id, type, resolved target and whether the target is external."""
        directory, name = posixpath.split(part)
        rels = posixpath.join(directory, "_rels", f"{name}.rels")
        if rels not in self.names:
            return []
        found = []
        for item in parse_part(self.read(rels)).iter(f"{_REL}Relationship"):
            target = item.get("Target", "")
            external = item.get("TargetMode") == "External"
            if not external:
                target = posixpath.normpath(
                    target.lstrip("/") if target.startswith("/") else posixpath.join(directory, target)
                )
            found.append((item.get("Id", ""), item.get("Type", ""), target, external))
        return found

    def main(self) -> str:
        for _, kind, target, external in self.relationships(""):
            if kind == KIND + "officeDocument" and not external:
                return target
        raise Malformed("the Office file has no main part")

    def sheets(self) -> list[tuple[str, bool, str]]:
        """Each sheet's name, whether it is hidden, and its part, in workbook order."""
        workbook = self.main()
        targets = {rid: target for rid, _, target, external in self.relationships(workbook) if not external}
        found = []
        for sheet in parse_part(self.read(workbook)).iter(f"{_MAIN}sheet"):
            part = targets.get(sheet.get(_R_ID, ""))
            if part is None or part not in self.names:
                continue
            found.append((sheet.get("name", ""), sheet.get("state", "visible") != "visible", part))
        return found


def _properties(title: object, author: object) -> dict[str, str]:
    found = {"title": title, "author": author}
    return {
        name: text[:METADATA_CHARS]
        for name, value in found.items()
        if (text := clean(value if isinstance(value, str) else None))
    }


_INERT_NAMES = ("macros", "ole_objects", "activex", "external_links", "data_connections", "embedded_fonts")


def inert_content(body: bytes) -> dict[str, int]:
    """Counts of what an Office file holds that is never run, opened or followed: macro projects, embedded
    objects, ActiveX controls, links to external files or data, data connections and embedded fonts.

    Counted from the package's entry names and relationships; none of them is read.
    """
    counts = dict.fromkeys(_INERT_NAMES, 0)
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        package = OfficePackage(archive)
        for name in sorted(package.names):
            lowered = name.lower()
            if lowered.endswith("vbaproject.bin"):
                counts["macros"] += 1
            elif "/embeddings/" in lowered:
                counts["ole_objects"] += 1
            elif "/activex/" in lowered and lowered.endswith(".xml") and "/_rels/" not in lowered:
                counts["activex"] += 1
            elif lowered.endswith("connections.xml"):
                counts["data_connections"] += 1
            elif "/fonts/" in lowered and lowered.endswith((".odttf", ".fntdata", ".ttf")):
                counts["embedded_fonts"] += 1
            if lowered.endswith(".rels"):
                for item in parse_part(package.read(name)).iter(f"{_REL}Relationship"):
                    kind = item.get("Type", "")
                    if item.get("TargetMode") == "External" and not kind.endswith(("/hyperlink", "/image")):
                        counts["external_links"] += 1
    return counts


def _within(found: dict[str, object], max_items: int) -> tuple[dict[str, object], bool]:
    """``found`` with its listings sanitized and cut to ``max_items``, and whether any was cut."""
    from grenslan.extraction.protocol import CELL_RANGE, SHEET_NAME_CHARS

    cut = bool(found.pop("listing_truncated", False))
    for key in ("sections", "sheets", "named_ranges", "tables", "slides"):
        items = found.get(key)
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            sheet = item.get("sheet", item.get("name") if key == "sheets" else "")
            if not isinstance(sheet, str) or (key == "sheets" and not sheet):
                continue
            if len(sheet) > SHEET_NAME_CHARS:
                cut = True  # a sheet the listing cannot name is left out, and the listing says so
                continue
            if key == "sheets" and not CELL_RANGE.match(str(item.get("dimension", "A1"))):
                item = {name: value for name, value in item.items() if name != "dimension"}
            if key in ("named_ranges", "tables") and not CELL_RANGE.match(str(item.get("cells", ""))):
                continue
            kept.append(item)
        cut = cut or len(kept) > max_items
        found[key] = kept[:max_items]
    return found, cut


def inspect_office(body: bytes, format: OfficeFormat, max_items: int = 1000) -> dict[str, object]:
    """The facts of an inspection reply for an Office file already checked by ``check_archive`` and
    ``refuse_declarations``: its properties and counts, its structure, and the inert content it holds."""
    from grenslan.extraction.office_docx import docx_outline
    from grenslan.extraction.office_pptx import pptx_facts
    from grenslan.extraction.office_xlsx import workbook_facts

    stream = io.BytesIO(body)
    counts: dict[str, int] = {}
    try:
        if format == "docx":
            # The package, not docx.Document: Document refuses a macro-enabled main part, and inspection needs
            # only the core properties.
            from docx.opc.package import OpcPackage  # only DOCX requests pay for importing python-docx

            properties = OpcPackage.open(stream).core_properties
            found = docx_outline(body, max_items)
        elif format == "xlsx":
            import openpyxl  # only XLSX requests pay for importing openpyxl

            workbook = openpyxl.load_workbook(stream, read_only=True, keep_links=False, data_only=False)
            try:
                counts["sheets"] = len(workbook.sheetnames)
                properties = workbook.properties
            finally:
                workbook.close()
            found = workbook_facts(body, max_items)
        else:
            import pptx  # only PPTX requests pay for importing python-pptx

            presentation = pptx.Presentation(stream)
            counts["slides"] = len(presentation.slides)
            properties = presentation.core_properties
            found = pptx_facts(body, max_items)
    except (KeyError, ValueError, zipfile.BadZipFile, OSError, etree.XMLSyntaxError) as error:
        raise Malformed(f"the {format.upper()} file's structure could not be read") from error
    metadata = _properties(
        getattr(properties, "title", None), getattr(properties, "creator", None) or getattr(properties, "author", None)
    )
    office, cut = _within(found, max_items)
    office["inert"] = inert_content(body)
    facts: dict[str, object] = {
        "format": format,
        "metadata": metadata,
        "counts": counts,
        "image": None,
        "encrypted": False,
        "repaired": False,
        "office": office,
    }
    if cut:
        facts["listing_truncated"] = True
    return facts
