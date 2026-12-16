"""Direct uploads: the label a caller gives a file, and the text format its extension may name (TC-033).

The label is the ``Grenslan-File-Name`` header's value, kept only as a plain
name to show the caller: control and format characters (bidirectional
overrides and isolates among them) are removed, only the text after the last
``/`` or ``\\`` is kept, surrounding whitespace is dropped and at most 255
characters remain. It is never used as a path.

Plain text, Markdown, CSV and TSV cannot be told apart by content, so the
label's extension chooses among them: ``.md`` and ``.markdown`` are Markdown,
``.csv`` is CSV, ``.tsv`` and ``.tab`` are TSV, and anything else is plain
text. It never overrides what the content is: an HTML body named ``.csv`` is
HTML.
"""

from __future__ import annotations

import unicodedata

MAX_LABEL_CHARS = 255
TEXT_MEDIA_TYPE = "text/plain"
_BY_EXTENSION = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".tab": "text/tab-separated-values",
}


def sanitize_label(raw: str) -> str | None:
    """``raw`` as a plain name to show, or None when nothing nameable is left."""
    visible = "".join(character for character in raw if unicodedata.category(character) not in ("Cc", "Cf"))
    name = visible.replace("\\", "/").rsplit("/", 1)[-1].strip()[:MAX_LABEL_CHARS].strip()
    if name in ("", ".", ".."):
        return None
    return name


def declared_media_type(label: str | None) -> tuple[str, bool]:
    """The text media type the label's extension names, and whether it named one; plain text otherwise."""
    if label is not None and "." in label:
        chosen = _BY_EXTENSION.get("." + label.rsplit(".", 1)[1].lower())
        if chosen is not None:
            return chosen, True
    return TEXT_MEDIA_TYPE, False
