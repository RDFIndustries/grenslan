"""Downloaded files published as originals of a capture of their own, under the call's download budget (R-G10)."""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from artifact_support import ARTIFACT_SCHEMA, Harness, make_harness
from jsonschema import Draft202012Validator, FormatChecker

from grenslan.contracts.envelope import IssueCode
from grenslan.contracts.registry import PACKAGED_REGISTRY
from grenslan.providers import contract as pc
from grenslan.service.artifacts import ARTIFACT_TOOL
from grenslan.service.browser_capture import StagingRefused
from grenslan.service.browser_downloads import DownloadStaging
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import InvocationBudget

PAGE = "https://example.test/page"
FILE = "https://example.test/files/a.bin"
CONTEXT = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
DESCRIPTION = "a file downloaded in browser session s-1"


def _schema(definition: str) -> Draft202012Validator:
    document = json.loads(PACKAGED_REGISTRY.read_text(encoding="utf-8"))
    schema = {"$schema": document["$schema"], "$defs": document["$defs"], **document["$defs"][definition]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


DOWNLOAD_SCHEMA = _schema("BrowserDownload")


async def chunked(*pieces: bytes) -> AsyncIterator[bytes]:
    for piece in pieces:
        yield piece


def invocation() -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8),
        tool="browser_interact",
        arguments={},
        context=CONTEXT,
        principal="principal-a",
    )


def staging(harness: Harness, *, budget: int = 1000, max_files: int = 8, page_url: str = PAGE) -> DownloadStaging:
    return DownloadStaging(
        harness.store,
        invocation(),
        budget=InvocationBudget(deadline=1e12, download_bytes=budget, output_bytes=1),
        max_files=max_files,
        page_url=page_url,
        description=DESCRIPTION,
        browser_session_id="bs_1",
        page_state_id="ps_1",
    )


async def stage(
    staged: DownloadStaging,
    *pieces: bytes,
    final_url: str = FILE,
    generated_by_page: bool = False,
    filename: str | None = None,
    media_type: str = "application/octet-stream",
) -> pc.StagedResource:
    return await staged.stage_download(
        chunked(*pieces),
        media_type=media_type,
        requested_url=final_url,
        final_url=final_url,
        generated_by_page=generated_by_page,
        filename=filename,
    )


def listed(*resources: pc.StagedResource) -> tuple[pc.BrowserDownload, ...]:
    return tuple(pc.BrowserDownload(FILE, FILE, "2026-12-06T00:00:00Z", resource, True) for resource in resources)


def live_files(harness: Harness) -> list[Path]:
    return sorted(harness.directory.iterdir())


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return make_harness(tmp_path)


async def test_each_download_is_its_own_capture(harness: Harness) -> None:
    staged = staging(harness)
    first = await stage(staged, b"one")
    second = await stage(staged, b"two")
    items, issues = staged.reconcile(listed(first, second), provider_id="p")
    assert issues == ()
    one, two = items
    assert one["capture"]["capture_id"] != two["capture"]["capture_id"]
    assert one["capture"]["source_id"] == two["capture"]["source_id"]
    assert one["artifact"]["capture_id"] == one["capture"]["capture_id"]
    assert two["artifact"]["capture_id"] == two["capture"]["capture_id"]
    assert one["artifact"]["representation"] == "original"
    assert one["artifact"]["metadata"] == {"description": DESCRIPTION}
    assert "retrieval_conditions" not in one["capture"]
    assert one["capture"]["cache_status"] == "live"
    assert one["capture"]["media_type"] == "application/octet-stream"
    await harness.store.shutdown(drain_seconds=0)


async def test_a_reconciled_download_matches_the_public_schema(harness: Harness) -> None:
    staged = staging(harness)
    resource = await stage(staged, b"data", filename="report.pdf", media_type="application/pdf")
    (item,), issues = staged.reconcile(listed(resource), provider_id="p")
    assert issues == ()
    errors = [error.message for error in DOWNLOAD_SCHEMA.iter_errors(item)]
    assert not errors, errors
    assert not list(ARTIFACT_SCHEMA.iter_errors(item["artifact"]))
    assert item["artifact"]["media_type"] == "application/pdf"
    assert item["capture"]["media_type"] == "application/pdf"
    assert item["artifact"]["metadata"] == {"description": DESCRIPTION, "filename": "report.pdf"}
    await harness.store.shutdown(drain_seconds=0)


async def test_a_page_generated_download_carries_the_condition(harness: Harness) -> None:
    staged = staging(harness)
    resource = await stage(staged, b"blob", final_url=PAGE, generated_by_page=True)
    (item,), _ = staged.reconcile(listed(resource), provider_id="p")
    capture = item["capture"]
    assert capture["retrieval_conditions"] == ["generated_by_page"]
    assert capture["requested_url"] == capture["final_url"] == PAGE
    await harness.store.shutdown(drain_seconds=0)


