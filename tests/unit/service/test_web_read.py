"""``web_read``: bounded pages of a capture's text, with its capture on every page (TC-017, TC-051, T-489)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, LIFETIME_SECONDS, NO_FETCH, OTHER_USER, Harness, make_harness
from inspect_support import DETAILS, DOCUMENT, INTRO, Worker, call, codes, inspection, original

from grenslan.contracts.envelope import Status
from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import Block, Document
from grenslan.extraction.representation import Representation
from grenslan.service.web_inspect import DEFAULT_READ_CHARS, WebReadHandler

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


async def reader(h: Harness, **options: Any) -> WebReadHandler:
    return WebReadHandler(await inspection(h, **options))


def long_document(blocks: int = 30, size: int = 1000, text: str = "x") -> Document:
    return Document("text", {}, tuple(Block("paragraph", text * size) for _ in range(blocks)), (), (), (), False)


def joined(outcome: Any) -> str:
    return "".join(item["text"] for item in outcome.result["content"])


async def test_a_whole_read_carries_the_capture_and_names_the_text_artifact(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    outcome = await call(await reader(harness), "web_read", resource_uri=uri)
    assert outcome.status is Status.COMPLETED
    result = outcome.result
    assert result["capture"] == harness.store.capture_of(APP_A, uri.rsplit("/", 1)[1])
    assert joined(outcome) == Representation.of(DOCUMENT).text.replace("\n\n", "")
    first, *rest = result["content"]
    assert first["artifact"]["representation"] == "text"
    assert first["artifact"]["parent_artifact_ids"] == [uri.rsplit("/", 1)[1]]
    assert all("artifact" not in item for item in rest)
    assert first["processing"]["provider"] == "text"
    assert "continuation" not in result
    assert "omitted" not in result


@pytest.mark.parametrize(
    ("selector", "expected"),
    [({"heading": "Details"}, "Details" + DETAILS), ({"character_range": {"start": 7, "end": 12}}, INTRO[:5])],
)
async def test_selectors_narrow_the_read(
    harness: Harness, worker: Worker, selector: dict[str, Any], expected: str
) -> None:
    uri = await original(harness)
    outcome = await call(await reader(harness), "web_read", resource_uri=uri, **selector)
    assert outcome.status is Status.COMPLETED
    assert joined(outcome) == expected


async def test_a_section_from_a_locator_reads_that_section(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    handler = await reader(harness)
    whole = await call(handler, "web_read", resource_uri=uri)
    section = whole.result["content"][3]["locator"]["section"]
    outcome = await call(handler, "web_read", resource_uri=uri, section=section)
    assert joined(outcome) == "Details" + DETAILS


async def test_a_selector_the_format_lacks_is_an_invalid_request(harness: Harness, worker: Worker) -> None:
    worker.document = long_document(2, 10)
    uri = await original(harness, b"plain", media_type="text/plain")
    outcome = await call(await reader(harness), "web_read", resource_uri=uri, heading="Nope")
    assert outcome.status is Status.FAILED
    assert codes(outcome) == ["invalid_request"]


async def test_the_default_length_pages_through_the_whole_text(harness: Harness, worker: Worker) -> None:
    worker.document = long_document()
    uri = await original(harness, b"plain", media_type="text/plain")
    handler = await reader(harness)
    text = Representation.of(worker.document).text
    first = await call(handler, "web_read", resource_uri=uri)
    assert first.status is Status.COMPLETED
    assert first.result["omitted"] is True
    assert len(joined(first)) == DEFAULT_READ_CHARS
    pages, token = [first], first.result["continuation"]
    while token is not None:
        page = await call(handler, "web_read", resource_uri=uri, continuation=token)
        assert page.status is Status.COMPLETED
        assert page.result["capture"] == first.result["capture"]
        assert page.result["content"][0]["artifact"] == first.result["content"][0]["artifact"]
        pages.append(page)
        token = page.result.get("continuation")
    assert "".join(joined(page) for page in pages) == text.replace("\n\n", "")
    assert len(worker.calls) == 1


async def test_a_caller_output_limit_is_the_callers_bound(harness: Harness, worker: Worker) -> None:
    worker.document = long_document()
    uri = await original(harness, b"plain", media_type="text/plain")
    outcome = await call(await reader(harness), "web_read", resource_uri=uri, execution={"max_output_bytes": 5000})
    assert outcome.status is Status.COMPLETED
    assert outcome.result["omitted"] is True
    assert "continuation" in outcome.result
    assert 0 < len(joined(outcome)) < DEFAULT_READ_CHARS


@pytest.mark.gate("E-G06")
async def test_an_operator_output_limit_is_disclosed(harness: Harness, worker: Worker) -> None:
    worker.document = long_document()
    uri = await original(harness, b"plain", media_type="text/plain")
    outcome = await call(await reader(harness, limits={"max_output_bytes": 5000}), "web_read", resource_uri=uri)
    assert outcome.status is Status.PARTIAL
    assert codes(outcome) == ["resource_limit"]
    assert "continuation" in outcome.result


async def test_escaped_text_fits_the_output_limit(harness: Harness, worker: Worker) -> None:
    worker.document = long_document(4, 2000, '"\\é😀\t')
    uri = await original(harness, b"plain", media_type="text/plain")
    outcome = await call(await reader(harness), "web_read", resource_uri=uri, execution={"max_output_bytes": 3000})
    assert len(json.dumps(outcome.result, ensure_ascii=False).encode()) <= 3000
    assert joined(outcome)


@pytest.mark.gate("E-G06")
async def test_a_truncated_document_is_partial(harness: Harness, worker: Worker) -> None:
    worker.document = Document("text", {}, (Block("paragraph", "kept"),), (), (), (), True)
    uri = await original(harness, b"plain", media_type="text/plain")
    outcome = await call(await reader(harness), "web_read", resource_uri=uri)
    assert outcome.status is Status.PARTIAL
    assert codes(outcome) == ["resource_limit"]
    assert joined(outcome) == "kept"


async def test_a_range_past_the_end_is_an_empty_read(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    outcome = await call(
        await reader(harness), "web_read", resource_uri=uri, character_range={"start": 5000, "end": 6000}
    )
    assert outcome.status is Status.COMPLETED
    assert outcome.result["content"] == []


@pytest.mark.gate("E-G07")
async def test_a_context_that_may_not_fetch_artifacts_is_refused_first(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    outcome = await call(await reader(harness), "web_read", NO_FETCH, resource_uri=uri)
    assert outcome.status is Status.FAILED
    assert codes(outcome) == ["access_restricted"]
    assert worker.calls == []


@pytest.mark.gate("E-G07")
async def test_unknown_foreign_and_released_artifacts_are_not_found(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    handler = await reader(harness)
    unknown = await call(handler, "web_read", resource_uri="grenslan://artifacts/art_nothing")
    foreign = await call(handler, "web_read", OTHER_USER, resource_uri=uri)
    harness.store.release(APP_A, uri.rsplit("/", 1)[1])
    released = await call(handler, "web_read", resource_uri=uri)
    for outcome in (unknown, foreign, released):
        assert outcome.status is Status.FAILED
        assert codes(outcome) == ["not_found"]
    assert worker.calls == []


@pytest.mark.gate("E-G07")
async def test_another_applications_capture_and_token_are_refused(harness: Harness, worker: Worker) -> None:
    handler, uri, token = await token_for(harness, worker)
    parsed = len(worker.calls)
    capture = await call(handler, "web_read", APP_B, resource_uri=uri)
    continued = await call(handler, "web_read", APP_B, resource_uri=uri, continuation=token)
    assert capture.status is Status.FAILED
    assert codes(capture) == ["not_found"]
    assert continued.status is Status.FAILED
    assert codes(continued) == ["invalid_request"]
    assert continued.issues[0].message == REFUSED_MESSAGE
    assert len(worker.calls) == parsed


@pytest.mark.gate("E-G07")
async def test_an_expired_capture_is_reported_and_never_reacquired(harness: Harness, worker: Worker) -> None:
    uri = await original(harness)
    harness.clock.advance(LIFETIME_SECONDS)
    outcome = await call(await reader(harness), "web_read", resource_uri=uri)
    assert outcome.status is Status.FAILED
    assert codes(outcome) == ["artifact_expired"]


async def token_for(harness: Harness, worker: Worker) -> tuple[WebReadHandler, str, str]:
    worker.document = long_document()
    uri = await original(harness, b"plain", media_type="text/plain")
    handler = await reader(harness)
    first = await call(handler, "web_read", resource_uri=uri)
    return handler, uri, first.result["continuation"]


@pytest.mark.gate("E-G07")
@pytest.mark.parametrize(
    ("context", "arguments"),
    [
        (APP_A, {"continuation": "cnt_forged"}),
        (OTHER_USER, {}),
        (APP_A, {"max_chars": 7}),
    ],
)
async def test_tokens_outside_their_scope_are_refused_alike(
    harness: Harness, worker: Worker, context: Any, arguments: dict[str, Any]
) -> None:
    handler, uri, token = await token_for(harness, worker)
    outcome = await call(handler, "web_read", context, resource_uri=uri, **{"continuation": token, **arguments})
    assert outcome.status is Status.FAILED
    assert codes(outcome) == ["invalid_request"]
    assert outcome.issues[0].message == REFUSED_MESSAGE


@pytest.mark.gate("E-G07")
async def test_a_token_for_an_ended_representation_is_refused(harness: Harness, worker: Worker) -> None:
    handler, uri, token = await token_for(harness, worker)
    first = await call(handler, "web_read", resource_uri=uri, max_chars=5)
    structured = first.result["content"][0]["artifact"]["artifact_id"]
    # The text and structured records end; the next use derives new ones from the original.
    for record in list(harness.store._live.values()):
        if record.representation != "original":
            harness.store.release(APP_A, record.artifact_id)
    assert structured not in harness.store._live
    parsed = len(worker.calls)
    outcome = await call(handler, "web_read", resource_uri=uri, continuation=token)
    assert codes(outcome) == ["invalid_request"]
    assert outcome.issues[0].message == REFUSED_MESSAGE
    # Refused before anything is derived again.
    assert len(worker.calls) == parsed


@pytest.mark.gate("E-G07")
async def test_an_expired_token_is_refused(harness: Harness, worker: Worker) -> None:
    worker.document = long_document()
    uri = await original(harness, b"plain", media_type="text/plain")
    handler = await reader(harness, lifetime=60)
    token = (await call(handler, "web_read", resource_uri=uri)).result["continuation"]
    harness.clock.advance(60)
    outcome = await call(handler, "web_read", resource_uri=uri, continuation=token)
    assert codes(outcome) == ["invalid_request"]
    assert outcome.issues[0].message == REFUSED_MESSAGE


@pytest.mark.parametrize("max_chars", [10**3000, 10**300])
async def test_a_huge_max_chars_reads_what_there_is(harness: Harness, worker: Worker, max_chars: int) -> None:
    worker.document = long_document(60, 1000)
    uri = await original(harness, b"plain", media_type="text/plain")
    outcome = await call(
        await reader(harness, limits={"max_output_bytes": 50_000}), "web_read", resource_uri=uri, max_chars=max_chars
    )
    assert outcome.status is Status.PARTIAL
    assert codes(outcome) == ["resource_limit"]
    size = len(json.dumps(outcome.result, ensure_ascii=False).encode())
    # The largest page that fits: within one more block piece of the limit.
    assert 50_000 - 1_600 < size <= 50_000
