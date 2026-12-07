"""What a downloaded file is published under: a safe display name and a plain media type.

Both come from the remote server or the page, so they are untrusted. Neither is
used to choose a path: a file is stored under an identifier of the core's own.
"""

from __future__ import annotations

import re

__all__ = ["DEFAULT_MEDIA_TYPE", "MAX_FILENAME_BYTES", "clean_filename", "download_media_type"]

DEFAULT_MEDIA_TYPE = "application/octet-stream"
MAX_FILENAME_BYTES = 255
_MAX_EXTENSION = 16
_MEDIA_TYPE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean_filename(name: str | None) -> str | None:
    """The last path component of ``name`` without control characters, in at most 255 UTF-8 bytes; else None.

    A name cut to fit keeps its extension when the extension, dot included, is
    16 characters or fewer.
    """
    if not name:
        return None
    last = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _CONTROL.sub("", last).strip()
    if cleaned in ("", ".", ".."):
        return None
    if len(cleaned.encode()) <= MAX_FILENAME_BYTES:
        return cleaned
    dot = cleaned.rfind(".")
    extension = cleaned[dot:] if dot > 0 else ""
    if len(extension) > _MAX_EXTENSION:
        extension = ""
    room = MAX_FILENAME_BYTES - len(extension.encode())
    stem = cleaned[: len(cleaned) - len(extension)].encode()[:room].decode("utf-8", errors="ignore")
    return stem + extension


def download_media_type(content_type: str | None) -> str:
    """The media type of a Content-Type value, lower-cased and without parameters; octet-stream when it is not one."""
    if not content_type:
        return DEFAULT_MEDIA_TYPE
    essence = content_type.split(";", 1)[0].strip().lower()
    return essence if _MEDIA_TYPE.fullmatch(essence) else DEFAULT_MEDIA_TYPE
