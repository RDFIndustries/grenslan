"""web_traverse: bounded, deterministic traversal of next-page and content links (TC-018)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import secrets
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from artifact_support import _validator, assert_valid
from boundary_fixtures import destination
from outbound_fixtures import StaticResolver, plain_fixture_server
from test_web_open_handler import RENDERER, Page, Rig, rig

from grenslan.contracts.envelope import IssueCode, Status
from grenslan.network.policy import NetworkPolicy
from grenslan.providers import contract as pc
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import CancelReason
from grenslan.service.page_text import read_static
from grenslan.service.web_traverse import WebTraverseHandler

pytestmark = pytest.mark.gate("R-G16")

RESULT_SCHEMA = _validator("web_traverse_result")
ORIGIN = "https://cars.example"


def html(*, body: str = "", head: str = "") -> bytes:
    return f"<!DOCTYPE html><html><head>{head}</head><body>{body}</body></html>".encode()


def article(text: str, *links: tuple[str, str], extra: str = "") -> bytes:
    anchors = " ".join(f'<a href="{href}">{label}</a>' for href, label in links)
    return html(
        body=f'<nav><a href="/">Home</a><a href="/login">Log in</a></nav><article><p>{text}</p><p>{anchors}</p>'
        f"</article>{extra}<footer><a href='/about'>About</a></footer>"
    )


def thread_page(n: int, last: int, *links: tuple[str, str]) -> bytes:
    nxt = f'<div class="pagination"><a href="/thread?page={n + 1}">Next \u203a</a></div>' if n < last else ""
    return article(f"Post on page {n}.", *links, extra=nxt)


@contextlib.asynccontextmanager
async def traversal_rig(
    tmp_path: Path, pages: Mapping[str, bytes | Page], *, retrieval: Mapping[str, Any] | None = None, **options: Any
) -> AsyncIterator[tuple[Rig, WebTraverseHandler]]:
    async with rig(tmp_path, retrieval=retrieval, **options) as r:
        for url, page in pages.items():
            r.site.pages[url] = page if isinstance(page, Page) else Page(body=page)
        yield r, WebTraverseHandler(r.handler)


async def traverse(handler: WebTraverseHandler, invocation: Invocation | None = None, **arguments: Any) -> ToolOutcome:
    call = invocation or traverse_call(**arguments)
    outcome = await handler(call)
    if outcome.result is not None:
        assert_valid(RESULT_SCHEMA, outcome.result)
    return outcome


def traverse_call(**arguments: Any) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool="web_traverse",
        arguments={"max_depth": 1, "max_pages": 20, **arguments},
        context=RENDERER,
        principal="principal-a",
    )


def urls(outcome: ToolOutcome) -> list[str]:
    assert outcome.result is not None
    return [item["requested_url"] for item in outcome.result["items"]]


def result(outcome: ToolOutcome) -> Mapping[str, Any]:
    assert outcome.result is not None
    return outcome.result


def text_of(item: Mapping[str, Any]) -> str:
    return "".join(entry.get("text", "") for entry in item.get("retrieval", {}).get("content", ()))


# Order, labels and depth


async def test_depth_zero_visits_only_the_start_and_reports_its_links(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/start": thread_page(1, 3, ("/article-a", "A"))}
    async with traversal_rig(tmp_path, pages) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", max_depth=0)
    assert outcome.status is Status.COMPLETED
    assert urls(outcome) == [f"{ORIGIN}/start"]
    reasons = sorted((entry["url"], entry["reason"]) for entry in result(outcome)["unvisited"])
    assert reasons == [(f"{ORIGIN}/article-a", "depth_limit"), (f"{ORIGIN}/thread?page=2", "depth_limit")]
    assert result(outcome)["coverage"]["complete"] is False
    assert r.site.requested == [f"{ORIGIN}/start"]


async def test_thread_pages_follow_next_at_the_same_depth(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/thread?page={n}": thread_page(n, 12, (f"/article-{n}", f"Article {n}")) for n in range(1, 13)
    }
    pages.update({f"{ORIGIN}/article-{n}": article(f"Article {n} body.") for n in range(1, 13)})
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/thread?page=1", max_depth=1, max_pages=24)
    items = result(outcome)["items"]
    assert [item["requested_url"] for item in items[:12]] == [f"{ORIGIN}/thread?page={n}" for n in range(1, 13)]
    assert [item["depth"] for item in items[:12]] == [0] * 12
    assert [item["via"] for item in items[:2]] == ["start", "next"]
    assert items[1]["from_item"] == 0
    assert [item["requested_url"] for item in items[12:]] == [f"{ORIGIN}/article-{n}" for n in range(1, 13)]
    assert all(item["depth"] == 1 and item["via"] == "content" for item in items[12:])
    assert outcome.status is Status.COMPLETED
    assert result(outcome)["coverage"]["complete"] is True
    assert result(outcome)["visited_count"] == 24


async def test_order_is_stable_across_runs(tmp_path: Path) -> None:
    pages = {
        f"{ORIGIN}/start": article("Start.", ("/b", "B"), ("/a", "A"), ("/c", "C")),
        f"{ORIGIN}/a": article("A.", ("/c", "C"), ("/d", "D")),
        f"{ORIGIN}/b": article("B.", ("/e", "E")),
    }
    runs = []
    for attempt in range(3):
        (tmp_path / str(attempt)).mkdir()
        async with traversal_rig(tmp_path / str(attempt), pages) as (_, handler):
            runs.append(urls(await traverse(handler, url=f"{ORIGIN}/start", max_depth=2)))
    assert runs[0] == runs[1] == runs[2]
    assert runs[0] == [f"{ORIGIN}/{path}" for path in ("start", "b", "a", "c", "e", "d")]


async def test_clutter_and_sponsored_are_never_fetched_and_are_counted(tmp_path: Path) -> None:
    sponsored = '<p><a rel="sponsored" href="https://ads.example/x">Ad</a></p>'
    pages = {f"{ORIGIN}/start": article("Start.", ("/a", "A"), extra=sponsored)}
    async with traversal_rig(tmp_path, pages) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    assert r.site.requested == [f"{ORIGIN}/start", f"{ORIGIN}/a"]
    skipped = result(outcome)["skipped"]
    assert skipped["clutter"] >= 3
    assert skipped["sponsored"] == 1
    assert outcome.status is Status.COMPLETED


async def test_documents_are_listed_and_never_requested(tmp_path: Path) -> None:
    pages = {
        f"{ORIGIN}/index": article("Index.", ("/library/manual.pdf", "PDF 9 mb"), ("/cat", "Category")),
        f"{ORIGIN}/cat": article("Category.", ("/library/manual.pdf", "PDF 9 mb"), ("/library/b.docx", "Word")),
    }
    async with traversal_rig(tmp_path, pages) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/index")
    assert result(outcome)["documents"] == [
        {"url": f"{ORIGIN}/library/manual.pdf", "anchor_text": "PDF 9 mb", "from_item": 0},
        {"url": f"{ORIGIN}/library/b.docx", "anchor_text": "Word", "from_item": 1},
    ]
    assert not any(url.endswith((".pdf", ".docx")) for url in r.site.requested)
    assert outcome.status is Status.COMPLETED


async def test_documents_list_is_bounded_and_counts_the_rest(tmp_path: Path) -> None:
    links = [(f"/doc-{n}.pdf", f"Doc {n}") for n in range(5)]
    pages = {f"{ORIGIN}/index": article("Index.", *links)}
    async with traversal_rig(tmp_path, pages, retrieval={"max_traverse_documents": 2}) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/index")
    assert [entry["url"] for entry in result(outcome)["documents"]] == [f"{ORIGIN}/doc-0.pdf", f"{ORIGIN}/doc-1.pdf"]
    assert result(outcome)["skipped"]["documents_omitted"] == 3


async def test_next_link_back_into_the_chain_is_a_duplicate(tmp_path: Path) -> None:
    looping = '<div class="pagination"><a href="/thread?page=1">Next</a></div>'
    pages = {
        f"{ORIGIN}/thread?page=1": thread_page(1, 2),
        f"{ORIGIN}/thread?page=2": article("Last page.", extra=looping),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/thread?page=1", max_pages=10)
    assert urls(outcome) == [f"{ORIGIN}/thread?page=1", f"{ORIGIN}/thread?page=2"]
    assert result(outcome)["skipped"]["duplicate"] >= 1
    assert outcome.status is Status.COMPLETED


async def test_next_link_also_linked_as_content_is_followed_as_next(tmp_path: Path) -> None:
    # Documentation pagers often point at a page the body also links to; the page is still the next in the chain.
    pager = '<nav class="pagination-nav"><a class="pagination-nav__link--next" href="/docs/two">Next Two</a></nav>'
    pages = {
        f"{ORIGIN}/docs/one": article("One.", ("/docs/other", "Other"), ("/docs/two", "Two"), extra=pager),
        f"{ORIGIN}/docs/two": article("Two."),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/docs/one", max_depth=1, max_pages=2)
    items = result(outcome)["items"]
    assert [item["requested_url"] for item in items] == [f"{ORIGIN}/docs/one", f"{ORIGIN}/docs/two"]
    assert (items[1]["depth"], items[1]["via"]) == (0, "next")


async def test_links_with_spaces_are_reported_as_valid_uris(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/index": article("Index.", ("/series 1/", "Series 1"), ("/manual one.pdf", "Manual"))}
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/index", max_depth=0)
    assert outcome.status is Status.COMPLETED
    assert [entry["url"] for entry in result(outcome)["unvisited"]] == [f"{ORIGIN}/series%201/"]
    assert [entry["url"] for entry in result(outcome)["documents"]] == [f"{ORIGIN}/manual%20one.pdf"]


async def test_page_found_twice_is_visited_once_at_first_discovery(tmp_path: Path) -> None:
    pages = {
        f"{ORIGIN}/start": article("Start.", ("/a", "A"), ("/shared/", "Shared")),
        f"{ORIGIN}/a": article("A.", ("/shared#top", "Shared again")),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", max_depth=2)
    items = result(outcome)["items"]
    assert [item["requested_url"] for item in items] == [f"{ORIGIN}/start", f"{ORIGIN}/a", f"{ORIGIN}/shared/"]
    assert (items[2]["depth"], items[2]["from_item"]) == (1, 0)


async def test_www_start_redirect_keeps_traversing_the_site(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        "https://cars.example/start": Page(
            body=article("Start.", ("/a", "A")), final_url="https://www.cars.example/start"
        ),
        "https://www.cars.example/a": article("A."),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url="https://cars.example/start")
    assert urls(outcome) == ["https://cars.example/start", "https://www.cars.example/a"]


async def test_off_boundary_start_redirect_follows_no_links(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": Page(body=article("Moved.", ("/a", "A")), final_url="https://login.example/sso"),
    }
    async with traversal_rig(tmp_path, pages) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    assert urls(outcome) == [f"{ORIGIN}/start"]
    assert r.site.requested == [f"{ORIGIN}/start"]
    assert "outside" in result(outcome)["coverage"]["description"]


async def test_include_domains_admits_the_docs_host(tmp_path: Path) -> None:
    pages = {
        "https://code.example/org/project": article(
            "Readme.", ("https://docs.cars.example/intro", "Docs"), ("https://elsewhere.example/x", "X")
        ),
        "https://docs.cars.example/intro": article("Docs intro."),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url="https://code.example/org/project", include_domains=["cars.example"])
    assert urls(outcome) == ["https://code.example/org/project", "https://docs.cars.example/intro"]
    assert [(entry["url"], entry["reason"]) for entry in result(outcome)["unvisited"]] == [
        ("https://elsewhere.example/x", "outside_scope")
    ]
    assert outcome.status is Status.COMPLETED


async def test_redirect_out_of_scope_mid_traversal_is_kept_but_not_followed(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": article("Start.", ("/go", "Go")),
        f"{ORIGIN}/go": Page(body=article("Away.", ("/deeper", "Deeper")), final_url="https://away.example/page"),
    }
    async with traversal_rig(tmp_path, pages) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", max_depth=3)
    assert urls(outcome) == [f"{ORIGIN}/start", f"{ORIGIN}/go"]
    moved = result(outcome)["items"][1]
    assert any("outside the traversal's hosts" in issue["message"] for issue in moved["issues"])
    assert f"{ORIGIN}/deeper" not in r.site.requested


# Limits and status


async def test_max_pages_reached_is_completed_with_coverage_incomplete(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/start": article("Start.", ("/a", "A"), ("/b", "B"), ("/c", "C"))}
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", max_pages=2)
    assert urls(outcome) == [f"{ORIGIN}/start", f"{ORIGIN}/a"]
    assert outcome.status is Status.COMPLETED
    assert result(outcome)["coverage"]["complete"] is False
    assert [(entry["url"], entry["reason"]) for entry in result(outcome)["unvisited"]] == [
        (f"{ORIGIN}/b", "page_limit"),
        (f"{ORIGIN}/c", "page_limit"),
    ]
    assert result(outcome)["skipped"]["page_limit"] == 2


async def test_max_pages_never_exceeded_with_redirects_and_duplicates(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": article("Start.", ("/a", "A"), ("/a/", "A again"), ("/r", "R"), ("/b", "B")),
        f"{ORIGIN}/r": Page(body=article("R."), final_url=f"{ORIGIN}/a"),
    }
    async with traversal_rig(tmp_path, pages) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", max_pages=3)
    assert len(urls(outcome)) == 3
    assert len(r.site.requested) == 3


async def test_failed_page_is_partial_and_traversal_continues(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": article("Start.", ("/broken", "Broken"), ("/fine", "Fine")),
        f"{ORIGIN}/broken": Page(body=None, outcome="failed", issues=()),
        f"{ORIGIN}/fine": article("Fine."),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    assert urls(outcome) == [f"{ORIGIN}/start", f"{ORIGIN}/broken", f"{ORIGIN}/fine"]
    assert outcome.status is Status.PARTIAL
    assert any(issue.item_index == 1 for issue in outcome.issues)


async def test_start_page_failure_fails_the_call(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {f"{ORIGIN}/start": Page(body=None, outcome="failed", issues=())}
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    assert outcome.status is Status.FAILED
    assert outcome.issues


async def test_unread_start_page_is_not_complete_coverage(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {f"{ORIGIN}/start": Page(body=None, outcome="failed", issues=())}
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    coverage = result(outcome)["coverage"]
    assert coverage["complete"] is False
    assert "starting page" in coverage["description"]


async def test_deadline_mid_traversal_is_partial_with_unvisited_deadline(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": article("Start.", ("/slow", "Slow"), ("/after", "After")),
        f"{ORIGIN}/slow": Page(body=article("Slow."), delay=0.6),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", execution={"timeout_ms": 400})
    assert outcome.status is Status.PARTIAL
    reasons = {entry["url"]: entry["reason"] for entry in result(outcome)["unvisited"]}
    assert reasons[f"{ORIGIN}/after"] == "deadline"
    assert any(issue.code is IssueCode.TIMEOUT for issue in outcome.issues)


async def test_cancel_mid_traversal_reports_cancelled_and_unvisited(tmp_path: Path) -> None:
    gate = asyncio.Event()
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": article("Start.", ("/held", "Held"), ("/after", "After")),
        f"{ORIGIN}/held": Page(body=article("Held."), gate=gate),
    }
    async with traversal_rig(tmp_path, pages) as (r, handler):
        call = traverse_call(url=f"{ORIGIN}/start")
        running = asyncio.create_task(traverse(handler, call))
        while f"{ORIGIN}/held" not in r.site.requested:
            await asyncio.sleep(0.005)
        call.cancellation.cancel(CancelReason.CANCELLED)
        outcome = await running
    assert outcome.status is Status.CANCELLED
    assert urls(outcome) == [f"{ORIGIN}/start"]
    reasons = {entry["url"]: entry["reason"] for entry in result(outcome)["unvisited"]}
    assert reasons == {f"{ORIGIN}/held": "cancelled", f"{ORIGIN}/after": "cancelled"}


async def test_requests_over_operator_caps_are_invalid(tmp_path: Path) -> None:
    caps = {"max_traverse_pages": 5, "max_traverse_depth": 2}
    async with traversal_rig(tmp_path, {}, retrieval=caps) as (_, handler):
        pages = handler.semantic_issues({"url": f"{ORIGIN}/", "max_depth": 1, "max_pages": 6})
        depth = handler.semantic_issues({"url": f"{ORIGIN}/", "max_depth": 3, "max_pages": 1})
        fine = handler.semantic_issues({"url": f"{ORIGIN}/", "max_depth": 2, "max_pages": 5})
    assert [issue.code for issue in pages] == [IssueCode.INVALID_REQUEST]
    assert "retrieval.max_traverse_pages" in pages[0].message
    assert "retrieval.max_traverse_depth" in depth[0].message
    assert fine == []


async def test_robots_respect_skips_disallowed_discovered_links_not_the_start(tmp_path: Path) -> None:
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/private/start": article("Start.", ("/private/a", "A"), ("/public/b", "B")),
        f"{ORIGIN}/robots.txt": Page(body=b"User-agent: *\nDisallow: /private/\n", media_type="text/plain"),
    }
    async with traversal_rig(tmp_path, pages, retrieval={"robots": "respect"}) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/private/start")
    assert urls(outcome) == [f"{ORIGIN}/private/start", f"{ORIGIN}/public/b"]
    assert [(entry["url"], entry["reason"]) for entry in result(outcome)["unvisited"]] == [
        (f"{ORIGIN}/private/a", "robots")
    ]
    assert r.site.requested.count(f"{ORIGIN}/robots.txt") == 1
    assert outcome.status is Status.PARTIAL
    assert result(outcome)["skipped"]["robots"] == 1


async def test_shortfalls_are_reported_when_unvisited_is_full(tmp_path: Path) -> None:
    away = [(f"https://other{n}.example/x", f"Away {n}") for n in range(210)]
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": article("Start.", *away, ("/private/a", "A")),
        f"{ORIGIN}/robots.txt": Page(body=b"User-agent: *\nDisallow: /private/\n", media_type="text/plain"),
    }
    async with traversal_rig(tmp_path, pages, retrieval={"robots": "respect"}) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    assert len(result(outcome)["unvisited"]) == 200
    assert result(outcome)["skipped"]["robots"] == 1
    assert result(outcome)["skipped"]["unvisited_omitted"] == 11
    assert outcome.status is Status.PARTIAL
    assert any(issue.code is IssueCode.ACCESS_RESTRICTED for issue in outcome.issues)
    assert "robots.txt" in result(outcome)["coverage"]["description"]


async def test_a_page_failing_for_a_busy_browser_pool_does_not_end_the_traversal(tmp_path: Path) -> None:
    busy = pc.Issue("resource_limit", "every browser session slot is in use", retryable=True)
    pages: dict[str, bytes | Page] = {
        f"{ORIGIN}/start": article("Start.", ("/busy", "Busy"), ("/after", "After")),
        f"{ORIGIN}/busy": Page(body=None, outcome="failed", issues=(busy,)),
        f"{ORIGIN}/after": article("After."),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    assert urls(outcome) == [f"{ORIGIN}/start", f"{ORIGIN}/busy", f"{ORIGIN}/after"]
    assert outcome.status is Status.PARTIAL
    assert result(outcome)["unvisited"] == []
    assert "allowance" not in result(outcome)["coverage"]["description"]


async def test_robots_ignore_never_fetches_robots_txt(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/start": article("Start.", ("/private/a", "A"))}
    async with traversal_rig(tmp_path, pages) as (r, handler):
        await traverse(handler, url=f"{ORIGIN}/start")
    assert f"{ORIGIN}/robots.txt" not in r.site.requested


async def test_private_address_link_is_denied_by_network_policy(tmp_path: Path) -> None:
    # Both hosts resolve to a loopback address; only origin.test is a permitted (scoped private) destination.
    with plain_fixture_server() as origin:
        port = origin.port
        start = f"http://origin.test:{port}/start"
        router = f"http://router.test:{port}/admin"
        body = article("Start.", (router, "Router"), (f"http://origin.test:{port}/next", "Next article"))
        origin.routes.responses["/start"] = (200, [("Content-Type", "text/html")], body)
        origin.routes.responses["/next"] = (200, [("Content-Type", "text/html")], article("Next."))
        provider = DirectHttpProvider(
            NetworkPolicy.from_scope(
                {
                    "destinations": [destination("origin.test", port, "http", private=True)],
                    "public_web": False,
                    "allow_outbound_http": True,
                },
                retrieval=True,
            ),
            resolver=StaticResolver({"origin.test": ["127.0.0.1"], "router.test": ["127.0.0.1"]}),
        )
        async with traversal_rig(tmp_path, {}) as (r, handler):
            r.site.behind = provider.retrieve
            outcome = await traverse(handler, url=start, include_domains=["router.test"])
        served = [seen.path for seen in origin.routes.seen]
    # The traversal followed the link, and web_open's network policy refused it before any connection was made.
    assert served == ["/start", "/next"]
    by_url = {item["requested_url"]: item for item in result(outcome)["items"]}
    denied = by_url[router]
    assert denied["status"] == "failed"
    (issue,) = denied["issues"]
    assert issue["message"] == "the destination is not permitted by the network scope"
    assert by_url[f"http://origin.test:{port}/next"]["status"] == "completed"
    assert outcome.status is Status.PARTIAL


async def test_one_budget_covers_every_page(tmp_path: Path) -> None:
    body = article("x" * 2000, ("/a", "A"), ("/b", "B"), ("/c", "C"))
    pages = {f"{ORIGIN}/{name}": body for name in ("start", "a", "b", "c")}
    async with traversal_rig(tmp_path, pages) as (r, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", execution={"max_download_bytes": len(body) * 2 + 10})
    downloaded = sum(len(body) for url in r.site.requested if url.startswith(ORIGIN))
    assert len(r.site.requested) <= 3
    assert downloaded <= len(body) * 3
    assert outcome.status is Status.PARTIAL
    assert any(entry["reason"] == "budget" for entry in result(outcome)["unvisited"])


# Text


async def test_text_is_split_evenly_short_pages_keep_all(tmp_path: Path) -> None:
    pages = {
        f"{ORIGIN}/start": article("s" * 100, ("/long-a", "A"), ("/long-b", "B")),
        f"{ORIGIN}/long-a": article("a" * 5000),
        f"{ORIGIN}/long-b": article("b" * 5000),
    }
    async with traversal_rig(tmp_path, pages, retrieval={"traverse_text_chars": 3000}) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    texts = [text_of(item) for item in result(outcome)["items"]]
    assert "s" * 100 in texts[0]
    assert len(texts[1]) == len(texts[2])
    assert sum(len(text) for text in texts) <= 3000
    assert len(texts[1]) >= 1400
    assert outcome.status is Status.COMPLETED


async def test_cut_page_keeps_its_start_and_an_issue(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/start": article("BEGIN " + "z" * 5000 + " END")}
    async with traversal_rig(tmp_path, pages, retrieval={"traverse_text_chars": 1000}) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    item = result(outcome)["items"][0]
    assert text_of(item).startswith("BEGIN")
    assert "END" not in text_of(item)
    assert any(issue["code"] == "resource_limit" for issue in item["issues"])
    assert item["retrieval"]["content"][0]["locator"]["type"] == "offset"


async def test_small_output_limit_shrinks_text_not_the_call(tmp_path: Path) -> None:
    pages = {
        f"{ORIGIN}/start": article("s" * 20000, ("/a", "A")),
        f"{ORIGIN}/a": article("a" * 20000),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", execution={"max_output_bytes": 12000})
    assert outcome.status is Status.COMPLETED
    assert len(urls(outcome)) == 2
    assert all(text_of(item) for item in result(outcome)["items"])


async def test_listed_links_are_trimmed_to_fit_a_small_output_limit(tmp_path: Path) -> None:
    links = [(f"/section/{n}/" + "p" * 200, f"Section {n}") for n in range(150)]
    documents = [(f"/files/{n}.pdf", "Manual " + "m" * 300) for n in range(50)]
    pages = {f"{ORIGIN}/start": article("Start text.", *links, *documents)}
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", max_depth=0, execution={"max_output_bytes": 12_000})
    assert outcome.status is Status.COMPLETED
    assert urls(outcome) == [f"{ORIGIN}/start"]
    skipped = result(outcome)["skipped"]
    assert len(result(outcome)["unvisited"]) + skipped["unvisited_omitted"] == 150
    assert len(result(outcome)["documents"]) + skipped.get("documents_omitted", 0) == 50
    assert skipped["unvisited_omitted"] > 0
    assert result(outcome)["coverage"]["complete"] is False


async def test_representation_original_returns_no_text(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/start": article("Body text.", ("/a", "A")), f"{ORIGIN}/a": article("A.")}
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", representation="original")
    assert urls(outcome) == [f"{ORIGIN}/start", f"{ORIGIN}/a"]
    assert all("content" not in item["retrieval"] for item in result(outcome)["items"])


async def test_direct_page_text_is_the_content_region(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/start": article("Check the idle air control valve.")}
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start")
    item = result(outcome)["items"][0]
    assert text_of(item) == "Check the idle air control valve."
    assert item["issues"] == []
    assert item["retrieval"]["content"][0]["processing"]["kind"] == "deterministic"


@pytest.mark.parametrize("cut", [True, False])
async def test_links_cut_by_a_read_limit_are_counted(tmp_path: Path, cut: bool) -> None:
    links = [(f"/p{n}", f"P{n}") for n in range(30)]
    pages = {f"{ORIGIN}/start": article("Start.", *links)}
    settings = {"traverse_read_bytes": 300} if cut else {"max_traverse_links_per_page": 3}
    async with traversal_rig(tmp_path, pages, retrieval=settings) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", max_depth=0)
    item = result(outcome)["items"][0]
    assert any("links" in issue["message"] for issue in item["issues"])
    if not cut:
        assert result(outcome)["skipped"]["links_omitted"] > 0


async def test_traversal_refuses_a_caller_that_cannot_fetch_artifacts(tmp_path: Path) -> None:
    pages = {f"{ORIGIN}/start": thread_page(1, 3, ("/article-a", "A"))}
    caller = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"web_open", "web_traverse"}))
    async with traversal_rig(tmp_path, pages) as (r, handler):
        call = dataclasses.replace(traverse_call(url=f"{ORIGIN}/start"), context=caller)
        outcome = await handler(call)
        assert outcome.status is Status.FAILED
        assert [issue.code.value for issue in outcome.issues] == ["access_restricted"]
        assert r.site.requested == []


async def test_shared_text_fits_with_multibyte_text(tmp_path: Path) -> None:
    wide = "語" * 3000
    pages = {
        f"{ORIGIN}/start": article(wide, ("/a", "A"), ("/b", "B")),
        f"{ORIGIN}/a": article(wide),
        f"{ORIGIN}/b": article(wide),
    }
    async with traversal_rig(tmp_path, pages) as (_, handler):
        outcome = await traverse(handler, url=f"{ORIGIN}/start", execution={"max_output_bytes": 9_000})
    assert outcome.result is not None
    assert len(json.dumps(outcome.result, ensure_ascii=False).encode("utf-8")) <= 9_000
    assert all(text_of(item) for item in outcome.result["items"])


async def test_invalid_include_domains_entry_is_rejected(tmp_path: Path) -> None:
    async with traversal_rig(tmp_path, {}) as (_, handler):
        for entry in ("exa mple.com", "*.example.com", "https://example.com", "example.com/docs", "example.com:443"):
            issues = handler.semantic_issues({"url": f"{ORIGIN}/start", "include_domains": ["ok.example", entry]})
            assert [issue.message.split(":")[0] for issue in issues] == ["/include_domains/1"], entry


async def test_live_artifacts_are_released_when_the_walk_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = {f"{ORIGIN}/start": article("Start.", ("/a", "A")), f"{ORIGIN}/a": article("A.")}
    calls = 0
    real = read_static

    async def failing(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("reading failed")
        return await real(*args, **kwargs)

    monkeypatch.setattr("grenslan.service.web_traverse.read_static", failing)
    async with traversal_rig(tmp_path, pages) as (r, handler):
        with pytest.RaisesGroup(RuntimeError, flatten_subgroups=True, allow_unwrapped=True):
            await traverse(handler, url=f"{ORIGIN}/start")
        assert r.artifacts.store._live == {}
