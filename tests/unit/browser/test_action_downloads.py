"""A browser session's downloads: which an action owns, how long they are waited for, and how they are kept.

These tests need no browser: a stand-in download answers ``failure()`` when the
test lets it, and streams its bytes through a stand-in private artifact.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, cast

from download_fakes import FakeDownload, Staging

from grenslan.browser.downloads import (
    ABANDONED_MESSAGE,
    LATE_MESSAGE,
    LIMIT_MESSAGE,
    STREAM_MESSAGE,
    TIMEOUT_MESSAGE,
    UNSTAGED_MESSAGE,
    ActionDownloads,
    RequestLog,
)
from grenslan.providers.contract import Issue, StagedResource

PAGE = "https://allowed.test/report"


def _answer(spent: bool) -> Callable[[], Awaitable[bool]]:
    async def answer() -> bool:
        return spent

    return answer


def collector(tmp_path: Path, *, max_files: int = 8, spent: bool = False) -> ActionDownloads:
    return ActionDownloads(max_files=max_files, watch_directory=tmp_path, egress_spent=_answer(spent))


def own(subject: ActionDownloads, download: FakeDownload, **facts: Any) -> None:
    arguments: dict[str, Any] = {"page_url": PAGE, "requested_url": None, "content_type": None, **facts}
    subject.on_download(cast(Any, download), **arguments)


async def drained() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_downloads_in_the_window_belong_to_the_action(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    first, second = FakeDownload(f"{PAGE}.pdf", b"one"), FakeDownload("https://allowed.test/b.csv", b"two")
    own(subject, first)
    own(subject, second)
    subject.close_window()
    first.complete()
    second.complete()
    staging = Staging()
    kept, issues = await subject.finish(staging, time.monotonic() + 5)
    assert issues == ()
    assert [download.original.handle for download in kept] == ["stg_1", "stg_2"]
    assert [entry["data"] for entry in staging.staged] == [b"one", b"two"]
    assert all(download.complete for download in kept)
    await subject.settle()
    assert first.deleted
    assert second.deleted
    assert not first.canceled
    assert all(stream.destroyed for stream in first._artifact.streams)


async def test_a_download_after_the_window_is_late_and_reported_next(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    subject.close_window()
    late = FakeDownload("https://late.test:8443/secret/path/file.zip?token=1")
    own(subject, late)
    await subject.settle()
    assert late.canceled
    assert late.deleted
    assert subject.owned == 0
    assert subject.drain_late() == (Issue("access_restricted", LATE_MESSAGE.format(origins="https://late.test:8443")),)
    assert subject.drain_late() == ()


async def test_a_download_before_any_action_is_late(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    blob = FakeDownload("blob:https://page.test/5b9e")
    own(subject, blob)
    own(subject, FakeDownload("data:text/plain,secret"))
    await subject.settle()
    assert blob.canceled
    assert blob.deleted
    (issue,) = subject.drain_late()
    assert issue.code == "access_restricted"
    assert "2 downloads" in issue.message
    assert "https://page.test" in issue.message
    assert "data" in issue.message
    assert "5b9e" not in issue.message
    assert "secret" not in issue.message


async def test_more_than_max_files_are_canceled(tmp_path: Path) -> None:
    subject = collector(tmp_path, max_files=2)
    subject.open(max_bytes=1000)
    downloads = [FakeDownload(f"https://allowed.test/{n}") for n in range(4)]
    for download in downloads:
        own(subject, download)
    subject.close_window()
    for download in downloads[:2]:
        download.complete()
    kept, issues = await subject.finish(Staging(), time.monotonic() + 5)
    await subject.settle()
    assert len(kept) == 2
    assert [issue.code for issue in issues] == ["resource_limit"]
    assert all(download.canceled and download.deleted for download in downloads[2:])


async def test_a_download_completing_at_the_deadline_is_listed_or_released(tmp_path: Path) -> None:
    for _ in range(20):
        subject = collector(tmp_path)
        subject.open(max_bytes=1000)
        download = FakeDownload(f"{PAGE}.pdf")
        own(subject, download)
        subject.close_window()
        end = time.monotonic() + 0.05
        asyncio.get_running_loop().call_at(end, download.complete)
        staging = Staging()
        kept, issues = await subject.finish(staging, end)
        await subject.settle()
        if kept:
            assert issues == ()
            assert len(staging.staged) == 1
        else:
            assert issues == (Issue("timeout", TIMEOUT_MESSAGE),)
            assert staging.staged == []
        assert download.deleted


async def test_a_download_still_running_at_the_deadline_is_canceled_and_deleted(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    own(subject, download)
    started = time.monotonic()
    kept, issues = await subject.finish(Staging(), started + 0.1)
    await subject.settle()
    assert time.monotonic() - started < 1
    assert kept == ()
    assert issues == (Issue("timeout", TIMEOUT_MESSAGE),)
    assert download.canceled
    assert download.deleted


async def test_a_staging_that_runs_past_the_deadline_keeps_nothing(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    download.complete()
    own(subject, download)
    staging = Staging(delay=5)
    kept, issues = await subject.finish(staging, time.monotonic() + 0.1)
    await subject.settle()
    assert kept == ()
    assert staging.staged == []
    assert issues == (Issue("timeout", TIMEOUT_MESSAGE),)
    assert download.deleted


async def test_a_failed_download_is_deleted_and_reported_without_its_text(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    download.complete("net::ERR_CONNECTION_RESET at 10.0.0.1 /worker/downloads/abc")
    own(subject, download)
    kept, issues = await subject.finish(Staging(), time.monotonic() + 5)
    await subject.settle()
    assert kept == ()
    assert [issue.code for issue in issues] == ["network_error"]
    assert "10.0.0.1" not in issues[0].message
    assert "/worker" not in issues[0].message
    assert download.deleted


async def test_a_download_cut_off_by_the_spent_egress_allowance_is_a_resource_limit(tmp_path: Path) -> None:
    subject = collector(tmp_path, spent=True)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    download.complete("network failed")
    own(subject, download)
    _, issues = await subject.finish(Staging(), time.monotonic() + 5)
    assert issues == (Issue("resource_limit", LIMIT_MESSAGE),)


async def test_blob_and_data_downloads_use_the_page_url(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    blob = FakeDownload("blob:https://allowed.test/5b9e", name="export.csv")
    data = FakeDownload("data:text/csv;base64," + "A" * 10_000, name="")
    for download in (blob, data):
        own(subject, download, requested_url="https://elsewhere.test/")
        download.complete()
    staging = Staging()
    kept, issues = await subject.finish(staging, time.monotonic() + 5)
    assert issues == ()
    assert [(d.requested_url, d.final_url, d.generated_by_page) for d in kept] == [(PAGE, PAGE, True)] * 2
    assert [entry["generated_by_page"] for entry in staging.staged] == [True, True]
    assert [entry["requested_url"] for entry in staging.staged] == [PAGE, PAGE]
    assert [entry["media_type"] for entry in staging.staged] == ["application/octet-stream"] * 2
    assert [d.filename for d in kept] == ["export.csv", None]


async def test_redirected_download_reports_the_first_and_last_url(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload("https://cdn.test/files/final.pdf")
    own(subject, download, requested_url="https://allowed.test/download?id=7")
    download.complete()
    staging = Staging()
    (kept,), _ = await subject.finish(staging, time.monotonic() + 5)
    assert (kept.requested_url, kept.final_url, kept.generated_by_page) == (
        "https://allowed.test/download?id=7",
        "https://cdn.test/files/final.pdf",
        False,
    )
    assert staging.staged[0]["requested_url"] == "https://allowed.test/download?id=7"
    assert staging.staged[0]["final_url"] == "https://cdn.test/files/final.pdf"


class FakeRequest:
    def __init__(self, url: str, redirected_from: FakeRequest | None = None) -> None:
        self.url = url
        self.redirected_from = redirected_from


class FakeResponse:
    def __init__(self, request: FakeRequest, headers: dict[str, str]) -> None:
        self.url = request.url
        self.request = request
        self.headers = headers


def test_the_request_log_follows_a_redirect_chain_back_to_its_first_url() -> None:
    log = RequestLog()
    first = FakeRequest("https://allowed.test/download?id=7")
    middle = FakeRequest("https://allowed.test/go", first)
    last = FakeRequest("https://cdn.test/files/final.pdf", middle)
    for request in (first, middle, last):
        log.on_request(cast(Any, request))
    log.on_response(cast(Any, FakeResponse(last, {"content-type": "application/pdf"})))
    assert log.lookup("https://cdn.test/files/final.pdf") == ("https://allowed.test/download?id=7", "application/pdf")
    assert log.lookup("https://unseen.test/") == (None, None)


def test_the_request_log_forgets_the_oldest_requests() -> None:
    log = RequestLog(limit=2)
    for n in range(3):
        log.on_request(cast(Any, FakeRequest(f"https://allowed.test/{n}")))
    assert log.lookup("https://allowed.test/0") == (None, None)
    assert log.lookup("https://allowed.test/2") == ("https://allowed.test/2", None)


async def test_a_file_scheme_download_is_refused(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload("file:///etc/passwd")
    own(subject, download)
    await subject.settle()
    assert download.canceled
    assert download.deleted
    kept, issues = await subject.finish(Staging(), time.monotonic() + 5)
    assert kept == ()
    assert issues == (Issue("unsupported_capability", "a download from a file URL was not kept"),)


async def test_the_watcher_cancels_past_the_limit(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    own(subject, download)
    subject.close_window()
    growing = tmp_path / "8f14e45f-download"

    async def grow() -> None:
        with growing.open("wb") as file:
            for _ in range(20):
                file.write(b"x" * 100)
                file.flush()
                await asyncio.sleep(0.05)

    writer = asyncio.ensure_future(grow())
    started = time.monotonic()
    kept, issues = await subject.finish(Staging(), started + 10)
    writer.cancel()
    await subject.settle()
    assert time.monotonic() - started < 5
    assert kept == ()
    assert issues == (Issue("resource_limit", LIMIT_MESSAGE),)
    assert download.canceled
    assert download.deleted


async def test_media_type_comes_from_the_response(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    csv, unknown = FakeDownload("https://allowed.test/a"), FakeDownload("https://allowed.test/b")
    own(subject, csv, content_type="Text/CSV; charset=utf-8")
    own(subject, unknown)
    csv.complete()
    unknown.complete()
    staging = Staging()
    kept, _ = await subject.finish(staging, time.monotonic() + 5)
    assert [entry["media_type"] for entry in staging.staged] == ["text/csv", "application/octet-stream"]
    assert [download.original.media_type for download in kept] == ["text/csv", "application/octet-stream"]


async def test_a_call_without_download_staging_keeps_nothing(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    own(subject, download)
    kept, issues = await subject.finish(object(), time.monotonic() + 5)
    await subject.settle()
    assert kept == ()
    assert issues == (Issue("unsupported_capability", "this call cannot keep downloads"),)
    assert download.canceled
    assert download.deleted


async def test_a_refused_staging_adds_no_issue_of_its_own_and_deletes_the_file(tmp_path: Path) -> None:
    class Refusing(Staging):
        async def stage_download(self, chunks: AsyncIterator[bytes], **facts: Any) -> StagedResource:
            raise PermissionError("over the budget")

    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    download.complete()
    own(subject, download)
    kept, issues = await subject.finish(Refusing(), time.monotonic() + 5)
    await subject.settle()
    assert (kept, issues) == ((), ())
    assert download.deleted


async def test_a_canceled_finish_cancels_and_deletes_its_downloads(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    own(subject, download)
    finishing = asyncio.ensure_future(subject.finish(Staging(), time.monotonic() + 30))
    await asyncio.sleep(0.05)
    finishing.cancel()
    await asyncio.wait((finishing,))
    await subject.settle()
    assert download.canceled
    assert download.deleted


async def test_opening_a_new_window_discards_what_the_last_one_left(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    own(subject, download)
    subject.open(max_bytes=1000)
    await subject.settle()
    assert subject.owned == 0
    assert download.canceled
    assert download.deleted


async def test_a_download_whose_stream_cannot_be_read_is_reported_and_deleted(tmp_path: Path) -> None:
    class Unreadable:
        async def create_read_stream(self) -> Any:
            raise RuntimeError("Target page, context or browser has been closed at /worker/downloads/abc")

    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    download._artifact = cast(Any, Unreadable())
    download.complete()
    own(subject, download)
    staging = Staging()
    kept, issues = await subject.finish(staging, time.monotonic() + 5)
    await subject.settle()
    assert kept == ()
    assert staging.staged == []
    assert issues == (Issue("retrieval_failed", STREAM_MESSAGE),)
    assert download.deleted


async def test_a_staging_failure_that_is_no_refusal_is_reported(tmp_path: Path) -> None:
    class Failing(Staging):
        async def stage_download(self, chunks: AsyncIterator[bytes], **facts: Any) -> StagedResource:
            raise RuntimeError("disk failed at /var/lib/grenslan")

    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload(f"{PAGE}.pdf")
    download.complete()
    own(subject, download)
    kept, issues = await subject.finish(Failing(), time.monotonic() + 5)
    await subject.settle()
    assert kept == ()
    assert issues == (Issue("retrieval_failed", UNSTAGED_MESSAGE),)
    assert download.deleted


async def test_a_network_download_matches_the_urls_it_was_requested_from_or_came_from(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    own(subject, FakeDownload("https://cdn.test/final.pdf"), requested_url="https://allowed.test/get")
    own(subject, FakeDownload("blob:https://allowed.test/5b9e"))
    assert subject.matches({"https://allowed.test/get"})
    assert subject.matches({"https://cdn.test/final.pdf"})
    assert not subject.matches({PAGE})


async def test_an_abandoned_action_reports_its_downloads_and_deletes_them(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    download = FakeDownload("blob:https://allowed.test/5b9e")
    own(subject, download)
    own(subject, FakeDownload("file:///etc/passwd"))
    issues = subject.abandon()
    await subject.settle()
    assert [issue.code for issue in issues] == ["unsupported_capability", "retrieval_failed"]
    assert issues[1].message == ABANDONED_MESSAGE
    assert download.canceled
    assert download.deleted
    assert subject.abandon() == ()


async def test_page_done_is_called_once_a_page_s_downloads_are_settled(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    popup, main = object(), object()
    first = FakeDownload("https://allowed.test/a", page=popup)
    second = FakeDownload("https://allowed.test/b", page=main)
    for download in (first, second):
        own(subject, download)
        download.complete()
    done: list[object] = []
    await subject.finish(Staging(), time.monotonic() + 5, done.append)
    assert done == [popup, main]


def test_a_cleared_request_log_traces_nothing_seen_before() -> None:
    log = RequestLog()
    request = FakeRequest("https://allowed.test/report.pdf", FakeRequest("https://allowed.test/old"))
    log.on_request(cast(Any, request))
    log.on_response(cast(Any, FakeResponse(request, {"content-type": "application/pdf"})))
    log.clear()
    assert log.lookup("https://allowed.test/report.pdf") == (None, None)


async def test_an_action_s_window_records_whether_any_download_started(tmp_path: Path) -> None:
    subject = collector(tmp_path)
    subject.open(max_bytes=1000)
    assert subject.started is False
    own(subject, FakeDownload("file:///etc/passwd"))
    assert subject.started is True
    subject.open(max_bytes=1000)
    assert subject.started is False
    await subject.settle()
