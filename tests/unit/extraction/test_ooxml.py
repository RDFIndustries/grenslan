"""Office formats told apart by a ZIP's content types, within entry and size bounds (PC-041, gate D-G02)."""

from __future__ import annotations

import io
import zipfile

import pytest

from grenslan.extraction.document import LimitExceeded
from grenslan.extraction.ooxml import office_format

pytestmark = pytest.mark.gate("D-G02")

_MAIN = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
}
_PART = {"docx": "/word/document.xml", "xlsx": "/xl/workbook.xml", "pptx": "/ppt/presentation.xml"}


def _content_types(override: str | None) -> bytes:
    overrides = f'<Override PartName="/part.xml" ContentType="{override}"/>' if override else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f"{overrides}</Types>"
    ).encode()


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _office(kind: str) -> bytes:
    types = _content_types(_MAIN[kind]).replace(b"/part.xml", _PART[kind].encode())
    return _zip({"[Content_Types].xml": types, _PART[kind].lstrip("/"): b"<x/>"})


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx"])
def test_office_formats_by_content_types(kind: str) -> None:
    assert office_format(_office(kind), max_entries=100, max_part_bytes=65536) == kind


def test_other_zip_is_none() -> None:
    assert office_format(_zip({"readme.txt": b"hello"}), max_entries=100, max_part_bytes=65536) is None
    plain_types = _zip({"[Content_Types].xml": _content_types(None)})
    assert office_format(plain_types, max_entries=100, max_part_bytes=65536) is None


def test_not_a_zip_is_none() -> None:
    assert office_format(b"PK\x03\x04 truncated", max_entries=100, max_part_bytes=65536) is None


def test_too_many_entries_is_a_limit() -> None:
    entries = {f"f{index}.xml": b"<x/>" for index in range(10)}
    entries["[Content_Types].xml"] = _content_types(_MAIN["docx"])
    with pytest.raises(LimitExceeded):
        office_format(_zip(entries), max_entries=10, max_part_bytes=65536)


def test_huge_content_types_is_a_limit() -> None:
    padded = _content_types(_MAIN["docx"]).replace(b"<Types", b"<!--" + b" " * 70000 + b"--><Types")
    with pytest.raises(LimitExceeded):
        office_format(_zip({"[Content_Types].xml": padded}), max_entries=100, max_part_bytes=65536)


def test_content_types_with_a_dtd_is_none() -> None:
    types = _content_types(_MAIN["docx"]).replace(b"<Types", b'<!DOCTYPE Types [<!ENTITY a "aaaa">]><Types', 1)
    assert office_format(_zip({"[Content_Types].xml": types}), max_entries=100, max_part_bytes=65536) is None
