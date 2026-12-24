"""The parser worker's own request handling, run in this process in place of a confined worker."""

from __future__ import annotations

from typing import Any

from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import parse_frame


async def in_process(media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
    """Answer a ``run_extraction`` call with the worker's own code, for tests that need real parsing."""
    limits = kwargs["limits"]
    header: dict[str, Any] = {
        **(kwargs.get("fields") or {}),
        "operation": kwargs.get("operation", "parse"),
        "media_type": media_type,
        "max_items": limits.items,
        "max_recursion": limits.recursion,
        "max_output": limits.output_bytes,
        "max_pixels": limits.pixels,
        "max_expansion": limits.expansion_bytes,
    }
    if format is not None:
        header["format"] = format
    if kwargs.get("pages") is not None:
        header["pages"] = list(kwargs["pages"])
    if kwargs.get("method") is not None:
        header["method"] = kwargs["method"]
    reply, attachments = handle(header, body)
    return parse_frame(encode_reply(reply, attachments), max_items=limits.items)
