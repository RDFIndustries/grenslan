"""Request-local staging for retrieved originals.

One ``RequestStaging`` belongs to one request. It creates an owner-only
directory under the system temporary directory, writes each staged original
to a new owner-only file while hashing it, bounds the total staged bytes by
the request's ``max_temp_bytes``, and removes the directory and everything in
it when the request's scope closes, however it ends. A stage that fails or is
canceled deletes its own partial file first. Handles are random and are not
file names; a handle from another staging is unknown here.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import BinaryIO

import anyio

from grenslan import temp_directories
from grenslan.providers.contract import InputResource, StagedResource

__all__ = ["RequestStaging", "StagingIntegrityError", "StagingLimit"]

_READ_STEP = 64 * 1024


class StagingLimit(Exception):
    """Staging more would exceed the request's temporary-storage limit."""


class StagingIntegrityError(Exception):
    """A staged resource is unknown here or no longer matches its recorded size and digest."""


@dataclass(slots=True)
class _Entry:
    path: Path
    size: int
    sha256: str


class RequestStaging:
    """A ``ResourceAccess`` that stages into a per-request directory and verifies what was staged."""

    def __init__(self, *, max_temp_bytes: int, root: Path | None = None) -> None:
        if max_temp_bytes < 0:
            raise ValueError("max_temp_bytes must not be negative")
        self._max_temp_bytes = max_temp_bytes
        self._root = root
        self._directory: Path | None = None
        self._closed = False
        self._entries: dict[str, _Entry] = {}
        self._used = 0
        self._next = 0

    async def __aenter__(self) -> RequestStaging:
        if self._directory is not None or self._closed:
            raise RuntimeError("a request staging is opened once")
        await temp_directories.sweep("grenslan-staging", self._root)
        directory = temp_directories.make("grenslan-staging", self._root)
        self._directory = directory
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, traceback: TracebackType | None
    ) -> None:
        directory, self._directory = self._directory, None
        self._closed = True
        self._entries.clear()
        if directory is not None:
            temp_directories.remove(directory)

    def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("retrieval has no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        directory = self._open_directory()
        path = directory / f"original-{self._next}"
        self._next += 1
        digest = hashlib.sha256()
        size = 0
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                async for chunk in chunks:
                    if self._used + size + len(chunk) > self._max_temp_bytes:
                        raise StagingLimit(f"staging exceeds the request's {self._max_temp_bytes}-byte limit")
                    # The write runs in a worker thread so a large original never stalls the event loop.
                    await anyio.to_thread.run_sync(stream.write, chunk)
                    digest.update(chunk)
                    size += len(chunk)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        handle = secrets.token_urlsafe(16)
        self._entries[handle] = _Entry(path, size, digest.hexdigest())
        self._used += size
        return StagedResource(handle=handle, media_type=media_type, size_bytes=size, sha256=digest.hexdigest())

    def verify(self, resource: StagedResource) -> None:
        """Re-read a staged file and check it against the size and digest the resource reports."""
        entry = self._entry(resource.handle)
        if resource.sha256 is None or (resource.size_bytes, resource.sha256) != (entry.size, entry.sha256):
            raise StagingIntegrityError("the staged resource does not match what was staged")
        digest = hashlib.sha256()
        size = 0
        with entry.path.open("rb") as stream:
            while piece := stream.read(_READ_STEP):
                digest.update(piece)
                size += len(piece)
        if (size, digest.hexdigest()) != (entry.size, entry.sha256):
            raise StagingIntegrityError("the staged file changed after it was staged")

    def discard(self, resource: StagedResource) -> None:
        """Delete a staged file the request will not use and free its share of ``max_temp_bytes``.

        A handle this staging does not hold, or no longer holds, is ignored.
        """
        entry = self._entries.pop(resource.handle, None)
        if entry is None:
            return
        self._used -= entry.size
        entry.path.unlink(missing_ok=True)

    def open(self, handle: str) -> BinaryIO:
        """The staged file for reading."""
        return self._entry(handle).path.open("rb")

    def _entry(self, handle: str) -> _Entry:
        self._open_directory()
        entry = self._entries.get(handle)
        if entry is None:
            raise StagingIntegrityError("the staged resource is not known to this request")
        return entry

    def _open_directory(self) -> Path:
        if self._directory is None:
            raise RuntimeError("the request staging is not open")
        return self._directory
