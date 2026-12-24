"""The downloads a browser action starts: which belong to it, how long they are waited for, and how they are kept.

A session's ``ActionDownloads`` owns the downloads whose Playwright ``download``
event fires while an action's window is open, from ``open`` (before the
action's input) to ``close_window`` (after the action settled). Any other
download is late: it is canceled and deleted at once, and reported by origin
only in the next answer that reports the write guard's refusals.

``finish`` waits for each owned download until the end it is given, never the
navigation timeout. One that does not finish in time is canceled; one that
failed is reported with a fixed category, never Chromium's failure text. A
finished one is streamed through Playwright's connection into the call's
``DownloadAccess``, which charges the byte budget and publishes it. Every
download's file is deleted from the worker afterwards, kept or not. While
``finish`` waits, the size of the worker's ``downloads/`` directory is watched
from outside, and every pending download is canceled once it grows past the
call's download limit.

The pinned Playwright Python port has no public read stream for a download, so
the bytes are read through its private ``Artifact.create_read_stream``
(``test_playwright_private_stream`` fails if a Playwright upgrade moves it).

No local path, worker directory or URL beyond an origin is ever logged or put
in an issue.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from grenslan.browser.write_guard import origin_of
from grenslan.providers.contract import (
    MAX_ISSUE_MESSAGE_CHARS,
    BrowserDownload,
    DownloadAccess,
    Issue,
    StagedResource,
)
from grenslan.providers.downloads import clean_filename, download_media_type
from grenslan.search.urls import MAX_URL_CHARS

if TYPE_CHECKING:
    from playwright.async_api import Download, Request, Response

__all__ = ["ActionDownloads", "RequestLog"]

logger = logging.getLogger(__name__)

# How often the downloads directory's size is read while downloads are pending, in seconds.
WATCH_INTERVAL_S = 0.1
# How many recent requests a session remembers for tracing a download to the first URL of its redirect chain.
REMEMBERED_REQUESTS = 64
# How many distinct origins one report of late downloads names.
LATE_ORIGINS = 8

LATE_MESSAGE = "a download started while no action was running was not kept ({origins})"
LATE_MANY_MESSAGE = "{count} downloads started while no action was running were not kept ({origins})"
TIMEOUT_MESSAGE = "a download did not finish before the deadline and was not kept"
FAILED_MESSAGE = "a download failed and was not kept"
LIMIT_MESSAGE = "a download passed the download limit or the browser's byte allowance and was not kept"
TOO_MANY_MESSAGE = "more than {max_files} downloads were started by one action; the rest were not kept"
SCHEME_MESSAGE = "a download from a {scheme} URL was not kept"
NO_STAGING_MESSAGE = "this call cannot keep downloads"
TOO_LONG_MESSAGE = "a download's address is too long; it was not kept"
STREAM_MESSAGE = "a finished download could not be read from the browser and was not kept"
UNSTAGED_MESSAGE = "a download could not be kept"
ABANDONED_MESSAGE = "a download the call started was not kept, because the call did not complete"

_NETWORK_SCHEMES = frozenset({"http", "https"})
_PAGE_SCHEMES = frozenset({"blob", "data"})
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]{0,31}")


def _now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scheme(url: str) -> str:
    """The lower-cased scheme of ``url``, read from its first characters only; empty when it has none."""
    head, colon, _ = url[:40].partition(":")
    return head.lower() if colon else ""


def _origin(url: str) -> str:
    """The origin a late download is named by: a blob's inner origin, ``data`` for a data URL."""
    scheme = _scheme(url)
    if scheme == "blob":
        return origin_of(url[5:])
    if scheme == "data":
        return "data"
    return origin_of(url)


def _private_stream(download: Download) -> Any:
    """The private artifact of a Playwright download; the public object wraps the implementation's."""
    implementation: Any = getattr(download, "_impl_obj", download)
    return implementation._artifact


