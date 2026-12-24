"""Text of an acquired page, read from its markup without running it (TC-013, TC-018).

``web_open`` returns no text from a direct HTTP original. Traversal and search retrieval read such a page's
text themselves, from the bytes the page session kept, with the static page reader.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping, Sequence
from typing import Any

import anyio

from grenslan.retrieval.page_reader import PageReading, is_readable, read_page
from grenslan.service.web_open import PageSession

STATIC_TEXT: Mapping[str, str] = {"method": "static_markup_text", "kind": "deterministic"}


async def read_static(
    pages: PageSession, item: Mapping[str, Any], *, read_bytes: int, max_links: int
) -> PageReading | None:
    """What the page ``item`` answered shows, read from at most ``read_bytes`` of it; None without an HTML page."""
    read = await pages.page_bytes(item, read_bytes)
    if read is None or not is_readable(read[1]):
        return None
    data, _, cut = read
    capture = item.get("retrieval", {}).get("capture", {})
    page_url = str(capture.get("final_url") or item["requested_url"])
    # Reading a large page takes a while; it runs off the event loop so other calls are not held up.
    return await anyio.to_thread.run_sync(
        functools.partial(read_page, data, page_url=page_url, cut=cut, max_links=max_links)
    )


def static_content(text: str) -> list[dict[str, Any]]:
    """The ``content`` of a page whose whole text was read from its markup."""
    return [{"text": text, "locator": {"type": "whole"}, "processing": dict(STATIC_TEXT)}]


def share_bytes(texts: Sequence[str], budget: int) -> list[str]:
    """Each text cut to its even share of ``budget`` bytes, as ``shares`` divides it, on a character boundary.

    Text is measured as the output limit counts it: UTF-8 bytes of its JSON string, escapes included. Text in a
    script of wide characters fits as well as ASCII does, and text full of quotes, backslashes or control
    characters is cut to its share instead of overrunning it.
    """
    sizes = [_escaped_size(text) for text in texts]
    return [
        text if share >= size else _escaped_prefix(text, share)
        for text, size, share in zip(texts, sizes, shares(sizes, budget), strict=True)
    ]


def _escaped_size(text: str) -> int:
    """The UTF-8 bytes of ``text`` as the body of a JSON string, without its quotes."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def _escaped_prefix(text: str, size: int) -> str:
    """The longest prefix of ``text`` whose escaped size is at most ``size``."""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _escaped_size(text[:middle]) <= size:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def shares(lengths: Sequence[int], budget: int) -> list[int]:
    """Each length's share of ``budget``, divided evenly: a length below its share keeps all of it, and what it
    leaves is divided among the longer ones (water-filling)."""
    out = [0] * len(lengths)
    remaining = max(0, budget)
    waiting = sorted(range(len(lengths)), key=lambda index: lengths[index])
    while waiting:
        fair = remaining // len(waiting)
        shortest = waiting[0]
        if lengths[shortest] <= fair:
            out[shortest] = lengths[shortest]
            remaining -= lengths[shortest]
            waiting.pop(0)
            continue
        for index in waiting:
            out[index] = fair
        break
    return out
