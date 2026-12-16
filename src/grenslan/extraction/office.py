"""DOCX, XLSX and PPTX inspection in the parser worker: core properties and sheet or slide counts (PC-045).

The archive is checked before any library opens it: at most ``max_entries``
entries, and at most ``max_expansion`` bytes uncompressed in all. Workbooks
are opened read-only without their external links and without evaluating
anything, so a link or formula is never followed. Macros are never run; the
libraries do not run them.
"""

from __future__ import annotations

import io
import zipfile

from lxml import etree

from grenslan.extraction.document import LimitExceeded, Malformed, clean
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
