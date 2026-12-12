"""Retrieval of ranked web_search results (TC-013)."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from outbound_fixtures import StaticResolver
from test_web_open_handler import CHALLENGE, PLAIN, RENDERER, SHELL, Page, Rig, rig

from grenslan.network.policy import NetworkPolicy
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.search.retrieval import Retrieval, retrieve_results
from grenslan.service.dispatch import Invocation, InvocationContext
from grenslan.service.execution import CancelReason

pytestmark = pytest.mark.gate("R-G17")

ORIGIN = "https://cars.example"
WORDS = "Torque the head bolts in three stages to the specified values. " * 6


def page(text: str = WORDS) -> bytes:
    return f"<!DOCTYPE html><html><body><main><p>{text}</p></main></body></html>".encode()


def found(*paths: str) -> list[dict[str, Any]]:
    return [{"source_id": f"src_{n}", "url": f"{ORIGIN}/{path}", "title": path} for n, path in enumerate(paths)]


def search_call(context: InvocationContext = RENDERER, **arguments: Any) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool="web_search",
        arguments={"query": "944 head bolts", **arguments},
        context=context,
        principal="principal-a",
    )


async def walk(
    r: Rig,
    results: Sequence[Mapping[str, Any]],
    *,
    call: Invocation | None = None,
    seconds: float = 30.0,
    download: int = 100_000_000,
    output: int = 1_000_000,
    **options: Any,
) -> Retrieval:
    retrieval, pages = await retrieve_results(
        r.handler,
        call or search_call(),
        results,
        {"max_sources": 3, **options},
        deadline=time.monotonic() + seconds,
        download_bytes=download,
        output_bytes=output,
    )
    pages.settle(retrieval.items)
    return retrieval


def attempted(retrieval: Retrieval) -> list[str]:
    return [item["requested_url"] for item in retrieval.items]


def text_of(item: Mapping[str, Any]) -> str:
    return "".join(entry.get("text", "") for entry in item.get("retrieval", {}).get("content", ()))


def codes(item: Mapping[str, Any]) -> list[str]:
    return [issue["code"] for issue in item["issues"]]


def serve(r: Rig, pages: Mapping[str, bytes | Page]) -> None:
    for path, answer in pages.items():
        r.site.pages[f"{ORIGIN}/{path}"] = answer if isinstance(answer, Page) else Page(body=answer)


# Order and attribution


async def test_reads_the_top_results_in_order(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {name: page(f"{name} {WORDS}") for name in ("a", "b", "c", "d")})
        retrieval = await walk(r, found("a", "b", "c", "d"))
    assert attempted(retrieval) == [f"{ORIGIN}/{name}" for name in ("a", "b", "c")]
    assert [item["discovery_source_id"] for item in retrieval.items] == ["src_0", "src_1", "src_2"]
    assert retrieval.readable == 3
    assert retrieval.stop is None
    for name, item in zip(("a", "b", "c"), retrieval.items, strict=True):
        assert text_of(item).startswith(name)
        (content,) = item["retrieval"]["content"]
        assert content["processing"] == {"method": "static_markup_text", "kind": "deterministic"}
        assert "title" not in item
        assert "snippet" not in item


async def test_unreadable_result_falls_through_to_the_next(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page(), "b": Page(body=page("Not found."), status=404), "c": page(), "d": page()})
        retrieval = await walk(r, found("a", "b", "c", "d"))
    assert attempted(retrieval) == [f"{ORIGIN}/{name}" for name in ("a", "b", "c", "d")]
    assert retrieval.readable == 3
    assert "retrieval_failed" in codes(retrieval.items[1])


async def test_attempts_stop_at_twice_max_sources(tmp_path: Path) -> None:
    paths = [f"p{n}" for n in range(8)]
    async with rig(tmp_path) as r:
        serve(r, {path: Page(body=page("Gone."), status=404) for path in paths})
        retrieval = await walk(r, found(*paths), max_sources=2)
    assert len(retrieval.items) == 4
    assert retrieval.readable == 0
    assert retrieval.stop == "ceiling"


async def test_ceiling_never_exceeds_max_batch_urls(tmp_path: Path) -> None:
    paths = [f"p{n}" for n in range(8)]
    async with rig(tmp_path, retrieval={"max_batch_urls": 3}) as r:
        serve(r, {path: Page(body=page("Gone."), status=404) for path in paths})
        retrieval = await walk(r, found(*paths), max_sources=3)
    assert len(retrieval.items) == 3
    assert retrieval.stop == "ceiling"


async def test_results_running_out_is_the_reason(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page()})
        retrieval = await walk(r, found("a"))
    assert retrieval.readable == 1
    assert retrieval.stop == "results"


# Skips


async def test_skips_are_counted_not_attempted(tmp_path: Path) -> None:
    results = [
        {"source_id": "src_none", "title": "No address"},
        {"source_id": "src_ftp", "url": "ftp://cars.example/manual.pdf"},
        {"source_id": "src_a", "url": f"{ORIGIN}/a"},
        {"source_id": "src_again", "url": f"{ORIGIN}/a"},
        {"source_id": "src_private", "url": "https://10.0.0.5/admin"},
    ]
    async with rig(tmp_path) as r:
        serve(r, {"a": page()})
        retrieval = await walk(r, results)
    assert attempted(retrieval) == [f"{ORIGIN}/a"]
    assert retrieval.skipped == {"no_url": 1, "unsupported": 1, "duplicate": 1, "network_denied": 1}
    assert r.site.requested == [f"{ORIGIN}/a"]


async def test_results_differing_only_by_fragment_are_one_page(tmp_path: Path) -> None:
    results = [
        {"source_id": "src_a", "url": f"{ORIGIN}/a"},
        {"source_id": "src_b", "url": "HTTPS://Cars.Example/a#torque"},
        {"source_id": "src_c", "url": f"{ORIGIN}/c"},
    ]
    async with rig(tmp_path) as r:
        serve(r, {"a": page(), "c": page()})
        retrieval = await walk(r, results)
    assert attempted(retrieval) == [f"{ORIGIN}/a", f"{ORIGIN}/c"]
    assert retrieval.skipped == {"duplicate": 1}


async def test_redirect_onto_an_earlier_page_keeps_both_items(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page(), "b": Page(body=page(), final_url=f"{ORIGIN}/a")})
        retrieval = await walk(r, found("a", "b"))
    assert [item["discovery_source_id"] for item in retrieval.items] == ["src_0", "src_1"]
    assert retrieval.items[1]["retrieval"]["capture"]["final_url"] == f"{ORIGIN}/a"


async def test_hostname_resolving_to_a_private_address_is_an_attempt(tmp_path: Path) -> None:
    provider = DirectHttpProvider(
        NetworkPolicy.from_scope(
            {"destinations": [], "public_web": True, "allow_outbound_http": False}, retrieval=True
        ),
        resolver=StaticResolver({"router.test": ["127.0.0.1"]}),
    )
    async with rig(tmp_path) as r:
        r.site.behind = provider.retrieve
        retrieval = await walk(r, [{"source_id": "src_r", "url": "https://router.test/admin"}])
    (item,) = retrieval.items
    assert item["status"] == "failed"
    (issue,) = item["issues"]
    assert issue["message"] == "the destination is not permitted by the network scope"
    assert retrieval.skipped == {}


# Readable


async def test_script_shell_below_threshold_is_not_readable(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        shell = (
            b"<html><body><p>Loading the manual...</p><div id='app'></div><script src='/app.js'></script></body></html>"
        )
        serve(r, {"shell": shell, "a": page()})
        retrieval = await walk(r, found("shell", "a"), call=search_call(PLAIN), max_sources=1)
    assert attempted(retrieval) == [f"{ORIGIN}/shell", f"{ORIGIN}/a"]
    assert retrieval.readable == 1


async def test_short_page_without_scripts_is_readable(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"short": page("Fifty characters of plain text, and nothing else."), "a": page()})
        retrieval = await walk(r, found("short", "a"), max_sources=1)
    assert attempted(retrieval) == [f"{ORIGIN}/short"]
    assert retrieval.readable == 1


async def test_pdf_original_is_readable_without_text(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"manual.pdf": Page(body=b"%PDF-1.7 scanned", media_type="application/pdf"), "a": page()})
        retrieval = await walk(r, found("manual.pdf", "a"), max_sources=1)
    (item,) = retrieval.items
    assert retrieval.readable == 1
    assert "content" not in item["retrieval"]
    assert item["retrieval"]["artifacts"]
    assert "unsupported_capability" in codes(item)


async def test_challenge_page_is_not_readable(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"wall": CHALLENGE, "a": page()})
        retrieval = await walk(r, found("wall", "a"), max_sources=1)
    assert attempted(retrieval) == [f"{ORIGIN}/wall", f"{ORIGIN}/a"]
    assert retrieval.items[0]["status"] == "failed"
    assert retrieval.readable == 1


# Freshness and budget


async def test_cache_only_never_goes_live_for_pages(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        serve(r, {"a": page(), "b": page()})
        retrieval = await walk(r, found("a", "b"), call=search_call(freshness="cache_only"))
    assert r.site.requested == []
    assert retrieval.readable == 0
    assert all(item["status"] == "failed" for item in retrieval.items)


async def test_a_hung_page_leaves_time_for_the_rest(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"hung": Page(body=page(), gate=asyncio.Event()), "a": page(), "b": page(), "c": page()})
        started = time.monotonic()
        retrieval = await walk(r, found("hung", "a", "b", "c"), seconds=1.5)
    assert time.monotonic() - started < 1.5
    assert retrieval.items[0]["status"] == "timed_out"
    assert "timeout" in codes(retrieval.items[0])
    assert retrieval.readable == 3


async def test_download_allowance_is_what_the_search_left(tmp_path: Path) -> None:
    body = page()
    async with rig(tmp_path) as r:
        serve(r, {"a": body, "b": body, "c": body})
        retrieval = await walk(r, found("a", "b", "c"), download=len(body) + 10)
    assert retrieval.readable == 1
    assert retrieval.stop == "budget"


async def test_cancellation_stops_the_walk(tmp_path: Path) -> None:
    gate = asyncio.Event()
    async with rig(tmp_path) as r:
        serve(r, {"a": page(), "held": Page(body=page(), gate=gate), "c": page()})
        call = search_call()
        running = asyncio.create_task(walk(r, found("a", "held", "c"), call=call))
        while f"{ORIGIN}/held" not in r.site.requested:
            await asyncio.sleep(0.005)
        call.cancellation.cancel(CancelReason.CANCELLED)
        retrieval = await running
    assert retrieval.stop == "cancelled"
    assert attempted(retrieval) == [f"{ORIGIN}/a"]


async def test_same_results_give_identical_items(tmp_path: Path) -> None:
    runs = []
    for n in range(2):
        (tmp_path / str(n)).mkdir()
        async with rig(tmp_path / str(n)) as r:
            serve(r, {"a": page(), "b": Page(body=page("Gone."), status=404), "c": SHELL, "d": page()})
            retrieval = await walk(r, found("a", "b", "c", "d"))
        runs.append(
            [
                (item["requested_url"], item["status"], item["discovery_source_id"], text_of(item), codes(item))
                for item in retrieval.items
            ]
        )
    assert runs[0] == runs[1]
