"""Which Office format a ZIP holds, from its ``[Content_Types].xml``, within bounds (PC-041).

A DOCX, XLSX or PPTX file is a ZIP whose content types name the package's
main part. The central directory is read first and refused past
``max_entries`` before any entry is read; only ``[Content_Types].xml`` is
then read, refused past ``max_part_bytes``, and parsed with defusedxml so
that no DTD, entity or external reference is processed. Any other ZIP, or one
that cannot be read, is not an Office file.
"""

from __future__ import annotations

import io
import zipfile
from typing import Literal

import defusedxml.ElementTree as SafeTree
from defusedxml import DefusedXmlException

from grenslan.extraction.document import LimitExceeded

type OfficeFormat = Literal["docx", "xlsx", "pptx"]

CONTENT_TYPES = "[Content_Types].xml"
_NAMESPACE = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_MAIN_TYPES: dict[str, OfficeFormat] = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml": "docx",
    "application/vnd.ms-word.document.macroEnabled.main+xml": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml": "xlsx",
    "application/vnd.ms-excel.sheet.macroEnabled.main+xml": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml": "pptx",
    "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml": "pptx",
}


def office_format(body: bytes, *, max_entries: int, max_part_bytes: int) -> OfficeFormat | None:
    """The Office format of ``body``, or None; raises ``LimitExceeded`` past either bound."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(body))
    except zipfile.BadZipFile, OSError, ValueError:
        return None
    with archive:
        entries = archive.infolist()
        if len(entries) > max_entries:
            raise LimitExceeded(f"the archive has more than {max_entries} entries")
        info = next((entry for entry in entries if entry.filename == CONTENT_TYPES), None)
        if info is None:
            return None
        if info.file_size > max_part_bytes:
            raise LimitExceeded("the archive's content types are larger than the limit")
        try:
            with archive.open(info) as part:
                data = part.read(max_part_bytes + 1)
        except zipfile.BadZipFile, OSError, ValueError, NotImplementedError:
            return None
    if len(data) > max_part_bytes:
        raise LimitExceeded("the archive's content types are larger than the limit")
    try:
        root = SafeTree.fromstring(data, forbid_dtd=True)
    except SafeTree.ParseError, DefusedXmlException:
        return None
    for override in root.iter(f"{_NAMESPACE}Override"):
        found = _MAIN_TYPES.get(override.get("ContentType", ""))
        if found is not None:
            return found
    return None