async def test_a_page_generated_download_at_another_url_is_refused(harness: Harness) -> None:
    staged = staging(harness)
    with pytest.raises(StagingRefused):
        await stage(staged, b"blob", final_url="https://example.test/other", generated_by_page=True)
    assert live_files(harness) == []
    assert len(staged.issues) == 1
    await harness.store.shutdown(drain_seconds=0)


async def test_the_budget_caps_each_file_and_the_total(harness: Harness) -> None:
    staged = staging(harness, budget=10)
    first = await stage(staged, b"123456")
    with pytest.raises(StagingRefused):
        await stage(staged, b"12", b"3456")
    (item,), _ = staged.reconcile(listed(first), provider_id="p")
    (issue,) = staged.issues
    assert issue.code is IssueCode.RESOURCE_LIMIT
    assert issue.message == "a download was not kept: it is larger than the download limit of 10 bytes"
    assert len(live_files(harness)) == 1
    assert harness.budget.used == 6
    assert item["artifact"]["size_bytes"] == 6
    await harness.store.shutdown(drain_seconds=0)


async def test_the_file_after_max_files_is_refused_once(harness: Harness) -> None:
    staged = staging(harness, max_files=2)
    await stage(staged, b"a")
    await stage(staged, b"b")
    for _ in range(2):
        with pytest.raises(StagingRefused):
            await stage(staged, b"c")
    (issue,) = staged.issues
    assert issue.code is IssueCode.RESOURCE_LIMIT
    assert issue.message == "more than 2 downloads were started by one action; the rest were not kept"
    assert len(live_files(harness)) == 2
    await harness.store.shutdown(drain_seconds=0)


async def test_unlisted_downloads_are_released_on_reconcile(harness: Harness) -> None:
    staged = staging(harness)
    first = await stage(staged, b"one")
    await stage(staged, b"two")
    third = await stage(staged, b"three")
    items, _ = staged.reconcile(listed(third, first), provider_id="p")
    assert [item["artifact"]["size_bytes"] for item in items] == [5, 3]
    assert len(live_files(harness)) == 2
    assert harness.budget.used == 8
    await harness.store.shutdown(drain_seconds=0)


async def test_release_all_releases_everything_published(harness: Harness) -> None:
    staged = staging(harness)
    await stage(staged, b"one")
    await stage(staged, b"two")
    staged.release_all()
    assert live_files(harness) == []
    assert harness.budget.used == 0
    with pytest.raises(StagingRefused):
        await stage(staged, b"late")
    await harness.store.shutdown(drain_seconds=0)


async def test_plain_stage_is_refused(harness: Harness) -> None:
    staged = staging(harness)
    with pytest.raises(StagingRefused):
        await staged.stage(chunked(b"x"), "application/octet-stream")
    assert live_files(harness) == []
    await harness.store.shutdown(drain_seconds=0)


async def test_no_store_records_that_nothing_is_published() -> None:
    staged = DownloadStaging(
        None,
        invocation(),
        budget=InvocationBudget(deadline=1e12, download_bytes=10, output_bytes=1),
        max_files=2,
        page_url=PAGE,
        description=DESCRIPTION,
        browser_session_id="bs_1",
        page_state_id="ps_1",
    )
    for _ in range(2):
        with pytest.raises(StagingRefused):
            await stage(staged, b"x")
    (issue,) = staged.issues
    assert issue.code is IssueCode.ARTIFACT_UNAVAILABLE


async def test_a_failing_transfer_is_recorded_refused_and_publishes_nothing(harness: Harness) -> None:
    async def failing() -> AsyncIterator[bytes]:
        yield b"partial"
        raise ConnectionError("worker went away")

    staged = staging(harness)
    with pytest.raises(StagingRefused) as refused:
        await staged.stage_download(
            failing(),
            media_type="application/octet-stream",
            requested_url=FILE,
            final_url=FILE,
            generated_by_page=False,
            filename=None,
        )
    assert isinstance(refused.value.__cause__, ConnectionError)
    (issue,) = staged.issues
    assert issue.code is IssueCode.EXTRACTION_FAILED
    assert "worker" not in issue.message
    assert live_files(harness) == []
    await harness.store.shutdown(drain_seconds=0)


async def test_a_download_without_an_http_address_is_refused_and_its_stream_closed(harness: Harness) -> None:
    closed = []

    async def pieces() -> AsyncIterator[bytes]:
        try:
            yield b"data"
        finally:
            closed.append(True)

    generator = pieces()
    await anext(generator)  # started, so closing it runs its cleanup
    staged = staging(harness)
    with pytest.raises(StagingRefused):
        await staged.stage_download(
            generator,
            media_type="application/octet-stream",
            requested_url="blob:https://example.test/1",
            final_url="blob:https://example.test/1",
            generated_by_page=False,
            filename=None,
        )
    assert closed == [True]
    (issue,) = staged.issues
    assert issue.code is IssueCode.RETRIEVAL_FAILED
    assert "blob" not in issue.message
    assert live_files(harness) == []
    await harness.store.shutdown(drain_seconds=0)