async def _read(stream: Any) -> AsyncIterator[bytes]:
    """The chunks of Playwright's read stream; the stream is closed however the reading ends."""
    try:
        async for chunk in stream:
            yield chunk
    finally:
        destroy = getattr(stream, "destroy", None)
        if callable(destroy):
            with contextlib.suppress(Exception):
                destroy()


def _directory_bytes(directory: Path) -> int | None:
    """The total size of the files directly in ``directory``, or None when it cannot be read."""
    total = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                with contextlib.suppress(OSError):
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
    except OSError as error:
        logger.info("the browser downloads directory could not be read (%s)", type(error).__name__)
        return None
    return total


def _unique(issues: list[Issue]) -> tuple[Issue, ...]:
    """``issues`` with repeats left out, in order."""
    seen: list[Issue] = []
    for issue in issues:
        if issue not in seen:
            seen.append(issue)
    return tuple(seen)


class RequestLog:
    """A session's most recent http(s) requests by URL, with the media type each response declared.

    A download names only the URL its bytes came from; its request, found here,
    leads back through ``redirected_from`` to the URL first requested. The log is
    cleared when an action begins, so a download is traced only through requests
    made since then, never through an earlier navigation to the same URL. A
    download whose request was not observed (Chromium does not report the request
    of a link's ``download`` attribute) is found nowhere here.
    """

    def __init__(self, limit: int = REMEMBERED_REQUESTS) -> None:
        self._limit = limit
        self._entries: OrderedDict[str, tuple[Request, str | None]] = OrderedDict()

    def _remember(self, url: str, request: Request, content_type: str | None) -> None:
        if len(url) > MAX_URL_CHARS or _scheme(url) not in _NETWORK_SCHEMES:
            return
        self._entries[url] = (request, content_type)
        self._entries.move_to_end(url)
        while len(self._entries) > self._limit:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        """Forget every request remembered so far."""
        self._entries.clear()

    def on_request(self, request: Request) -> None:
        # A request that cannot be read is not remembered.
        with contextlib.suppress(Exception):
            self._remember(request.url, request, None)

    def on_response(self, response: Response) -> None:
        try:
            content_type = response.headers.get("content-type")
            self._remember(response.url, response.request, content_type if isinstance(content_type, str) else None)
        except Exception:  # noqa: BLE001, S110 - a response that cannot be read is not remembered
            pass

    def lookup(self, url: str) -> tuple[str | None, str | None]:
        """The first URL of the redirect chain that ended at ``url``, and its response's media type, when known."""
        entry = self._entries.get(url)
        if entry is None:
            return None, None
        request, content_type = entry
        first: str | None = None
        try:
            current: Request | None = request
            # A redirect chain is bounded by the browser; the walk is bounded as well.
            for _ in range(64):
                if current is None:
                    break
                first = current.url
                current = current.redirected_from
        except Exception:  # noqa: BLE001 - a chain that cannot be followed is not attributed
            return None, content_type
        if first is None or len(first) > MAX_URL_CHARS or _scheme(first) not in _NETWORK_SCHEMES:
            return None, content_type
        return first, content_type


@dataclass(eq=False)
class _Owned:
    """A download the current action owns, with what it is published under."""

    download: Download
    requested_url: str
    final_url: str
    generated_by_page: bool
    media_type: str
    filename: str | None
    page: object = None
    over_limit: bool = False
    released: bool = False
    failure: asyncio.Future[str | None] | None = field(default=None, repr=False)


