"""PDF inspection in the parser worker with PyMuPDF: page count and the document's own metadata (PC-043).

Opening reads the cross-reference table and page tree, not page content. A
PDF that needs a password is ``Unsupported``: Grenslan has none to give. One
that MuPDF cannot open is ``Malformed``. MuPDF repairs some damaged files as
it opens them; what it reports for those is what it could recover.
"""

from __future__ import annotations

from typing import Any

from grenslan.extraction.document import Malformed, Unsupported, clean
from grenslan.extraction.protocol import METADATA_CHARS


def _text(value: object) -> str | None:
    text = clean(value if isinstance(value, str) else None)[:METADATA_CHARS]
    return text or None


def _language(document: Any) -> str | None:
    kind, value = document.xref_get_key(document.pdf_catalog(), "Lang")
    if kind != "string":
        return None
    return _text(value)


def inspect_pdf(body: bytes) -> dict[str, object]:
    """The facts of an inspection reply for a PDF; raises ``Malformed`` or ``Unsupported``."""
    import pymupdf  # only PDF requests pay for importing MuPDF

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        document = pymupdf.open(stream=body, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError, ValueError) as error:
        raise Malformed("the content is not a PDF that can be opened") from error
    with document:
        if document.needs_pass:
            raise Unsupported("the PDF is encrypted and needs a password")
        try:
            pages = document.page_count
            source = document.metadata or {}
            language = _language(document)
        except (RuntimeError, ValueError) as error:
            raise Malformed("the PDF's structure could not be read") from error
        metadata = {
            name: text
            for name, text in (
                ("title", _text(source.get("title"))),
                ("author", _text(source.get("author"))),
                ("language", language),
            )
            if text
        }
        return {
            "format": "pdf",
            "metadata": metadata,
            "counts": {"pages": pages},
            "image": None,
            "encrypted": bool(document.is_encrypted),
        }
