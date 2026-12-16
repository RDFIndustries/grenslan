"""PDF inspection in the parser worker with PyMuPDF: page count and the document's own metadata (PC-043).

Opening reads the cross-reference table and page tree, not page content. A
PDF that needs a password is ``Unsupported``: Grenslan has none to give. One
that MuPDF cannot open, that has no pages, or whose page tree names a page
that is not there is ``Malformed``. MuPDF repairs some damaged files as it
opens them; the reply says so, and what it reports for those is what it
could recover.
"""

from __future__ import annotations

from typing import Any

from grenslan.extraction.document import LimitExceeded, Malformed, Unsupported, clean
from grenslan.extraction.protocol import METADATA_CHARS


def _text(value: object) -> str | None:
    text = clean(value if isinstance(value, str) else None)[:METADATA_CHARS]
    return text or None


def _language(document: Any) -> str | None:
    kind, value = document.xref_get_key(document.pdf_catalog(), "Lang")
    if kind != "string":
        return None
    return _text(value)


def _pages(document: Any) -> int:
    """The page count, after finding every page in the page tree: MuPDF takes the count from the tree's root."""
    pages = int(document.page_count)
    if pages < 1:
        raise Malformed("the PDF has no pages")
    for number in range(pages):
        document.page_xref(number)
    return pages


def inspect_pdf(body: bytes) -> dict[str, object]:
    """The facts of an inspection reply for a PDF; raises ``LimitExceeded``, ``Malformed`` or ``Unsupported``."""
    import pymupdf  # only PDF requests pay for importing MuPDF
    from pymupdf import mupdf

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        document = pymupdf.open(stream=body, filetype="pdf")
    except (pymupdf.FileDataError, mupdf.FzErrorBase, RuntimeError, ValueError) as error:
        raise Malformed("the content is not a PDF that can be opened") from error
    with document:
        if document.needs_pass:
            raise Unsupported("the PDF is encrypted and needs a password")
        try:
            pages = _pages(document)
            source = document.metadata or {}
            language = _language(document)
            repaired = bool(document.is_repaired)
        except (mupdf.FzErrorLimit, mupdf.FzErrorSystem) as error:
            raise LimitExceeded("the PDF needs more memory or nesting than the limits allow") from error
        except (mupdf.FzErrorBase, RuntimeError, ValueError, IndexError) as error:
            raise Malformed("the PDF's page tree or metadata could not be read") from error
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
            "repaired": repaired,
        }
