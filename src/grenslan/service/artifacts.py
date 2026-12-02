"""The artifact store: published originals held briefly and privately until fetched (AD-391 to AD-395, AD-397, AD-430).

Captures. A producer opens one capture per observation and receives its
record: a new ``capture_id`` every time, and a ``source_id`` that is stable per
owner and final URL for the life of the process. It publishes each artifact of
that observation into the capture.

Publishing. The store writes the producer's bytes to a new owner-only file
named by a random internal handle, hashing them as they arrive, and makes the
file read-only once complete. The size and SHA-256 are always computed here.
The public ``artifact_id`` is an unrelated random token, and the URI is
``grenslan://artifacts/<artifact_id>``. Only originals are published. A
publish is refused, in this order, when the store is shutting down, when the
caller's context may not fetch artifacts (it could never resolve the URI),
and when the record bound, the application's share or the total byte budget
would be exceeded. Bytes are reserved chunk by chunk, so a publish stops as
soon as a limit would be passed. Nothing is ever evicted to make room. A
publish that fails or is cancelled removes its partial file and releases what
it reserved.

Scope. An artifact is visible only to its exact owner (application, user,
agent and instance, as in ``owner_of``), and only while that context may
fetch artifacts. Every other lookup, like an unknown, malformed, forged or
forgotten ID, gets the same ``not_found`` answer.

Lifetime. An artifact expires ``lifetime_seconds`` after it is published: its
file is deleted and its bytes released. Its record is remembered as expired
for another ``lifetime_seconds``, at most ``EXPIRED_KEPT`` of them, the oldest
forgotten first; after that its ID reads as not found.

Storage. Each process keeps its files in its own directory,
``grenslan-artifacts-<pid>-<random>``, owner-only, under the configured root or
the system temporary directory. Nothing survives a restart: at startup the
directories of processes that no longer exist are removed, and at shutdown the
store deletes its own.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from collections import Counter, OrderedDict
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import anyio

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.search.cursors import Owner, owner_of
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.operations import Reach

__all__ = [
    "ARTIFACT_TOOL",
    "EXPIRED_KEPT",
    "MAX_ARTIFACTS",
    "URI_PREFIX",
    "ArtifactSettings",
    "ArtifactStore",
    "CaptureFacts",
    "CaptureRecord",
    "Published",
    "artifact_id_from_uri",
]

_LOGGER = logging.getLogger(__name__)

ARTIFACT_TOOL = "artifact_get"
"""The tool a context must be permitted, and have in its profile, to fetch or be given artifacts."""

URI_PREFIX = "grenslan://artifacts/"

MAX_ARTIFACTS = 65536
"""Live artifacts held at once, across all applications, including publishes in progress."""

EXPIRED_KEPT = 1024
"""Expired records remembered at once, so an expired artifact answers as expired rather than not found."""

_SOURCES_KEPT = 65536
"""(owner, final URL) pairs whose ``source_id`` is remembered; the least recently used is forgotten first."""

_DIRECTORY_PREFIX = "grenslan-artifacts-"
_DIRECTORY_NAME = re.compile(r"grenslan-artifacts-([1-9][0-9]{0,9})-[0-9a-f]{16}")
_URI = re.compile(r"grenslan://artifacts/(art_[A-Za-z0-9_-]{43})")
_MEDIA_TYPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}")
_DRAIN_POLL_SECONDS = 0.01

_NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no artifact with this URI is available to this context", retryable=False)
_STOPPING = Issue(
    IssueCode.PROVIDER_UNAVAILABLE, "the service is stopping and accepts no new artifacts", retryable=True
)
_NOT_FETCHABLE = Issue(
    IssueCode.ARTIFACT_UNAVAILABLE,
    "the result could not be delivered as an artifact because this context may not fetch artifacts",
    retryable=False,
)
_FULL = Issue(IssueCode.RESOURCE_LIMIT, "the artifact storage limit is reached; retry later", retryable=True)


def artifact_id_from_uri(uri: str) -> str | None:
    """The artifact ID of a well-formed artifact URI, exactly as issued; ``None`` for anything else."""
    match = _URI.fullmatch(uri)
    return None if match is None else match.group(1)


def _timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class ArtifactSettings:
    lifetime_seconds: float
    retain_after_delivery_seconds: float | None
    """How long a delivered artifact is kept afterwards; ``None`` when delivery does not shorten its life."""
    max_bytes_per_application: int | None

    @classmethod
    def from_cache(cls, cache: Mapping[str, Any]) -> ArtifactSettings:
        """The settings in a validated configuration's ``cache`` section."""
        retain = cache.get("artifact_retain_after_delivery_ms")
        per_application = cache.get("max_artifact_bytes_per_application")
        return cls(
            lifetime_seconds=int(cache["artifact_lifetime_ms"]) / 1000,
            retain_after_delivery_seconds=None if retain is None else int(retain) / 1000,
            max_bytes_per_application=None if per_application is None else int(per_application),
        )


@dataclass(frozen=True, slots=True)
class CaptureFacts:
    """What a producer observed. The origin is always ``web``."""

    method: Literal["http", "browser"]
    requested_url: str
    final_url: str
    captured_at: float
    """Wall-clock seconds."""


