"""``web_links``: a capture's links, resolved against where it was served, filtered and bounded (TC-017)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, make_harness
from inspect_support import Worker, call, codes, inspection, original

from grenslan.contracts.envelope import Status
from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import Block, DocLink, Document
from grenslan.service.web_inspect import WebLinksHandler, resolve_link

PAGE_URL = "https://example.test/page"  # the final URL artifact_support's captures record


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker()

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", confined)
    monkeypatch.setattr(native_text, "run_extraction", fake)
    return fake


def linked(*links: tuple[str, str], listing_truncated: bool = False) -> Document:
    blocks = tuple(Block("paragraph", f"paragraph {index}") for index in range(1, len(links) + 1))
    return Document(
        "html",
        {},
        blocks,
        tuple(DocLink(url, text, index) for index, (url, text) in enumerate(links, 1)),
        (),
        (),
        False,
        listing_truncated,
    )


@pytest.mark.parametrize(
    ("written", "resolved", "relation"),
    [
        ("/rivers", "https://example.test/rivers", "internal"),
        ("lakes?x=1#top", "https://example.test/lakes?x=1#top", "internal"),
        ("?q=2", "https://example.test/page?q=2", "internal"),
        ("#part", "https://example.test/page#part", "internal"),
        ("//cdn.example.test/a.js", "https://cdn.example.test/a.js", "external"),
        ("https://EXAMPLE.test:443/x", "https://EXAMPLE.test:443/x", "internal"),
        ("http://example.test/x", "http://example.test/x", "internal"),
        ("https://other.test/sea.pdf", "https://other.test/sea.pdf", "external"),
        ("https://bücher.test/", "https://xn--bcher-kva.test/", "external"),
        ("/wiki/Zürich", "https://example.test/wiki/Z%C3%BCrich", "internal"),
        ("/a|b/{c}/[d]", "https://example.test/a%7Cb/%7Bc%7D/%5Bd%5D", "internal"),
        ('/x%zz?q="v"', "https://example.test/x%25zz?q=%22v%22", "internal"),
        ("mailto:someone@example.test", None, "unknown"),
        ("javascript:void(0)", None, "unknown"),
        ("https://exa mple.test/", None, "unknown"),
        ("https://[::1/", None, "unknown"),
        ("https:", "https://example.test/page", "internal"),
    ],
)
def test_links_resolve_against_the_final_url(written: str, resolved: str | None, relation: str) -> None:
    assert resolve_link(PAGE_URL, written) == (resolved, relation)


async def links(h: Harness, worker: Worker, document: Document, **arguments: Any) -> Any:
    worker.document = document
    uri = await original(h)
    return await call(WebLinksHandler(await inspection(h)), "web_links", resource_uri=uri, **arguments)


SET = linked(
    ("/rivers", "Rivers"),
    ("https://other.test/sea.pdf", "The Sea"),
    ("https://docs.other.test/guide.HTML", "Guide"),
    ("mailto:a@example.test", "Write"),
)


async def test_every_link_is_listed_with_its_locator(harness: Harness, worker: Worker) -> None:
    found = await links(harness, worker, SET)
    assert found.status is Status.COMPLETED
    listed = found.result["links"]
    assert [link["original_url"] for link in listed] == [
        "/rivers",
        "https://other.test/sea.pdf",
        "https://docs.other.test/guide.HTML",
        "mailto:a@example.test",
    ]
    assert listed[0] == {
        "original_url": "/rivers",
        "resolved_url": "https://example.test/rivers",
        "anchor_text": "Rivers",
        "relation": "internal",
        "locator": listed[0]["locator"],
    }
    assert listed[0]["locator"]["paragraph"] == 1
    assert "resolved_url" not in listed[3]
    assert listed[3]["relation"] == "unknown"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"relation": "internal"}, ["/rivers"]),
        ({"relation": "external"}, ["https://other.test/sea.pdf", "https://docs.other.test/guide.HTML"]),
        (
            {"relation": "all"},
            ["/rivers", "https://other.test/sea.pdf", "https://docs.other.test/guide.HTML", "mailto:a@example.test"],
        ),
        ({"domains": ["OTHER.test"]}, ["https://other.test/sea.pdf", "https://docs.other.test/guide.HTML"]),
        ({"domains": ["docs.other.test"]}, ["https://docs.other.test/guide.HTML"]),
        ({"file_types": ["pdf"]}, ["https://other.test/sea.pdf"]),
        ({"file_types": [".html", "PDF"]}, ["https://other.test/sea.pdf", "https://docs.other.test/guide.HTML"]),
        ({"anchor_text": "the s"}, ["https://other.test/sea.pdf"]),
        ({"relation": "external", "anchor_text": "guide"}, ["https://docs.other.test/guide.HTML"]),
        ({"domains": ["example.test"]}, ["/rivers"]),
    ],
)
async def test_filters_combine(
    harness: Harness, worker: Worker, arguments: dict[str, Any], expected: list[str]
) -> None:
    found = await links(harness, worker, SET, **arguments)
    assert [link["original_url"] for link in found.result["links"]] == expected


async def test_more_links_than_asked_for_continue(harness: Harness, worker: Worker) -> None:
    worker.document = linked(*[(f"/p{index}", f"P{index}") for index in range(7)])
    uri = await original(harness)
    handler = WebLinksHandler(await inspection(harness))
    seen: list[str] = []
    page = await call(handler, "web_links", resource_uri=uri, max_results=3)
    while True:
        assert page.status is Status.COMPLETED
        seen += [link["original_url"] for link in page.result["links"]]
        token = page.result.get("continuation")
        if token is None:
            break
        assert page.result["omitted"] is True
        page = await call(handler, "web_links", resource_uri=uri, max_results=3, continuation=token)
    assert seen == [f"/p{index}" for index in range(7)]


async def test_max_results_over_the_item_limit_is_lowered(harness: Harness, worker: Worker) -> None:
    worker.document = SET
    uri = await original(harness)
    found = await call(
        WebLinksHandler(await inspection(harness, max_items=5)), "web_links", resource_uri=uri, max_results=10
    )
    assert found.status is Status.PARTIAL
    assert codes(found) == ["resource_limit"]
    assert "max_results was lowered to 5" in found.issues[0].message
    assert len(found.result["links"]) == 4


async def test_a_listing_cut_by_the_worker_is_partial(harness: Harness, worker: Worker) -> None:
    found = await links(harness, worker, linked(("/a", "A"), listing_truncated=True))
    assert found.status is Status.PARTIAL
    assert codes(found) == ["resource_limit"]


async def test_content_without_links_has_an_empty_list(harness: Harness, worker: Worker) -> None:
    document = Document("json", {}, (Block("value", "1"),), (), (), (), False)
    found = await links(harness, worker, document)
    assert found.status is Status.COMPLETED
    assert found.result["links"] == []
