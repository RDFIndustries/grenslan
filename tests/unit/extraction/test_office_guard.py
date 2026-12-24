"""The Office package guard: any XML part that declares a document type refuses the whole file, before parsing."""

from __future__ import annotations

import pytest
from binary_fixtures import docx_file, patch_zip, pptx_file, with_doctype, xlsx_file

from grenslan.extraction.document import Malformed, Unsupported
from grenslan.extraction.office import refuse_declarations

_BOUND = 1 << 20


@pytest.mark.parametrize(
    "part", ["word/document.xml", "customXml/item1.xml", "docProps/custom.xml", "[Content_Types].xml", "_rels/.rels"]
)
def test_a_doctype_in_any_part_refuses_the_file(part: str) -> None:
    with pytest.raises(Unsupported, match="document type"):
        refuse_declarations(with_doctype(docx_file(), part), max_part_bytes=_BOUND)


def test_a_doctype_after_a_long_comment_is_found() -> None:
    package = patch_zip(
        docx_file(),
        {
            "word/styles.xml": lambda data: (
                b"<!--" + b"x" * 200_000 + b"-->" + b"<!DOCTYPE s>" + data[data.index(b"?>") + 2 :]
            )
        },
        {},
    )
    with pytest.raises(Unsupported):
        refuse_declarations(package, max_part_bytes=_BOUND)


def test_a_utf16_part_is_scanned() -> None:
    text = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x><x/>'
    package = patch_zip(docx_file(), {}, {"customXml/item9.xml": "﻿".encode("utf-16-le") + text.encode("utf-16-le")})
    with pytest.raises(Unsupported):
        refuse_declarations(package, max_part_bytes=_BOUND)


def test_a_prolog_longer_than_the_part_bound_is_a_limit() -> None:
    from grenslan.extraction.document import LimitExceeded

    package = patch_zip(docx_file(), {}, {"customXml/item9.xml": b"<!--" + b"x" * 5000 + b"--><x/>"})
    with pytest.raises(LimitExceeded):
        refuse_declarations(package, max_part_bytes=1000)


def test_an_undecodable_prolog_is_malformed() -> None:
    package = patch_zip(docx_file(), {}, {"customXml/item9.xml": b"<?xml version='1.0'?>\xff\xfe\xfd<x/>"})
    with pytest.raises(Malformed):
        refuse_declarations(package, max_part_bytes=_BOUND)


@pytest.mark.parametrize("make", [docx_file, xlsx_file, pptx_file])
def test_a_plain_package_passes_the_guard(make: object) -> None:
    refuse_declarations(make(), max_part_bytes=_BOUND)  # type: ignore[operator]


_DECLARING = '<!DOCTYPE r [<!ENTITY a "AAAA">]><r>&a;</r>'


@pytest.mark.parametrize(
    "encoded",
    [
        b"\xff\xfe\x00\x00" + _DECLARING.encode("utf-32-le"),
        b"\x00\x00\xfe\xff" + _DECLARING.encode("utf-32-be"),
        _DECLARING.encode("utf-32-le"),
        _DECLARING.encode("utf-32-be"),
    ],
)
@pytest.mark.parametrize("part", ["customXml/item1.xml", "word/document.xml"])
def test_a_utf32_part_is_refused(encoded: bytes, part: str) -> None:
    package = patch_zip(docx_file(), {part: lambda _: encoded}, {}) if part == "word/document.xml" else None
    package = package or patch_zip(docx_file(), {}, {part: encoded})
    with pytest.raises(Unsupported, match="UTF-8 and UTF-16"):
        refuse_declarations(package, max_part_bytes=_BOUND)


@pytest.mark.parametrize("encoding", ["ISO-8859-1", "UTF-32", "EBCDIC-US", "windows-1252"])
def test_a_part_declaring_another_encoding_is_refused(encoding: str) -> None:
    text = f'<?xml version="1.0" encoding="{encoding}"?><x/>'.encode("ascii")
    package = patch_zip(docx_file(), {}, {"customXml/item9.xml": text})
    with pytest.raises(Unsupported, match="UTF-8 and UTF-16"):
        refuse_declarations(package, max_part_bytes=_BOUND)


@pytest.mark.parametrize("encoding", ["UTF-8", "utf-8", "UTF-16", "utf-16"])
def test_utf8_and_utf16_declarations_are_accepted(encoding: str) -> None:
    text = f'<?xml version="1.0" encoding="{encoding}"?><x/>'
    data = text.encode("utf-16") if encoding.lower() == "utf-16" else text.encode("ascii")
    refuse_declarations(patch_zip(docx_file(), {}, {"customXml/item9.xml": data}), max_part_bytes=_BOUND)