@dataclass(frozen=True, slots=True)
class CaptureRecord:
    capture_id: str
    source_id: str
    owner: Owner
    facts: CaptureFacts

    def to_wire(self, *, cache_status: str, media_type: str | None = None) -> dict[str, Any]:
        """The adopted ``Capture`` object for this observation."""
        wire: dict[str, Any] = {
            "source_id": self.source_id,
            "capture_id": self.capture_id,
            "origin": "web",
            "requested_url": self.facts.requested_url,
            "final_url": self.facts.final_url,
            "captured_at": _timestamp(self.facts.captured_at),
            "method": self.facts.method,
            "cache_status": cache_status,
        }
        if media_type is not None:
            wire["media_type"] = media_type
        return wire


@dataclass(frozen=True, slots=True)
class Published:
    """A publish's or lookup's answer: exactly one of an adopted ``Artifact`` descriptor or an issue."""

    artifact: dict[str, Any] | None
    issue: Issue | None

    def __post_init__(self) -> None:
        if (self.artifact is None) == (self.issue is None):
            raise ValueError("an answer carries exactly one of an artifact and an issue")


@dataclass(eq=False)
class _Artifact:
    artifact_id: str
    owner: Owner
    principal: object
    capture: CaptureRecord
    media_type: str
    metadata: dict[str, Any] | None
    size: int
    sha256: str
    path: Path
    created_wall: float
    expires_at: float
    expires_wall: float
    expired: bool = False
    forget_at: float | None = None
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)

    def descriptor(self) -> dict[str, Any]:
        wire: dict[str, Any] = {
            "artifact_id": self.artifact_id,
            "uri": URI_PREFIX + self.artifact_id,
            "source_id": self.capture.source_id,
            "capture_id": self.capture.capture_id,
            "representation": "original",
            "media_type": self.media_type,
            "size_bytes": self.size,
            "sha256": self.sha256,
            "created_at": _timestamp(self.created_wall),
            "expires_at": _timestamp(self.expires_wall),
            "availability": "expired" if self.expired else "available",
        }
        if self.metadata is not None:
            wire["metadata"] = dict(self.metadata)
        return wire


def _process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _remove_stale_directories(root: Path) -> None:
    """Remove this user's artifact directories whose recorded process no longer exists."""
    uid = os.getuid()
    for entry in root.iterdir():
        match = _DIRECTORY_NAME.fullmatch(entry.name)
        if match is None:
            continue
        try:
            status = entry.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(status.st_mode) or status.st_uid != uid or _process_exists(int(match.group(1))):
            continue
        try:
            shutil.rmtree(entry)
        except OSError as error:
            _LOGGER.warning("could not remove a previous process's artifact directory (%s)", type(error).__name__)


