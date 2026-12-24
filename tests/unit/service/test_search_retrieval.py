"""Retrieval of ranked web_search results (TC-013)."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import anyio
import pytest
from outbound_fixtures import StaticResolver
from test_web_open_handler import CHALLENGE, OPERATION_TOOLS, PLAIN, RENDERER, SHELL, Page, Rig, rig

from grenslan.config.service_config import ExecutionSettings
from grenslan.network.policy import NetworkPolicy
from grenslan.providers import contract as pc
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.search.retrieval import Retrieval, retrieve_results
from grenslan.service.admission import Admission
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, Invocation, ToolDispatcher
from grenslan.service.execution import CancelReason, InvocationCancellation
from grenslan.service.operation_tools import OperationResultsHandler, OperationStatusHandler
from grenslan.service.operations import OperationStore

from fixture_providers import FixtureBehavior
from search_fixtures import REGISTRY, Granted, d, searcher
from service_fixtures import EXECUTION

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
        call.cancellation.cancel(CancelReason.CANCELED)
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


# The web_search composition


SEARCHER = InvocationContext(
    "app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"web_search", "web_open", "artifact_get"})
)
SEARCH_ONLY = InvocationContext(
    "app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"web_search", "artifact_get"})
)


def discovered(*paths: str) -> FixtureBehavior:
    return FixtureBehavior(
        results=tuple(
            d(n, f"{ORIGIN}/{path}", title=path, snippet=f"snippet {path}") for n, path in enumerate(paths, 1)
        )
    )


async def searched(
    r: Rig, behavior: FixtureBehavior, caller: InvocationContext = SEARCHER, **arguments: Any
) -> dict[str, Any]:
    search = await searcher({"alpha": behavior}, retriever=r.handler)
    return await search(caller, **{"retrieve": {"max_sources": 3}, **arguments})


def ids(envelope: Mapping[str, Any]) -> list[str]:
    return [item["discovery_source_id"] for item in envelope["result"]["retrieved"]]


async def test_search_and_retrieve_completes_with_three_pages(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {name: page() for name in ("a", "b", "c", "d")})
        envelope = await searched(r, discovered("a", "b", "c", "d"))
    assert envelope["status"] == "completed", envelope["issues"]
    results = envelope["result"]["results"]
    assert len(results) == 4
    assert ids(envelope) == [result["source_id"] for result in results[:3]]
    for item in envelope["result"]["retrieved"]:
        assert "snippet" not in json.dumps(item)
        assert text_of(item)


@pytest.mark.gate("E-G05")
async def test_a_search_snippet_is_not_a_capture(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {name: page() for name in ("a", "b", "c")})
        envelope = await searched(r, discovered("a", "b", "c"))
    for result in envelope["result"]["results"]:
        assert result["snippet"].startswith("snippet ")
        assert "capture" not in result
        assert "captured_at" not in json.dumps(result)
    for item in envelope["result"]["retrieved"]:
        capture = item["retrieval"]["capture"]
        assert {"requested_url", "final_url", "captured_at", "method", "media_type", "cache_status"} <= set(capture)
        assert "snippet" not in json.dumps(item)


async def test_fewer_readable_pages_is_partial_with_one_reason(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page(), "b": Page(body=page("Gone."), status=404)})
        envelope = await searched(r, discovered("a", "b"))
    assert envelope["status"] == "partial"
    reasons = [issue for issue in envelope["issues"] if "pages could be read" in issue["message"]]
    assert len(reasons) == 1
    assert "results ran out" in reasons[0]["message"]
    assert [issue["item_index"] for issue in envelope["issues"] if "item_index" in issue] == [1]


async def test_caller_without_web_open_gets_results_and_access_restricted(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page()})
        envelope = await searched(r, discovered("a"), SEARCH_ONLY)
    assert envelope["status"] == "partial"
    assert len(envelope["result"]["results"]) == 1
    assert "retrieved" not in envelope["result"]
    assert [issue["code"] for issue in envelope["issues"]] == ["access_restricted"]
    assert r.site.requested == []


async def test_max_sources_above_the_batch_limit_is_reduced(tmp_path: Path) -> None:
    async with rig(tmp_path, retrieval={"max_batch_urls": 2}) as r:
        serve(r, {name: page() for name in ("a", "b", "c")})
        envelope = await searched(r, discovered("a", "b", "c"))
    assert len(envelope["result"]["retrieved"]) == 2
    messages = [issue["message"] for issue in envelope["issues"]]
    assert "max_sources was reduced to the configured maximum of 2 (retrieval.max_batch_urls)" in messages


async def test_output_limit_shares_text_before_dropping_results(tmp_path: Path) -> None:
    long = page("word " * 3000)
    async with rig(tmp_path) as r:
        serve(r, {name: long for name in ("a", "b", "c", "d")})
        envelope = await searched(r, discovered("a", "b", "c", "d"), execution={"max_output_bytes": 20_000})
    result = envelope["result"]
    assert len(json.dumps(result).encode()) <= 20_000
    assert len(result["results"]) == 4
    assert "omitted" not in result
    lengths = [len(text_of(item)) for item in result["retrieved"]]
    assert max(lengths) - min(lengths) <= 1
    assert all(0 < length < 15_000 for length in lengths)
    assert all("resource_limit" in codes(item) for item in result["retrieved"])


async def test_results_with_retrieved_items_are_never_dropped(tmp_path: Path) -> None:
    # The page read comes from the last result; the results before it are skipped as forbidden destinations.
    blocked = tuple(d(n, f"https://10.0.0.{n}/manual", title="x" * 200) for n in range(1, 9))
    behavior = FixtureBehavior(results=(*blocked, d(9, f"{ORIGIN}/a", title="a")))
    async with rig(tmp_path) as r:
        serve(r, {"a": page()})
        envelope = await searched(
            r, behavior, max_results=9, execution={"max_output_bytes": 2_500}, retrieve={"max_sources": 1}
        )
    result = envelope["result"]
    kept = {entry["source_id"] for entry in result["results"]}
    assert {item["discovery_source_id"] for item in result.get("retrieved", ())} <= kept
    assert result["retrieval_skipped"] == {"network_denied": 8}


async def test_unfit_items_drop_failed_attempts_first_and_release_artifacts(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": Page(body=page("Gone."), status=404), "b": page(), "c": page()})
        full = await searched(r, discovered("a", "b", "c"), retrieve={"max_sources": 2})
        one_item = json.loads(json.dumps(full["result"]))
        one_item["retrieved"] = [one_item["retrieved"][1]]
        for item in one_item["retrieved"]:
            item["retrieval"].pop("content", None)
        limit = len(json.dumps(one_item).encode()) + 400
        before = r.published()
        envelope = await searched(
            r, discovered("a", "b", "c"), retrieve={"max_sources": 2}, execution={"max_output_bytes": limit}
        )
        kept_artifacts = sum(len(item["retrieval"]["artifacts"]) for item in envelope["result"]["retrieved"])
        assert r.published() - before == kept_artifacts
    assert [item["requested_url"] for item in envelope["result"]["retrieved"]] == [f"{ORIGIN}/b"]
    assert envelope["status"] == "partial"
    assert any("2 retrieved item(s) were dropped" in issue["message"] for issue in envelope["issues"])


async def test_continuation_retrieves_from_its_own_page(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {name: page() for name in ("a", "b", "c", "d")})
        search = await searcher({"alpha": discovered("a", "b", "c", "d")}, retriever=r.handler)
        first = await search(SEARCHER, max_results=2, retrieve={"max_sources": 1})
        cursor = first["result"]["continuation"]
        second = await search(SEARCHER, max_results=2, cursor=cursor, retrieve={"max_sources": 2})
    assert [item["requested_url"] for item in first["result"]["retrieved"]] == [f"{ORIGIN}/a"]
    assert [item["requested_url"] for item in second["result"]["retrieved"]] == [f"{ORIGIN}/c", f"{ORIGIN}/d"]


async def test_retrieve_inside_an_async_operation(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {name: page() for name in ("a", "b", "c")})
        search = await searcher({"alpha": discovered("a", "b", "c")}, retriever=r.handler)
        handler = search.dispatcher._handlers["web_search"]
        settings = ExecutionSettings(**EXECUTION)
        admission = Admission(max_concurrent=4, max_per_application=4, max_waiting=8)
        store = OperationStore(
            settings, admission, policy=Granted(), work_timeout_seconds=10, max_output_bytes=1_048_576
        )
        caller = InvocationContext(
            "app-a",
            "user-1",
            "agent-1",
            "i-1",
            permissions=frozenset({"web_search", "web_open", "artifact_get", *OPERATION_TOOLS}),
        )
        dispatcher = ToolDispatcher(
            REGISTRY,
            handlers={
                "web_search": handler,
                "operation_status": OperationStatusHandler(store),
                "operation_results": OperationResultsHandler(store),
            },
            policy=Granted(),
            profile=frozenset({"web_search", *OPERATION_TOOLS}),
            max_request_bytes=65536,
            argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
            cancel_grace_seconds=0.5,
            admission=admission,
            max_wait_seconds=1.0,
            operations=store,
        )
        async with anyio.create_task_group() as group:
            await group.start(store.run)
            accepted = await dispatcher.invoke(
                "web_search",
                {"query": "944 head bolts", "retrieve": {"max_sources": 3}, "execution": {"mode": "async"}},
                caller,
                principal="principal-a",
            )
            assert accepted.envelope is not None
            assert accepted.envelope["status"] == "accepted", accepted.envelope
            operation_id = accepted.envelope["operation"]["operation_id"]
            with anyio.fail_after(10):
                while True:
                    status = await dispatcher.invoke("operation_status", {"operation_id": operation_id}, caller)
                    assert status.envelope is not None
                    if status.envelope["result"]["operation"]["state"] not in ("queued", "running"):
                        break
                    await anyio.sleep(0.01)
            results = await dispatcher.invoke("operation_results", {"operation_id": operation_id}, caller)
            group.cancel_scope.cancel()
    assert results.envelope is not None
    found = results.envelope["result"]
    assert found["operation"]["state"] == "completed"
    retrieved = found["output"]["result"]["retrieved"]
    assert [item["requested_url"] for item in retrieved] == [f"{ORIGIN}/{name}" for name in ("a", "b", "c")]


async def test_items_dropped_for_the_output_limit_are_not_a_shortfall(tmp_path: Path) -> None:
    # Both pages wanted were read; dropping items to fit the output says so itself, not that the results ran out.
    async with rig(tmp_path) as r:
        serve(r, {"a": Page(body=page("Gone."), status=404), "b": page(), "c": page()})
        envelope = await searched(
            r, discovered("a", "b", "c"), execution={"max_output_bytes": 2_500}, retrieve={"max_sources": 2}
        )
    messages = [issue["message"] for issue in envelope["issues"] if "item_index" not in issue]
    assert any("dropped to stay within the output limit" in message for message in messages), messages
    assert not any(message.startswith("only ") for message in messages), messages
    assert not any(issue["code"] == "retrieval_failed" for issue in envelope["issues"])


async def test_text_cut_to_the_cap_is_located_by_offset_and_marked_omitted(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page("x" * 25_000)})
        retrieval = await walk(r, found("a"), max_sources=1)
    (item,) = retrieval.items
    (entry,) = item["retrieval"]["content"]
    assert len(entry["text"]) == 16_000
    assert entry["locator"] == {"type": "offset", "character_range": {"start": 0, "end": 16_000}}
    assert item["retrieval"]["omitted"] is True


async def test_a_cut_page_keeps_its_offset_locator_through_the_search(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page("x" * 25_000)})
        envelope = await searched(r, discovered("a"), retrieve={"max_sources": 1})
    (item,) = envelope["result"]["retrieved"]
    (entry,) = item["retrieval"]["content"]
    assert entry["locator"]["type"] == "offset"
    assert item["retrieval"]["omitted"] is True


async def test_a_render_showing_only_a_placeholder_is_not_readable(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": SHELL, "b": page()})
        retrieval = await walk(r, found("a", "b"), max_sources=1)
    assert attempted(retrieval) == [f"{ORIGIN}/a", f"{ORIGIN}/b"]
    assert retrieval.items[0]["retrieval"]["capture"]["method"] == "browser"
    assert retrieval.readable_flags == [False, True]


async def test_a_render_with_enough_text_is_readable(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": SHELL, "b": page()})
        r.browser.text = WORDS
        retrieval = await walk(r, found("a", "b"), max_sources=1)
    assert attempted(retrieval) == [f"{ORIGIN}/a"]
    assert retrieval.readable_flags == [True]


async def test_search_without_artifact_access_returns_discovery_only(tmp_path: Path) -> None:
    caller = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({"web_search", "web_open"}))
    async with rig(tmp_path) as r:
        serve(r, {"a": page(), "b": page()})
        envelope = await searched(r, discovered("a", "b"), caller)
        assert envelope["status"] == "partial"
        assert "retrieved" not in envelope["result"]
        assert len(envelope["result"]["results"]) == 2
        assert [issue["code"] for issue in envelope["issues"]] == ["access_restricted"]
        assert r.site.requested == []


async def test_a_canceled_search_still_fits_its_output_limit(tmp_path: Path) -> None:
    gate = asyncio.Event()
    paths = [f"p{n}" for n in range(12)]
    # The first result, whose page is read, is itself larger than the output limit: only the general bound on the
    # results can make the answer fit.
    big = FixtureBehavior(
        results=tuple(
            d(n, f"{ORIGIN}/{path}", title="x" * (4_000 if n == 1 else 300)) for n, path in enumerate(paths, 1)
        )
    )
    async with rig(tmp_path) as r:
        serve(r, {"p0": page(), "p1": Page(body=page(), gate=gate)})
        search = await searcher({"alpha": big}, retriever=r.handler)
        cancellation = InvocationCancellation()
        running = asyncio.create_task(
            search(
                SEARCHER,
                cancellation=cancellation,
                max_results=12,
                execution={"max_output_bytes": 3_000},
                retrieve={"max_sources": 3},
            )
        )
        while f"{ORIGIN}/p1" not in r.site.requested:
            await asyncio.sleep(0.005)
        cancellation.cancel(CancelReason.CANCELED)
        envelope = await running
    assert envelope["status"] == "cancelled"
    assert len(json.dumps(envelope["result"], ensure_ascii=False).encode()) <= 3_000


async def test_full_temporary_storage_is_an_ordinary_failed_attempt(tmp_path: Path) -> None:
    full = pc.Issue("resource_limit", "temporary storage is full", retryable=False)
    async with rig(tmp_path) as r:
        serve(r, {"a": Page(body=None, outcome="failed", issues=(full,)), "b": page()})
        retrieval = await walk(r, found("a", "b"), max_sources=1)
    assert attempted(retrieval) == [f"{ORIGIN}/a", f"{ORIGIN}/b"]
    assert retrieval.readable == 1
    assert retrieval.stop is None


async def test_cache_only_walk_ignores_an_exhausted_allowance(tmp_path: Path) -> None:
    async with rig(tmp_path, cached=True) as r:
        serve(r, {"a": page(), "b": page()})
        await walk(r, found("a", "b"), max_sources=2)
        before = list(r.site.requested)
        call = search_call(freshness="cache_only")
        retrieval = await walk(r, found("a", "b"), call=call, max_sources=2, download=0)
    assert retrieval.readable == 2
    assert r.site.requested == before


async def test_a_page_cut_on_the_last_share_reports_the_deadline(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page(), "hung": Page(body=page(), gate=asyncio.Event())})
        retrieval = await walk(r, found("a", "hung"), max_sources=2, seconds=1.0)
    assert retrieval.items[-1]["status"] == "timed_out"
    assert retrieval.stop == "deadline"


async def test_too_little_text_is_named_on_the_item(tmp_path: Path) -> None:
    async with rig(tmp_path) as r:
        serve(r, {"a": page("Loading the manual...").replace(b"<body>", b"<body><script>x()</script>"), "b": page()})
        retrieval = await walk(r, found("a", "b"), call=search_call(PLAIN), max_sources=1)
    first = retrieval.items[0]
    assert retrieval.readable_flags[0] is False
    (short,) = [issue for issue in first["issues"] if issue["code"] == "extraction_failed"]
    assert "21" in short["message"]
    assert "200" in short["message"]


# Relationships


@pytest.mark.gate("I-G02")
async def test_retrieved_results_of_the_same_page_name_each_other(tmp_path: Path) -> None:
    """Identical originals are ``identical_bytes``; different bytes ending at one final URL are ``duplicate_url``;
    a unique page, and a result whose retrieval failed, are not marked (TC-013 Relationships)."""
    async with rig(tmp_path) as r:
        serve(
            r,
            {
                "a": page("Same article " * 20),
                "b": page("Same article " * 20),
                "c": Page(body=page("First copy " * 20), final_url=f"{ORIGIN}/moved"),
                "d": Page(body=page("Second copy " * 20), final_url=f"{ORIGIN}/moved"),
                "e": page(),
                "f": Page(body=None, outcome="failed", issues=(pc.Issue("network_error", "reset", True),)),
            },
        )
        envelope = await searched(r, discovered("a", "b", "c", "d", "e", "f"), retrieve={"max_sources": 6})
    by_url = {result["url"].rsplit("/", 1)[1]: result for result in envelope["result"]["results"]}
    source = {name: result["source_id"] for name, result in by_url.items()}
    assert by_url["a"]["relationship"] == by_url["b"]["relationship"] == "identical_bytes"
    assert by_url["a"]["related_source_ids"] == [source["b"]]
    assert by_url["b"]["related_source_ids"] == [source["a"]]
    assert by_url["c"]["relationship"] == by_url["d"]["relationship"] == "duplicate_url"
    assert by_url["c"]["related_source_ids"] == [source["d"]]
    for name in ("e", "f"):
        assert "relationship" not in by_url[name]
        assert "related_source_ids" not in by_url[name]
    # Marking changes neither the order nor the attribution of the results.
    assert [result["url"].rsplit("/", 1)[1] for result in envelope["result"]["results"]] == list("abcdef")