class ActionDownloads:
    """The downloads of one browser session's actions, one action at a time."""

    def __init__(
        self, *, max_files: int, watch_directory: Path, egress_spent: Callable[[], Awaitable[bool]] | None = None
    ) -> None:
        """``watch_directory`` is where the session's browser writes downloads; it is never reported.

        ``egress_spent`` says whether the worker's egress proxy has spent its byte allowance, so a download
        it cut off is a resource limit, not a network failure.
        """
        self._max_files = max_files
        self._directory = watch_directory
        self._egress_spent = egress_spent
        self._max_bytes = 0
        self._open = False
        self._owned: list[_Owned] = []
        self._issues: list[Issue] = []
        self._too_many = False
        self._late_origins: list[str] = []
        self._late_count = 0
        self._tasks: set[asyncio.Task[None]] = set()
        # While ``finish`` runs: the downloads it settles, and whom to tell when a page's downloads are settled.
        self._settling: list[_Owned] = []
        self._page_done: Callable[[object], None] | None = None
        # The pages the current action's downloads started in, and whether any download started in its window, so
        # a popup that only downloaded can be told apart.
        self.pages: set[object] = set()
        self.started = False

    @property
    def is_open(self) -> bool:
        """True while an action's window is open."""
        return self._open

    @property
    def owned(self) -> int:
        """How many downloads the current action owns and has not settled."""
        return len(self._owned)

    def open(self, *, max_bytes: int) -> None:
        """Start owning downloads for an action whose effective download limit is ``max_bytes``."""
        self._discard_owned()
        self._issues = []
        self._too_many = False
        self.pages = set()
        self.started = False
        self._max_bytes = max_bytes
        self._open = True

    def close_window(self) -> None:
        """End the action's window: downloads that start from now on are late."""
        self._open = False

    def on_download(
        self, download: Download, *, page_url: str, requested_url: str | None, content_type: str | None
    ) -> None:
        """Own ``download`` for the current action, or treat it as late when no window is open.

        ``page_url`` is the main-frame URL of the page it started in; ``requested_url`` is the first URL of its
        request's redirect chain and ``content_type`` its response's, when they were observed.
        """
        if not self._open:
            self.late(download)
            return
        self.started = True
        try:
            url = download.url
            suggested = download.suggested_filename
        except Exception as error:  # noqa: BLE001 - a download that cannot be read is not kept
            logger.info("a browser download could not be read (%s)", type(error).__name__)
            self._release(download, cancel=True)
            self._issues.append(Issue("retrieval_failed", FAILED_MESSAGE))
            return
        scheme = _scheme(url)
        if scheme in _NETWORK_SCHEMES:
            if len(url) > MAX_URL_CHARS:
                self._release(download, cancel=True)
                self._issues.append(Issue("retrieval_failed", TOO_LONG_MESSAGE))
                return
            owned = _Owned(
                download, requested_url or url, url, False, download_media_type(content_type), clean_filename(suggested)
            )
        elif scheme in _PAGE_SCHEMES:
            if len(page_url) > MAX_URL_CHARS:
                self._release(download, cancel=True)
                self._issues.append(Issue("retrieval_failed", TOO_LONG_MESSAGE))
                return
            owned = _Owned(
                download, page_url, page_url, True, download_media_type(content_type), clean_filename(suggested)
            )
        else:
            self._release(download, cancel=True)
            named = scheme if _SCHEME.fullmatch(scheme) else "non-web"
            self._issues.append(Issue("unsupported_capability", SCHEME_MESSAGE.format(scheme=named)))
            return
        if len(self._owned) >= self._max_files:
            self._release(download, cancel=True)
            if not self._too_many:
                self._too_many = True
                self._issues.append(Issue("resource_limit", TOO_MANY_MESSAGE.format(max_files=self._max_files)))
            return
        with contextlib.suppress(Exception):
            owned.page = download.page
            self.pages.add(owned.page)
        self._owned.append(owned)

    def late(self, download: Download) -> None:
        """Cancel and delete a download no action owns; it is counted for the next ``drain_late``."""
        try:
            origin = _origin(download.url)
        except Exception:  # noqa: BLE001 - a download that cannot be read is still discarded
            origin = "unknown"
        self._release(download, cancel=True)
        self._late_count += 1
        if origin not in self._late_origins and len(self._late_origins) < LATE_ORIGINS:
            self._late_origins.append(origin)

    def drain_late(self) -> tuple[Issue, ...]:
        """One ``access_restricted`` issue naming the origins of the late downloads since the last drain."""
        count, origins = self._late_count, self._late_origins
        self._late_count, self._late_origins = 0, []
        if not count:
            return ()
        named = ", ".join(origins)
        if count == 1:
            message = LATE_MESSAGE.format(origins=named)
        else:
            message = LATE_MANY_MESSAGE.format(count=count, origins=named)
        return (Issue("access_restricted", message[:MAX_ISSUE_MESSAGE_CHARS]),)

    def matches(self, urls: Collection[str]) -> bool:
        """True when a network download the current action owns was requested from, or came from, one of
        ``urls``: a navigation to one of them turned into that download."""
        return any(
            not entry.generated_by_page and (entry.requested_url in urls or entry.final_url in urls)
            for entry in self._owned
        )

    def abandon(self) -> tuple[Issue, ...]:
        """Cancel and delete the current action's downloads for a call that answers without a page.

        The answer is what was recorded about them, and one issue when downloads were canceled.
        """
        self._open = False
        canceled = bool(self._owned)
        issues = self._issues
        self._issues = []
        self._discard_owned()
        if canceled:
            issues.append(Issue("retrieval_failed", ABANDONED_MESSAGE))
        return _unique(issues)

    def discard(self) -> None:
        """Cancel and delete the current action's downloads without reporting them: its answer lists none."""
        self._open = False
        self._discard_owned()
        self._issues = []

    async def finish(
        self, staging: object, end: float, page_done: Callable[[object], None] | None = None
    ) -> tuple[tuple[BrowserDownload, ...], tuple[Issue, ...]]:
        """Wait for the action's downloads until ``end`` and stage each finished one through ``staging``.

        ``page_done`` is called with each page the downloads started in, once all of that page's downloads
        are kept or discarded. The answer is the downloads kept, in the order they started, and an issue for each
        one that was not.
        A staging that refused a download records its own issue, so none is added for it here.
        """
        self._open = False
        owned, self._owned = self._owned, []
        issues, self._issues = self._issues, []
        if not owned:
            return (), _unique(issues)
        self._settling, self._page_done = owned, page_done
        try:
            return await self._finish(owned, staging, end, issues)
        finally:
            self._settling, self._page_done = [], None

    async def _finish(
        self, owned: list[_Owned], staging: object, end: float, issues: list[Issue]
    ) -> tuple[tuple[BrowserDownload, ...], tuple[Issue, ...]]:
        if not isinstance(staging, DownloadAccess):
            for entry in owned:
                self._release_owned(entry, cancel=True)
            issues.append(Issue("unsupported_capability", NO_STAGING_MESSAGE))
            return (), _unique(issues)
        kept: list[BrowserDownload] = []
        watcher: asyncio.Task[None] | None = None
        try:
            for entry in owned:
                entry.failure = asyncio.ensure_future(entry.download.failure())
            watcher = asyncio.ensure_future(self._watch(owned))
            pending = [entry.failure for entry in owned if entry.failure is not None]
            await asyncio.wait(pending, timeout=max(0.0, end - time.monotonic()))
            watcher.cancel()
            for entry in owned:
                found = await self._settle(entry, staging, end, issues)
                if found is not None:
                    kept.append(found)
        finally:
            if watcher is not None:
                watcher.cancel()
            for entry in owned:
                if entry.failure is not None and not entry.failure.done():
                    entry.failure.cancel()
                self._release_owned(entry, cancel=True)
        return tuple(kept), _unique(issues)

    async def _settle(
        self, entry: _Owned, staging: DownloadAccess, end: float, issues: list[Issue]
    ) -> BrowserDownload | None:
        """Keep one owned download, or report why it was not kept; its file is deleted either way."""
        assert entry.failure is not None  # noqa: S101 - set by finish before any download is settled
        if not entry.failure.done():
            entry.failure.cancel()
            self._release_owned(entry, cancel=True)
            issues.append(Issue("timeout", TIMEOUT_MESSAGE))
            return None
        try:
            failure = entry.failure.result()
        except asyncio.CancelledError, Exception:  # noqa: BLE001 - a failure that cannot be read is a failure
            failure = "unknown"
        if failure is not None:
            self._release_owned(entry, cancel=False)
            if entry.over_limit or await self._spent():
                issues.append(Issue("resource_limit", LIMIT_MESSAGE))
            else:
                issues.append(Issue("network_error", FAILED_MESSAGE))
            return None
        try:
            try:
                async with asyncio.timeout(max(0.0, end - time.monotonic())):
                    stream = await _private_stream(entry.download).create_read_stream()
            except TimeoutError:
                issues.append(Issue("timeout", TIMEOUT_MESSAGE))
                return None
            except Exception as error:  # noqa: BLE001 - reported without its text
                logger.warning("a browser download could not be read (%s)", type(error).__name__)
                issues.append(Issue("retrieval_failed", STREAM_MESSAGE))
                return None
            try:
                async with asyncio.timeout(max(0.0, end - time.monotonic())):
                    staged: StagedResource = await staging.stage_download(
                        _read(stream),
                        media_type=entry.media_type,
                        requested_url=entry.requested_url,
                        final_url=entry.final_url,
                        generated_by_page=entry.generated_by_page,
                        filename=entry.filename,
                    )
            except TimeoutError:
                issues.append(Issue("timeout", TIMEOUT_MESSAGE))
                return None
            except PermissionError as error:
                # A staging refusal (the core's StagingRefused) records why it did not keep the download.
                logger.info("a browser download was not staged (%s)", type(error).__name__)
                return None
            except Exception as error:  # noqa: BLE001 - reported without its text
                logger.info("a browser download could not be staged (%s)", type(error).__name__)
                issues.append(Issue("retrieval_failed", UNSTAGED_MESSAGE))
                return None
        finally:
            self._release_owned(entry, cancel=False)
        return BrowserDownload(
            requested_url=entry.requested_url,
            final_url=entry.final_url,
            observed_at=_now_utc(),
            original=staged,
            complete=True,
            generated_by_page=entry.generated_by_page,
            filename=entry.filename,
        )

    async def _watch(self, owned: list[_Owned]) -> None:
        """Cancel every pending download once the downloads directory holds more than the download limit."""
        while True:
            size = _directory_bytes(self._directory)
            if size is not None and size > self._max_bytes:
                for entry in owned:
                    if entry.failure is not None and not entry.failure.done():
                        entry.over_limit = True
                        self._cancel(entry.download)
                return
            await asyncio.sleep(WATCH_INTERVAL_S)

    async def _spent(self) -> bool:
        if self._egress_spent is None:
            return False
        try:
            return bool(await self._egress_spent())
        except Exception:  # noqa: BLE001 - an allowance that cannot be read says nothing
            return False

    def _discard_owned(self) -> None:
        owned, self._owned = self._owned, []
        for entry in owned:
            self._release_owned(entry, cancel=True)

    def _release_owned(self, entry: _Owned, *, cancel: bool) -> None:
        if entry.released:
            return
        entry.released = True
        self._release(entry.download, cancel=cancel)
        done, page = self._page_done, entry.page
        if done is None or page is None or entry not in self._settling:
            return
        if not any(other.page is page and not other.released for other in self._settling):
            with contextlib.suppress(Exception):
                done(page)

    def _cancel(self, download: Download) -> None:
        self._background(download.cancel(), "cancel")

    def _release(self, download: Download, *, cancel: bool) -> None:
        """Cancel ``download`` when asked, then delete its file, in the background."""

        async def release() -> None:
            if cancel:
                await download.cancel()
            await download.delete()

        self._background(release(), "release")

    def _background(self, work: Any, what: str) -> None:
        async def run() -> None:
            try:
                await work
            except Exception as error:  # noqa: BLE001 - a closed context takes its downloads with it
                logger.info("a browser download could not %s (%s)", what, type(error).__name__)

        task = asyncio.ensure_future(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def settle(self) -> None:
        """Wait for the cancellations and deletions running in the background."""
        while self._tasks:
            await asyncio.wait(set(self._tasks))