class ArtifactStore:
    """The owner-scoped, in-memory index of published artifacts and their owner-only files."""

    def __init__(
        self,
        budget: ByteBudget,
        settings: ArtifactSettings,
        *,
        fetchable: Callable[[InvocationContext], bool],
        root: Path | None = None,
        reach: Reach | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        """``fetchable`` says whether a context is permitted ``artifact_get`` and has it in its profile."""
        self._budget = budget
        self._settings = settings
        self._fetchable = fetchable
        self._reach = reach
        self._clock = clock
        self._wall = wall
        self._live: dict[str, _Artifact] = {}
        self._expired: OrderedDict[str, _Artifact] = OrderedDict()
        self._sources: OrderedDict[tuple[Owner, str], str] = OrderedDict()
        self._application_bytes: Counter[str] = Counter()
        """Bytes held or being written, per application."""
        self._publishing = 0
        self._readers = 0
        self._closed = False
        base = Path(tempfile.gettempdir()) if root is None else root
        _remove_stale_directories(base)
        directory = base / f"{_DIRECTORY_PREFIX}{os.getpid()}-{secrets.token_hex(8)}"
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        self._directory = directory

    # Captures

    def open_capture(self, context: InvocationContext, facts: CaptureFacts) -> CaptureRecord:
        """A new capture of one observation for ``context``'s owner."""
        if facts.method not in ("http", "browser"):
            raise ValueError("a web capture is made by http or browser")
        if not facts.requested_url.startswith(("http://", "https://")) or not facts.final_url.startswith(
            ("http://", "https://")
        ):
            raise ValueError("a web capture has http or https URLs")
        owner = owner_of(context)
        key = (owner, facts.final_url)
        source_id = self._sources.get(key)
        if source_id is None:
            source_id = "src_" + secrets.token_urlsafe(16)
            self._sources[key] = source_id
            while len(self._sources) > _SOURCES_KEPT:
                self._sources.popitem(last=False)
        else:
            self._sources.move_to_end(key)
        return CaptureRecord("cap_" + secrets.token_urlsafe(16), source_id, owner, facts)

    # Publishing

    async def publish(
        self,
        invocation: Invocation,
        capture: CaptureRecord,
        chunks: AsyncIterator[bytes],
        *,
        media_type: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> Published:
        """Retain ``chunks`` as an original artifact of ``capture`` for ``invocation``'s owner."""
        context = invocation.context
        owner = owner_of(context)
        if capture.owner != owner:
            raise ValueError("a capture is published into only by its own owner")
        if _MEDIA_TYPE.fullmatch(media_type) is None:
            raise ValueError("an artifact needs a type/subtype media type")
        if self._closed:
            return Published(None, _STOPPING)
        if not self._fetchable(context):
            return Published(None, _NOT_FETCHABLE)
        self.expire()
        if len(self._live) + self._publishing >= MAX_ARTIFACTS:
            return Published(None, _FULL)

        # The record slot is reserved here, before the first await.
        self._publishing += 1
        application = owner[0]
        path = self._directory / secrets.token_hex(16)
        reserved = 0
        digest = hashlib.sha256()
        kept = False
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                async for chunk in chunks:
                    if not self._reserve(application, len(chunk)):
                        return Published(None, _FULL)
                    reserved += len(chunk)
                    # The write runs in a worker thread so a large artifact never stalls the event loop.
                    await anyio.to_thread.run_sync(stream.write, chunk)
                    digest.update(chunk)
                os.fchmod(stream.fileno(), 0o400)
            if self._closed:
                return Published(None, _STOPPING)
            now, wall = self._clock(), self._wall()
            record = _Artifact(
                artifact_id="art_" + secrets.token_urlsafe(32),
                owner=owner,
                principal=invocation.principal,
                capture=capture,
                media_type=media_type,
                metadata=None if metadata is None else dict(metadata),
                size=reserved,
                sha256=digest.hexdigest(),
                path=path,
                created_wall=wall,
                expires_at=now + self._settings.lifetime_seconds,
                expires_wall=wall + self._settings.lifetime_seconds,
            )
            self._live[record.artifact_id] = record
            kept = True
            self._schedule(record)
            return Published(record.descriptor(), None)
        finally:
            self._publishing -= 1
            if not kept:
                path.unlink(missing_ok=True)
                self._release(application, reserved)

    def _reserve(self, application: str, size: int) -> bool:
        share = self._settings.max_bytes_per_application
        if share is not None and self._application_bytes[application] + size > share:
            return False
        if not self._budget.try_reserve(size):
            return False
        self._application_bytes[application] += size
        return True

    def _release(self, application: str, size: int) -> None:
        if size == 0:
            return
        self._budget.release(size)
        self._application_bytes[application] -= size
        if self._application_bytes[application] == 0:
            del self._application_bytes[application]

    # Lookup

    def describe(self, context: InvocationContext, artifact_id: str) -> Published:
        """The descriptor of ``context``'s artifact, live or remembered as expired; otherwise not found."""
        record = self._access(context, artifact_id)
        if record is None:
            return Published(None, _NOT_FOUND)
        return Published(record.descriptor(), None)

    def _access(self, context: InvocationContext, artifact_id: str) -> _Artifact | None:
        """The shared access check: the exact owner's record, when that context may fetch artifacts."""
        self.expire()
        record = self._live.get(artifact_id) or self._expired.get(artifact_id)
        if record is None or record.owner != owner_of(context) or not self._fetchable(context):
            return None
        return record

    # Expiry

    def expire(self) -> None:
        """Expire live artifacts past their lifetime and forget expired records past their keeping time."""
        now = self._clock()
        for record in list(self._live.values()):
            if now >= record.expires_at:
                self._expire_record(record, now)
        for artifact_id, record in list(self._expired.items()):
            if record.forget_at is not None and now >= record.forget_at:
                del self._expired[artifact_id]

    def _expire_record(self, record: _Artifact, now: float) -> None:
        self._discard(record)
        record.expired = True
        record.forget_at = now + self._settings.lifetime_seconds
        self._expired[record.artifact_id] = record
        while len(self._expired) > EXPIRED_KEPT:
            self._expired.popitem(last=False)

    def _discard(self, record: _Artifact) -> None:
        """Delete a live artifact's file and release its bytes."""
        if record.timer is not None:
            record.timer.cancel()
            record.timer = None
        del self._live[record.artifact_id]
        record.path.unlink(missing_ok=True)
        self._release(record.owner[0], record.size)

    def _schedule(self, record: _Artifact) -> None:
        delay = max(0.0, record.expires_at - self._clock())
        record.timer = asyncio.get_running_loop().call_later(delay, self._on_timer, record)

    def _on_timer(self, record: _Artifact) -> None:
        record.timer = None
        if self._live.get(record.artifact_id) is not record:
            return
        now = self._clock()
        if now >= record.expires_at:
            self._expire_record(record, now)
        else:
            self._schedule(record)

    # Shutdown

    async def shutdown(self, *, drain_seconds: float) -> None:
        """Refuse new publishes, wait up to ``drain_seconds`` for active reads, then delete every artifact."""
        self._closed = True
        with anyio.move_on_after(drain_seconds):
            while self._readers > 0:
                await asyncio.sleep(_DRAIN_POLL_SECONDS)
        for record in list(self._live.values()):
            self._discard(record)
        self._expired.clear()
        self._sources.clear()
        shutil.rmtree(self._directory, ignore_errors=True)
