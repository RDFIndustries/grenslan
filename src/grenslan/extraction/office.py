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
import zipfile
from typing import IO, Any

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
            position += end + len(closing)
            continue
        if rest.startswith("<!"):
            raise Unsupported("Office XML parts that declare a document type are not processed")
        return position


def _decoder(start: bytes) -> Any:
    if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return codecs.getincrementaldecoder("utf-16")()
    if start.startswith(b"<\x00") or start.startswith(b"\x00<"):
        return codecs.getincrementaldecoder("utf-16-le" if start.startswith(b"<") else "utf-16-be")()
    return codecs.getincrementaldecoder("utf-8-sig")()


def _is_markup(start: bytes) -> bool:
    """Whether a part's first bytes start markup: an image or a macro project does not, and is not scanned."""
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


def _properties(title: object, author: object) -> dict[str, str]:
    found = {"title": title, "author": author}
    return {
        name: text[:METADATA_CHARS]
        for name, value in found.items()
        if (text := clean(value if isinstance(value, str) else None))
    }


def inspect_office(body: bytes, format: OfficeFormat) -> dict[str, object]:
    """The facts of an inspection reply for an Office file already checked by ``check_archive``."""
    stream = io.BytesIO(body)
    counts: dict[str, int] = {}
    try:
        if format == "docx":
            # The package, not docx.Document: Document refuses a macro-enabled main part, and inspection needs
            # only the core properties.
            from docx.opc.package import OpcPackage  # only DOCX requests pay for importing python-docx

            properties = OpcPackage.open(stream).core_properties
        elif format == "xlsx":
            import openpyxl  # only XLSX requests pay for importing openpyxl

            workbook = openpyxl.load_workbook(stream, read_only=True, keep_links=False, data_only=False)
            try:
                counts["sheets"] = len(workbook.sheetnames)
                properties = workbook.properties
            finally:
                workbook.close()
        else:
            import pptx  # only PPTX requests pay for importing python-pptx

            presentation = pptx.Presentation(stream)
            counts["slides"] = len(presentation.slides)
            properties = presentation.core_properties
    except (KeyError, ValueError, zipfile.BadZipFile, OSError, etree.XMLSyntaxError) as error:
        raise Malformed(f"the {format.upper()} file's structure could not be read") from error
    metadata = _properties(
        getattr(properties, "title", None), getattr(properties, "creator", None) or getattr(properties, "author", None)
    )
    return {
        "format": format,
        "metadata": metadata,
        "counts": counts,
        "image": None,
        "encrypted": False,
        "repaired": False,
    }
