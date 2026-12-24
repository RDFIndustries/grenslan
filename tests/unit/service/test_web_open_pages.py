"""Page sessions: web_open's per-page acquisition shared with traversal (TC-018 Pages)."""

from __future__ import annotations

import secrets
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from test_web_open_handler import RENDERED, RENDERER, SHELL, SHELL_URL, STATIC, STATIC_URL, Page, items, rig

from grenslan.service.artifacts import Delivery
from grenslan.service.dispatch import Invocation


def traversal(**arguments: Any) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool="web_traverse",
        arguments={"url": STATIC_URL, "max_depth": 1, "max_pages": 5, **arguments},
        context=RENDERER,
        principal="principal-a",
    )


def artifact_ids(item: dict[str, Any]) -> list[str]:
    return [artifact["artifact_id"] for artifact in item["retrieval"]["artifacts"]]


async def test_page_session_open_matches_a_single_web_open_item(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page()
        async with r.handler.open_pages(traversal(representation="original")) as pages:
            item = await pages.open(0, STATIC_URL)
        pages.settle([item])
        assert item["status"] == "completed"
        assert item["retrieval"]["capture"]["method"] == "http"
        # The page session kept its answer exactly as web_open would: the same request is answered from it.
        again = items(await r.open(url=STATIC_URL))[0]
        assert again["retrieval"]["capture"]["cache_status"] == "hit"
        assert r.site.requested == [STATIC_URL]


async def test_page_bytes_returns_original_bytes_without_shortening_life(tmp_path: Path) -> None:
    async with rig(tmp_path, retain_after_delivery=1.0) as r:
        r.site.pages[STATIC_URL] = Page()
        async with r.handler.open_pages(traversal(representation="original"), text_chars=1000) as pages:
            item = await pages.open(0, STATIC_URL)
            artifact_id = artifact_ids(item)[0]
            before = r.artifacts.store._live[artifact_id].expires_at
            read = await pages.page_bytes(item, 1_000_000)
        assert read == (STATIC, "text/html", False)
        assert r.artifacts.store._live[artifact_id].expires_at == before


async def test_page_bytes_cuts_at_limit(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page()
        async with r.handler.open_pages(traversal(representation="original"), text_chars=1000) as pages:
            item = await pages.open(0, STATIC_URL)
            read = await pages.page_bytes(item, 10)
        assert read == (STATIC[:10], "text/html", True)


async def test_page_bytes_prefers_page_dom_over_frame_dom(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[SHELL_URL] = Page(body=SHELL)
        r.browser.frames = [("https://frames.example/f", b"<html><body>frame</body></html>", "frame")]
        async with r.handler.open_pages(traversal(url=SHELL_URL), text_chars=1000) as pages:
            item = await pages.open(0, SHELL_URL)
            assert item["retrieval"]["capture"]["method"] == "browser"
            read = await pages.page_bytes(item, 1_000_000)
        assert read is not None
        assert read[0] == RENDERED
        assert read[2] is False


async def test_page_bytes_is_none_for_a_failed_item(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page(body=None, outcome="failed", issues=())
        async with r.handler.open_pages(traversal(representation="original"), text_chars=1000) as pages:
            item = await pages.open(0, STATIC_URL)
            assert await pages.page_bytes(item, 100) is None


async def test_fetch_plain_publishes_nothing_and_charges_budget(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        robots = "https://example.org/robots.txt"
        r.site.pages[robots] = Page(body=b"User-agent: *\nDisallow: /x\n", media_type="text/plain")
        async with r.handler.open_pages(traversal(), text_chars=1000) as pages:
            before = pages.budget.remaining_download
            answer = await pages.fetch_plain(robots)
            spent = before - pages.budget.remaining_download
        assert answer == (200, b"User-agent: *\nDisallow: /x\n")
        assert r.published() == 0
        assert spent == len(b"User-agent: *\nDisallow: /x\n")


async def test_fetch_plain_reports_an_unanswered_fetch_as_none(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        robots = "https://example.org/robots.txt"
        r.site.pages[robots] = Page(body=None, outcome="failed", status=0)
        async with r.handler.open_pages(traversal(), text_chars=1000) as pages:
            assert await pages.fetch_plain(robots) is None


async def test_text_by_caller_pages_have_no_text_issue_and_are_kept_apart(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        r.site.pages[STATIC_URL] = Page()
        async with r.handler.open_pages(
            traversal(representation="text"), text_chars=16_000, text_by_caller=True
        ) as pages:
            item = await pages.open(0, STATIC_URL)
        pages.settle([item])
        assert item["status"] == "completed"
        assert item["issues"] == []
        # web_open's own text request is not answered from the traversal's entry, nor the other way round.
        own = items(await r.open(url=STATIC_URL, representation="text"))[0]
        assert own["retrieval"]["capture"]["cache_status"] == "live"
        assert [issue["code"] for issue in own["issues"]] == ["unsupported_capability"]
        assert r.site.requested == [STATIC_URL, STATIC_URL]


async def test_page_bytes_closes_its_stream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[bool] = []
    real = Delivery.chunks

    async def recorded(self: Delivery, size: int = 65536) -> AsyncGenerator[bytes]:
        try:
            async for piece in real(self, 8):
                yield piece
        finally:
            closed.append(True)

    monkeypatch.setattr(Delivery, "chunks", recorded)
    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page()
        async with r.handler.open_pages(traversal(representation="original"), text_chars=1000) as pages:
            item = await pages.open(0, STATIC_URL)
            read = await pages.page_bytes(item, 16)
            assert read is not None
            assert read[2] is True
            assert closed == [True]
