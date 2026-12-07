"""Stand-ins for Playwright downloads and for a call's download staging, for tests that need no browser.

A ``FakeDownload`` finishes when the test calls ``complete``, with the failure
given (None: success), and streams its bytes through a stand-in of Playwright's
private artifact. ``Staging`` is a ``DownloadAccess`` that keeps what it is given.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from typing import Any

from grenslan.providers.contract import StagedResource


class FakeStream:
    def __init__(self, data: bytes) -> None:
        self.chunks = [data[i : i + 4] for i in range(0, len(data), 4)]
        self.destroyed = False

    def __aiter__(self) -> FakeStream:
        return self

    async def __anext__(self) -> bytes:
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    def destroy(self) -> None:
        self.destroyed = True


class FakeArtifact:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.streams: list[FakeStream] = []

    async def create_read_stream(self) -> FakeStream:
        stream = FakeStream(self.data)
        self.streams.append(stream)
        return stream


class FakeDownload:
    """A download that finishes when ``finished`` is set, with ``outcome`` as its failure (None: success)."""

    def __init__(self, url: str, data: bytes = b"file-bytes", *, name: str = "report.pdf", page: object = None) -> None:
        self.url = url
        self.suggested_filename = name
        self.page = page
        self._artifact = FakeArtifact(data)
        self.finished = asyncio.Event()
        self.outcome: str | None = None
        self.cancelled = False
        self.deleted = False

    async def failure(self) -> str | None:
        await self.finished.wait()
        return self.outcome

    async def cancel(self) -> None:
        self.cancelled = True
        if not self.finished.is_set():
            self.outcome = "canceled"
            self.finished.set()

    async def delete(self) -> None:
        self.deleted = True

    def complete(self, outcome: str | None = None) -> None:
        self.outcome = outcome
        self.finished.set()


class Staging:
    """A ``DownloadAccess`` that keeps what it is given, whole."""

    def __init__(self, *, delay: float = 0.0) -> None:
        self.delay = delay
        self.staged: list[dict[str, Any]] = []

    def read(self, resource: Any) -> AsyncIterator[bytes]:
        raise PermissionError

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("a download is staged through stage_download")

    async def stage_download(self, chunks: AsyncIterator[bytes], **facts: Any) -> StagedResource:
        data = b"".join([chunk async for chunk in chunks])
        if self.delay:
            await asyncio.sleep(self.delay)
        self.staged.append({"data": data, **facts})
        return StagedResource(
            f"stg_{len(self.staged)}", facts["media_type"], len(data), hashlib.sha256(data).hexdigest()
        )
