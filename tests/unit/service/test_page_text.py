"""Static page text shared by traversal and search retrieval."""

from __future__ import annotations

import json
import secrets
from pathlib import Path

from test_web_open_handler import RENDERER, STATIC_URL, Page, rig

from grenslan.service.dispatch import Invocation
from grenslan.service.page_text import STATIC_TEXT, read_static, share_bytes, static_content


def opening(**arguments: object) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool="web_open",
        arguments={"url": STATIC_URL, **arguments},
        context=RENDERER,
        principal="principal-a",
    )


async def test_read_static_returns_none_for_a_pdf_item(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page(body=b"%PDF-1.7 not a page", media_type="application/pdf")
        async with r.handler.open_pages(opening(representation="original")) as pages:
            item = await pages.open(0, STATIC_URL)
            assert await read_static(pages, item, read_bytes=100_000, max_links=10) is None


async def test_read_static_reads_an_html_item(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page(body=b"<html><body><main><p>Torque specs.</p></main></body></html>")
        async with r.handler.open_pages(opening(representation="original")) as pages:
            item = await pages.open(0, STATIC_URL)
            reading = await read_static(pages, item, read_bytes=100_000, max_links=10)
    assert reading is not None
    assert reading.text == "Torque specs."


def test_static_content_carries_the_deterministic_processing() -> None:
    assert static_content("Torque specs.") == [
        {"text": "Torque specs.", "locator": {"type": "whole"}, "processing": dict(STATIC_TEXT)}
    ]
    assert STATIC_TEXT == {"method": "static_markup_text", "kind": "deterministic"}


def escaped(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def test_text_full_of_escapes_is_cut_to_its_share_as_the_output_limit_counts_it() -> None:
    """Quotes, backslashes and control characters take more bytes in the answer than in the text."""
    texts = ['"\\\x01' * 200, "plain text " * 50]
    shown = share_bytes(texts, 600)
    assert sum(escaped(text) for text in shown) <= 600
    assert all(text and source.startswith(text) for text, source in zip(shown, texts, strict=True))


def test_wide_characters_and_short_texts_keep_their_shares() -> None:
    texts = ["短" * 100, "ok"]
    shown = share_bytes(texts, 102)
    assert shown[1] == "ok"
    assert shown[0] == "短" * 33
