"""``web_find``: literal matches with locators ``web_read`` resolves, and honest coverage (TC-017, TC-028, T-404)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, make_harness
from inspect_support import INTRO, Worker, call, codes, inspection, original

from grenslan.contracts.envelope import Status
from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import Block, Document
from grenslan.service.web_inspect import WebFindHandler, WebReadHandler

REFUSED_MESSAGE = "the continuation is unknown, expired or does not match this request"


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


def paragraphs(*texts: str, truncated: bool = False) -> Document:
    return Document("text", {}, tuple(Block("paragraph", text) for text in texts), (), (), (), truncated)


async def finder(h: Harness, **options: Any) -> WebFindHandler:
    return WebFindHandler(await inspection(h, **options))


async def test_find_is_case_insensitive_by_default_and_reports_the_text_found(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    handler = await finder(harness)
    found = await call(handler, "web_find", resource_uri=uri, query="WATER")
    assert found.status is Status.COMPLETED
    assert [match["text"] for match in found.result["matches"]] == ["Water", "water"]
    exact = await call(handler, "web_find", resource_uri=uri, query="WATER", case_sensitive=True)
    assert exact.result["matches"] == []
    assert exact.result["coverage"]["complete"] is True


async def test_context_stays_within_the_block(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    found = await call(await finder(harness), "web_find", resource_uri=uri, query="rivers", context_chars=6)
    (match,) = found.result["matches"]
    assert match["context_before"] == "hill. "
    assert match["context_after"] == " carry"
    first = await call(await finder(harness), "web_find", resource_uri=uri, query="water runs", context_chars=50)
    assert "context_before" not in first.result["matches"][0]


async def test_a_found_locator_reads_back_the_same_text(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    shared = await inspection(harness)
    found = await call(WebFindHandler(shared), "web_find", resource_uri=uri, query="cycle")
    (match,) = found.result["matches"]
    read = await call(
        WebReadHandler(shared), "web_read", resource_uri=uri, character_range=match["locator"]["character_range"]
    )
    assert read.result["content"][0]["text"] == match["text"]


async def test_no_match_over_the_whole_text_is_complete(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    found = await call(await finder(harness), "web_find", resource_uri=uri, query="glacier")
    assert found.status is Status.COMPLETED
    assert found.result["matches"] == []
    assert found.result["coverage"]["complete"] is True
    assert found.result["coverage"]["inspected"] == [{"type": "whole"}]
    assert "continuation" not in found.result


async def test_a_chain_of_pages_covers_the_whole_text(harness: Harness, worker: Worker) -> None:
    worker.document = paragraphs("one fish", "two fish", "red fish", "blue whale")
    uri = await original(harness, b"plain", media_type="text/plain")
    handler = await finder(harness)
    first = await call(handler, "web_find", resource_uri=uri, query="fish", max_matches=2)
    assert first.status is Status.COMPLETED
    assert len(first.result["matches"]) == 2
    assert first.result["omitted"] is True
    assert first.result["coverage"]["complete"] is False
    (omitted,) = first.result["coverage"]["omitted"]
    assert omitted["type"] == "offset"
    second = await call(
        handler, "web_find", resource_uri=uri, query="fish", max_matches=2, continuation=first.result["continuation"]
    )
    assert [match["text"] for match in second.result["matches"]] == ["fish"]
    assert second.result["coverage"]["complete"] is True
    assert second.result["coverage"]["inspected"] == [{"type": "whole"}]
    assert "continuation" not in second.result


async def test_a_last_page_with_no_match_still_proves_absence(harness: Harness, worker: Worker) -> None:
    worker.document = paragraphs("fish", "fish", "nothing here")
    uri = await original(harness, b"plain", media_type="text/plain")
    handler = await finder(harness)
    first = await call(handler, "web_find", resource_uri=uri, query="fish", max_matches=1)
    last = await call(
        handler, "web_find", resource_uri=uri, query="fish", max_matches=1, continuation=first.result["continuation"]
    )
    assert last.result["matches"] == [{"text": "fish", "locator": last.result["matches"][0]["locator"]}]
    assert last.result["coverage"]["complete"] is True


@pytest.mark.gate("E-G04")
async def test_a_truncated_document_never_proves_absence(harness: Harness, worker: Worker) -> None:
    worker.document = paragraphs("kept", truncated=True)
    uri = await original(harness, b"plain", media_type="text/plain")
    found = await call(await finder(harness), "web_find", resource_uri=uri, query="lost")
    assert found.status is Status.PARTIAL
    assert codes(found) == ["resource_limit"]
    assert found.result["coverage"]["complete"] is False
    assert "description" in found.result["coverage"]


async def test_requests_over_the_bounds_are_lowered_and_disclosed(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    found = await call(
        await finder(harness, max_items=5),
        "web_find",
        resource_uri=uri,
        query="water",
        max_matches=50,
        context_chars=5000,
    )
    assert found.status is Status.PARTIAL
    assert codes(found) == ["resource_limit", "resource_limit"]
    messages = " ".join(issue.message for issue in found.issues)
    assert "max_matches" in messages
    assert "context_chars" in messages


@pytest.mark.gate("E-G04")
async def test_regex_is_unsupported_and_reads_nothing(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    found = await call(await finder(harness), "web_find", resource_uri=uri, query="w.*r", match_mode="regex")
    assert found.status is Status.FAILED
    assert codes(found) == ["unsupported_capability"]
    assert worker.calls == []


async def test_a_long_query_is_an_invalid_request(harness: Harness, worker: Worker) -> None:
    issues = (await finder(harness)).semantic_issues({"resource_uri": "grenslan://artifacts/a", "query": "q" * 1001})
    assert [issue.code.value for issue in issues] == ["invalid_request"]


@pytest.mark.gate("E-G07")
async def test_a_read_token_is_refused_by_find(harness: Harness, worker: Worker) -> None:
    worker.document = paragraphs(*["x" * 1000] * 30)
    uri = await original(harness, b"plain", media_type="text/plain")
    shared = await inspection(harness)
    token = (await call(WebReadHandler(shared), "web_read", resource_uri=uri)).result["continuation"]
    found = await call(WebFindHandler(shared), "web_find", resource_uri=uri, query="x", continuation=token)
    assert codes(found) == ["invalid_request"]
    assert found.issues[0].message == REFUSED_MESSAGE


async def test_intro_is_found_once(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    found = await call(await finder(harness), "web_find", resource_uri=uri, query=INTRO)
    assert len(found.result["matches"]) == 1
