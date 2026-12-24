"""The artifact store: published originals held briefly and privately until fetched (AD-391 to AD-395, AD-397, AD-430).

Captures. A producer opens one capture per observation and receives its
record: a new ``capture_id`` every time, and a ``source_id`` that is stable per
owner and final URL for the life of the process. It publishes each artifact of
that observation into the capture.

Publishing. The store writes the producer's bytes to a new owner-only file
named by a random internal handle, hashing them as they arrive, and makes the
file read-only once complete. The size and SHA-256 are always computed here.
The public ``artifact_id`` is an unrelated random token, and the URI is
``grenslan://artifacts/<artifact_id>``. A publish is refused, in this order, when the store is shutting down, when the
caller's context may not fetch artifacts (it could never resolve the URI),
and when the record bound, the application's share or the total byte budget
would be exceeded. The total budget (``cache.max_artifact_bytes``) belongs to
the store alone; retained search results have a budget of their own. Bytes are
reserved chunk by chunk, so a publish stops as soon as a limit would be passed.
Artifacts are never evicted to make room, by a publish or by anything else. A storage
call that fails (opening, writing, protecting or closing the file, as on a full
disk) is refused as a retryable storage limit; an error raised by the
producer's chunks, such as a network failure, propagates unchanged. A
publish that fails or is canceled removes its partial file and releases what
it reserved. Every publish names the principal that made it, which revocation
re-checks.

Shared bytes. The bytes a publish writes are kept once, as a blob with an
internal handle, and every artifact is a record of one blob. ``attach`` gives
another owner a record of its own of a blob that still has a live record: the
same observation (``capture_id``, facts and URLs) under that owner's own
``source_id``, with its own ID and creation time, and the blob's expiry, so a
record never outlives the publish that wrote the bytes. Each record counts the
full size against its own application's share; the total budget counts the
blob once. Every record is released, revoked, expired and delivered on its
own. A blob's file is deleted and its bytes released from the total budget
once no record holds it, live or still being read, and the blob end listeners
hear of a blob as soon as its last live record ends. Bytes a delivery finds
corrupt or missing end every live record of them.

Derived representations. ``publish_derived`` keeps a representation made
from one of the caller's own live originals, ``text`` or ``structured``, with
its parent's ID and the public ``Processing`` that made it (TC-035). It shares
its parent's capture and expiry, and ends when its parent does: released or
expired as the parent was, unavailable when the parent's bytes were found
corrupt or missing, removed with it on revocation, and shortened with it after
delivery. ``derived_of`` finds the live record for a representation and
processing, ``performed_at`` aside, so a new processor version makes a new
record and never changes an old one. Identical bytes of derived records of one
application are kept once while both live; an original's bytes are never
shared with a derived record.

Scope. An artifact is visible only to its exact owner (application, user,
agent and instance, as in ``owner_of``), and only while that context may
fetch artifacts. Every other lookup, like an unknown, malformed, forged or
forgotten ID, gets the same ``not_found`` answer.

Delivery. ``deliver`` runs the same access check, opens the file and re-hashes
the open file before yielding anything. A size or digest mismatch marks
the artifact ``corrupt``, and a missing or unreadable file marks it ``unavailable``; either
way its bytes are removed and released, and the delivery is refused. The
yielded ``Delivery`` reads from the open file that was verified. A caller that
delivered the whole artifact calls ``complete``, which cuts the remaining life
to ``retain_after_delivery_seconds`` when that is set, never lengthening it;
the delivery's descriptor then shows the shortened life, still ``available``
even when the grace is zero.

Active reads. While a delivery is open, expiry, release after delivery and
revocation take the artifact out of the index but leave its file, its share
and the blob's bytes accounted until the last reader exits. Shutdown waits for readers only
up to its drain bound.

Lifetime. An artifact expires ``lifetime_seconds`` after it is published: its
file is deleted and its bytes released. Its record is remembered as expired
(or as corrupt or unavailable, when delivery found it so) for another
``lifetime_seconds``, at most ``EXPIRED_KEPT`` of them, the oldest forgotten
first; after that its ID reads as not found.

Release. ``release`` lets an artifact's exact owner end it at once
(AD-435). It acts on a live record or one remembered as expired, corrupt or
unavailable, and the record is then remembered as ``released`` in the same
bounded memory. A released record reads as not found to ``describe`` and
``deliver``; only a repeated ``release`` by its owner sees it. A delivery
already open keeps its verified file until it exits, as with expiry, and
``delivery_refusal`` lets it go on. The
store checks ownership only: whether the context may use ``artifact_release``
is decided before the store is asked.

Revocation. When the ingress authority is replaced, every artifact, live or
remembered, whose publishing principal no longer reaches its owner for
``artifact_get`` is deleted outright and reads as not found.

Storage. Each process keeps its files in its own directory,
``grenslan-artifacts-<pid>-<random>``, owner-only, under the configured root or
the system temporary directory. Nothing survives a restart: at startup the
directories of processes that no longer exist are removed, as are directories
named with this process's own pid that no store in this process created (an
earlier process that had the same pid left them). At shutdown the store
deletes its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from collections import Counter, OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, get_args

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
    "ArtifactRefused",
    "ArtifactSettings",
    "ArtifactStore",
    "CaptureFacts",
    "CaptureRecord",
    "Delivery",
    "Published",
    "Rehashed",
    "artifact_id_from_uri",
    "processing_key",
    "refusal_issue",
]

_LOGGER = logging.getLogger(__name__)

ARTIFACT_TOOL = "artifact_get"
"""The tool a context must be permitted, and have in its profile, to fetch or be given artifacts."""

URI_PREFIX = "grenslan://artifacts/"

MAX_ARTIFACTS = 65536
"""Live artifacts held at once, across all applications, including publishes in progress."""

EXPIRED_KEPT = 1024
"""Ended records remembered at once, so an expired artifact answers as expired rather than not found.

Released records share this memory, so a repeated release answers released while it lasts.
"""

_SOURCES_KEPT = 65536
"""(owner, final URL) pairs whose ``source_id`` is remembered; the least recently used is forgotten first."""

_DIRECTORY_PREFIX = "grenslan-artifacts-"
_DIRECTORY_NAME = re.compile(r"grenslan-artifacts-([1-9][0-9]{0,9})-[0-9a-f]{16}")
_URI = re.compile(r"grenslan://artifacts/(art_[A-Za-z0-9_-]{43})")
_MEDIA_TYPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}")
_DRAIN_POLL_SECONDS = 0.01
_HASH_BLOCK = 1 << 20

_OWN_DIRECTORIES: set[str] = set()
"""Names of the directories the stores of this process created and have not yet removed."""

Availability = Literal["available", "expired", "corrupt", "unavailable", "released"]
type Representation = Literal["original", "text", "structured", "image"]
_AVAILABILITIES: dict[str, Availability] = {value: value for value in get_args(Availability)}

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
_TOO_LARGE = Issue(IssueCode.RESOURCE_LIMIT, "the upload is larger than the service accepts", retryable=False)
_NO_SPACE = Issue(
    IssueCode.RESOURCE_LIMIT,
    "the artifact could not be written: storage space for artifacts is exhausted or failing; retry later",
    retryable=True,
)
_EXPIRED = Issue(IssueCode.ARTIFACT_EXPIRED, "the artifact has expired", retryable=False)
_CORRUPT = Issue(IssueCode.INTEGRITY_ERROR, "the retained bytes no longer match their recorded digest", retryable=False)
_MISSING = Issue(IssueCode.ARTIFACT_UNAVAILABLE, "the retained bytes are no longer available", retryable=False)
_BUSY = Issue(
    IssueCode.ARTIFACT_UNAVAILABLE,
    "the artifact cannot be opened now: the service is out of resources; retry later",
    retryable=True,
)
# Errors that opening a file can meet when the process or system is short of descriptors or memory: they say
# nothing about the bytes, so they refuse only the reader that met them.
_TRANSIENT_OPEN_ERRORS = frozenset({errno.EMFILE, errno.ENFILE, errno.ENOMEM})
_REFUSALS: dict[Availability, Issue] = {
    "expired": _EXPIRED,
    "corrupt": _CORRUPT,
    "unavailable": _MISSING,
    "released": _NOT_FOUND,
}


class ArtifactRefused(Exception):
    """A refused delivery; ``issue`` says why and carries no internal detail.

    ``deliver`` raises it before yielding anything, and ``Delivery.chunks`` raises it
    mid-stream when the verified bytes can no longer be read in full.
    """

    def __init__(self, issue: Issue) -> None:
        super().__init__(issue.message)
        self.issue = issue


def artifact_id_from_uri(uri: str) -> str | None:
    """The artifact ID of a well-formed artifact URI, exactly as issued; ``None`` for anything else."""
    match = _URI.fullmatch(uri)
    return None if match is None else match.group(1)


def _availability(value: str) -> Availability:
    """``value`` as an ``Availability``; ``ValueError`` when it is not one."""
    try:
        return _AVAILABILITIES[value]
    except KeyError:
        raise ValueError(f"unknown artifact availability {value!r}") from None


def refusal_issue(availability: str) -> Issue | None:
    """The issue a delivery of an artifact remembered as ``availability`` is refused with; None while available."""
    return _REFUSALS.get(_availability(availability))


def _storage_failed(error: OSError) -> Published:
    """A full or failing disk is a storage limit, answered without the file's path."""
    _LOGGER.warning("an artifact could not be written (%s)", type(error).__name__)
    return Published(None, _NO_SPACE)


def _frozen(metadata: Mapping[str, Any]) -> Mapping[str, Any]:
    """A read-only deep copy of ``metadata``, so neither its giver nor anyone it is shown to can change it."""
    return MappingProxyType(copy.deepcopy(dict(metadata)))


def processing_key(processing: Mapping[str, Any]) -> str:
    """A processing record without when it was performed, as canonical JSON: what makes two derivations the same."""
    kept = {name: value for name, value in processing.items() if name != "performed_at"}
    return json.dumps(kept, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class ArtifactSettings:
    lifetime_seconds: float
    retain_after_delivery_seconds: float | None
    """How long a delivered artifact is kept afterwards; ``None`` when delivery does not shorten its life."""
    max_bytes: int
    """The bytes all retained artifacts may use together; the store's budget has this size."""
    max_bytes_per_application: int | None

    @classmethod
    def from_cache(cls, cache: Mapping[str, Any]) -> ArtifactSettings:
        """The settings in a validated configuration's ``cache`` section."""
        retain = cache.get("artifact_retain_after_delivery_ms")
        per_application = cache.get("max_artifact_bytes_per_application")
        return cls(
            lifetime_seconds=int(cache["artifact_lifetime_ms"]) / 1000,
            retain_after_delivery_seconds=None if retain is None else int(retain) / 1000,
            max_bytes=int(cache["max_artifact_bytes"]),
            max_bytes_per_application=None if per_application is None else int(per_application),
        )


@dataclass(frozen=True, slots=True)
class CaptureFacts:
    """What a producer observed: a web capture's URLs, or a supplied capture's label and none."""

    method: Literal["http", "browser", "upload"]
    requested_url: str | None
    final_url: str | None
    captured_at: float
    """Wall-clock seconds."""
    retrieval_conditions: tuple[str, ...] = ()
    """Conditions that qualify how the bytes were obtained, such as ``generated_by_page``."""
    browser_session_id: str | None = None
    """The public ID of the browser session a browser capture came from."""
    page_state_id: str | None = None
    """The public ID of the page state the bytes came from, when there was one (TC-061)."""
    cache_status: Literal["live", "hit", "revalidated", "offline", "supplied"] = "live"
    """How the bytes were obtained when the capture was made."""
    origin: Literal["web", "supplied"] = "web"
    supplied_label: str | None = None
    """The name a caller gave supplied content, for display only."""
    declared_media_type: str | None = None
    """The media type a supplied capture's label declared, reported in place of the artifact's own."""
    provider: str | None = None
    """The provider instance that produced the observation, when one did (TC-062 Provider fallback)."""


@dataclass(frozen=True, slots=True, eq=False)
class CaptureRecord:
    """One observation. Every artifact published from it shares this object, so a page state recorded
    on it is the one each of them reports. Its owner and IDs never change; only ``record_page_state``
    completes its facts."""

    capture_id: str
    source_id: str
    owner: Owner
    facts: CaptureFacts

    def record_page_state(self, page_state_id: str) -> None:
        """Record the page state a browser capture's bytes came from; it is recorded once."""
        if self.facts.browser_session_id is None:
            raise ValueError("only a browser capture has a page state")
        if self.facts.page_state_id is not None and self.facts.page_state_id != page_state_id:
            raise ValueError("this capture already records another page state")
        # The record is frozen so that its owner and IDs cannot be reassigned; its facts are completed here only.
        object.__setattr__(self, "facts", replace(self.facts, page_state_id=page_state_id))

    def record_conditions(self, conditions: tuple[str, ...]) -> None:
        """Add retrieval conditions known only once the observation was answered, each at most once, in order."""
        merged = tuple(dict.fromkeys(self.facts.retrieval_conditions + conditions))
        object.__setattr__(self, "facts", replace(self.facts, retrieval_conditions=merged))

    def to_wire(self, *, cache_status: str | None = None, media_type: str | None = None) -> dict[str, Any]:
        """The adopted ``Capture`` object for this observation."""
        wire: dict[str, Any] = {
            "source_id": self.source_id,
            "capture_id": self.capture_id,
            "origin": self.facts.origin,
            "captured_at": _timestamp(self.facts.captured_at),
            "method": self.facts.method,
            "cache_status": self.facts.cache_status if cache_status is None else cache_status,
        }
        if self.facts.requested_url is not None:
            wire["requested_url"] = self.facts.requested_url
        if self.facts.final_url is not None:
            wire["final_url"] = self.facts.final_url
        if self.facts.supplied_label is not None:
            wire["supplied_label"] = self.facts.supplied_label
        if self.facts.provider is not None:
            wire["provider"] = self.facts.provider
        if self.facts.retrieval_conditions:
            wire["retrieval_conditions"] = list(self.facts.retrieval_conditions)
        if self.facts.method == "browser" and self.facts.browser_session_id is not None:
            browser = {"browser_session_id": self.facts.browser_session_id}
            if self.facts.page_state_id is not None:
                browser["page_state_id"] = self.facts.page_state_id
            wire["browser"] = browser
        if media_type is not None:
            wire["media_type"] = self.facts.declared_media_type or media_type
        return wire


@dataclass(eq=False)
class Staged:
    """An upload written to the store but not yet an artifact: its file, size and SHA-256.

    It ends exactly once, committed as an artifact or discarded; until then its bytes stay reserved. The file
    is read-only and owner-only, and is read in place to detect its format.
    """

    store: ArtifactStore
    invocation: Invocation
    owner: Owner
    path: Path
    size: int
    sha256: str
    _ended: bool = False

    async def commit(self, capture: CaptureRecord, *, media_type: str) -> Published:
        """The staged file as an original artifact of ``capture``; a store that is stopping keeps nothing."""
        if self._ended:
            raise ValueError("the staged upload was already committed or discarded")
        self._ended = True
        return self.store._commit(self, capture, media_type)

    def discard(self) -> None:
        """Remove the file and release its bytes; a second call, or one after a commit, does nothing."""
        if not self._ended:
            self._ended = True
            self.store._abandon(self)


@dataclass(frozen=True, slots=True)
class Published:
    """A publish's or lookup's answer: exactly one of an adopted ``Artifact`` descriptor or an issue."""

    artifact: dict[str, Any] | None
    issue: Issue | None

    def __post_init__(self) -> None:
        if (self.artifact is None) == (self.issue is None):
            raise ValueError("an answer carries exactly one of an artifact and an issue")


@dataclass(frozen=True, slots=True)
class Rehashed:
    """A re-hash of retained bytes: the artifact's descriptor afterwards and the digest its bytes have now, or the
    issue that stopped them being read."""

    descriptor: dict[str, Any] | None
    actual_sha256: str | None
    issue: Issue | None


@dataclass(eq=False)
class _Blob:
    """Published bytes, kept once for every owner that holds a record of them."""

    handle: str
    path: Path
    size: int
    sha256: str
    expires_at: float
    expires_wall: float
    """When the publish that wrote the bytes ends: no record of them lives longer.

    It is an upper bound, not the end of the latest record: a delivery that shortens records leaves it as it
    is. The file itself is kept while any record holds it."""
    origin: _Artifact | None = None
    """The record the bytes were published as, whose media type, metadata and capture later records copy."""
    live: set[_Artifact] = field(default_factory=set)
    """Records of these bytes in the live index."""
    holders: set[_Artifact] = field(default_factory=set)
    """Live records, and ended records still read by a delivery: the file stays while there is one."""
    derived: bool = False
    """Whether a derived publish wrote these bytes; only such bytes are shared with other derived records."""


@dataclass(eq=False)
class _Artifact:
    artifact_id: str
    owner: Owner
    principal: object
    capture: CaptureRecord
    media_type: str
    metadata: Mapping[str, Any] | None
    """A read-only deep copy of the producer's metadata; every descriptor gets its own deep copy."""
    size: int
    sha256: str
    blob: _Blob
    created_wall: float
    expires_at: float
    expires_wall: float
    availability: Availability = "available"
    released_from: Availability | None = None
    """What the record was when its owner released it: ``available`` for a live artifact."""
    forget_at: float | None = None
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)
    readers: int = 0
    """Deliveries holding this artifact's file open."""
    representation: Representation = "original"
    parent: _Artifact | None = None
    """The original a derived record was made from; None for an original."""
    children: set[_Artifact] = field(default_factory=set)
    """Live derived records made from this original."""
    processing: Mapping[str, Any] | None = None
    """A read-only deep copy of a derived record's public ``Processing``."""
    key: str | None = None
    """A derived record's processing, without when it was performed, as canonical JSON."""

    def descriptor(self) -> dict[str, Any]:
        wire: dict[str, Any] = {
            "artifact_id": self.artifact_id,
            "uri": URI_PREFIX + self.artifact_id,
            "source_id": self.capture.source_id,
            "capture_id": self.capture.capture_id,
            "representation": self.representation,
            "media_type": self.media_type,
            "size_bytes": self.size,
            "sha256": self.sha256,
            "created_at": _timestamp(self.created_wall),
            "expires_at": _timestamp(self.expires_wall),
            "availability": self.availability,
        }
        if self.metadata is not None:
            wire["metadata"] = copy.deepcopy(dict(self.metadata))
        if self.parent is not None:
            wire["parent_artifact_ids"] = [self.parent.artifact_id]
            wire["processing"] = copy.deepcopy(dict(self.processing or {}))
        return wire


def _process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError, OverflowError, ValueError:
        # A pid too large for the platform cannot belong to a running process.
        return False
    except PermissionError:
        return True
    return True


def _is_stale(name: str, pid: int) -> bool:
    if pid == os.getpid():
        return name not in _OWN_DIRECTORIES
    return not _process_exists(pid)


def _remove_stale_directories(root: Path) -> None:
    """Remove this user's artifact directories that no running store owns."""
    uid = os.getuid()
    for entry in root.iterdir():
        match = _DIRECTORY_NAME.fullmatch(entry.name)
        if match is None:
            continue
        try:
            status = entry.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(status.st_mode) or status.st_uid != uid or not _is_stale(entry.name, int(match.group(1))):
            continue
        try:
            shutil.rmtree(entry)
        except OSError as error:
            _LOGGER.warning("could not remove a previous process's artifact directory (%s)", type(error).__name__)


def _measure(fd: int) -> tuple[int, str]:
    """The size and SHA-256 of everything an open file descriptor reads, from its start."""
    digest = hashlib.sha256()
    offset = 0
    while block := os.pread(fd, _HASH_BLOCK, offset):
        digest.update(block)
        offset += len(block)
    return offset, digest.hexdigest()


class Delivery:
    """One verified artifact, read from the open file that was hashed, while its ``deliver`` context is open.

    ``descriptor`` is the artifact's ``Artifact`` descriptor once its bytes
    were verified, or as of ``complete`` once that has been called; ``current``
    takes it again. Once its owner has released the artifact, the descriptor is
    ``found``, the one it had when the delivery began, with availability
    ``released`` (AD-435).
    """

    __slots__ = ("_complete", "_fd", "_found", "_open", "_record", "descriptor", "media_type", "sha256", "size")

    def __init__(self, record: _Artifact, fd: int, complete: Callable[[], None], found: dict[str, Any]) -> None:
        self._found = found
        self.descriptor: dict[str, Any] = self._current(record)
        self.media_type = record.media_type
        self.size = record.size
        self.sha256 = record.sha256
        self._record = record
        self._fd = fd
        self._complete = complete
        self._open = True

    async def chunks(self, size: int = 65536) -> AsyncGenerator[bytes]:
        """The artifact's bytes from the start, in pieces of at most ``size`` bytes."""
        if size < 1:
            raise ValueError("a chunk holds at least one byte")
        offset = 0
        while offset < self.size:
            if not self._open:
                raise RuntimeError("a delivery is read only while its context is open")
            try:
                # The read runs in a worker thread so a large artifact never stalls the event loop.
                block = await anyio.to_thread.run_sync(os.pread, self._fd, min(size, self.size - offset), offset)
            except OSError as error:
                _LOGGER.warning("an artifact read failed mid-stream (%s)", type(error).__name__)
                raise ArtifactRefused(_MISSING) from None
            if not block:
                # The verified file shrank under the reader: never present a partial artifact as whole.
                raise ArtifactRefused(_MISSING)
            offset += len(block)
            yield block

    async def read_all(self) -> bytes:
        """The whole artifact."""
        return b"".join([block async for block in self.chunks(_HASH_BLOCK)])

    def complete(self) -> None:
        """Record that the whole artifact was delivered, which may shorten its remaining life.

        The descriptor is taken again afterwards, so it shows the life as it now stands. Once the
        ``deliver`` context has closed, this does nothing.
        """
        if not self._open:
            return
        self._complete()
        self.descriptor = self._current(self._record)

    def current(self) -> dict[str, Any]:
        """The artifact's descriptor as it stands now."""
        return self._current(self._record)

    def _current(self, record: _Artifact) -> dict[str, Any]:
        if record.availability != "released":
            return record.descriptor()
        released = copy.deepcopy(self._found)
        released["availability"] = "released"
        return released

    def _close(self) -> None:
        self._open = False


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
        """Records remembered after their bytes were removed: expired, corrupt, unavailable or released."""
        self._retiring: set[_Artifact] = set()
        """Records out of the live index whose file and bytes wait for their last reader."""
        self._end_listeners: list[Callable[[str], None]] = []
        """Called with an artifact's ID when it ends, however it ends."""
        self._forget_listeners: list[Callable[[str], None]] = []
        """Called with an artifact's ID when no record of it is kept any longer, live or remembered."""
        self._blobs: dict[str, _Blob] = {}
        """Bytes on disk, by internal handle, until no record holds them."""
        self._blob_listeners: list[Callable[[str], None]] = []
        """Called with a blob's handle when its last live record ends."""
        self._sources: OrderedDict[tuple[Owner, str], str] = OrderedDict()
        self._derived_blobs: dict[tuple[str, str, int], _Blob] = {}
        """The latest bytes a derived publish wrote, by application, SHA-256 and size."""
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
        _OWN_DIRECTORIES.add(directory.name)
        self._directory = directory
        if reach is not None:
            reach.on_replace(self.recheck)

    # Captures

    def open_capture(self, context: InvocationContext, facts: CaptureFacts) -> CaptureRecord:
        """A new capture of one observation for ``context``'s owner."""
        if facts.method not in ("http", "browser") or facts.origin != "web":
            raise ValueError("a web capture is made by http or browser")
        if (
            facts.requested_url is None
            or facts.final_url is None
            or not facts.requested_url.startswith(("http://", "https://"))
            or not facts.final_url.startswith(("http://", "https://"))
        ):
            raise ValueError("a web capture has http or https URLs")
        owner = owner_of(context)
        return CaptureRecord("cap_" + secrets.token_urlsafe(16), self._source_id(owner, facts.final_url), owner, facts)

    def open_supplied_capture(
        self,
        context: InvocationContext,
        *,
        label: str | None,
        captured_at: float,
        conditions: tuple[str, ...] = (),
        declared_media_type: str | None = None,
    ) -> CaptureRecord:
        """A new capture of content the caller supplied: no URLs, and a source of its own every time.

        ``declared_media_type``, when given, is the media type the capture reports instead of its artifact's.
        """
        facts = CaptureFacts(
            method="upload",
            requested_url=None,
            final_url=None,
            captured_at=captured_at,
            retrieval_conditions=conditions,
            cache_status="supplied",
            origin="supplied",
            supplied_label=label,
            declared_media_type=declared_media_type,
        )
        return CaptureRecord(
            "cap_" + secrets.token_urlsafe(16), "src_" + secrets.token_urlsafe(16), owner_of(context), facts
        )

    def _source_id(self, owner: Owner, final_url: str) -> str:
        """The ``source_id`` of ``final_url`` for ``owner``, stable while it is remembered."""
        key = (owner, final_url)
        source_id = self._sources.get(key)
        if source_id is None:
            source_id = "src_" + secrets.token_urlsafe(16)
            self._sources[key] = source_id
            while len(self._sources) > _SOURCES_KEPT:
                self._sources.popitem(last=False)
        else:
            self._sources.move_to_end(key)
        return source_id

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
        """Retain ``chunks`` as an original artifact of ``capture`` for ``invocation``'s owner.

        The store closes ``chunks`` (when it has ``aclose``) before returning, whatever the outcome.
        """
        try:
            return await self._publish(invocation, capture, chunks, media_type=media_type, metadata=metadata)
        finally:
            aclose = getattr(chunks, "aclose", None)
            if aclose is not None:
                await aclose()

    async def _publish(
        self,
        invocation: Invocation,
        capture: CaptureRecord,
        chunks: AsyncIterator[bytes],
        *,
        media_type: str,
        metadata: Mapping[str, Any] | None,
    ) -> Published:
        context = invocation.context
        owner = owner_of(context)
        if invocation.principal is None:
            raise ValueError("an artifact is published only for an invocation with its principal")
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
        try:
            written = await self._write(owner[0], chunks)
        finally:
            self._publishing -= 1
        if isinstance(written, Published):
            return written
        path, size, sha256 = written
        return self._record(invocation, owner, capture, path, size, sha256, media_type=media_type, metadata=metadata)

    def _record(
        self,
        invocation: Invocation,
        owner: Owner,
        capture: CaptureRecord,
        path: Path,
        size: int,
        sha256: str,
        *,
        media_type: str,
        metadata: Mapping[str, Any] | None,
    ) -> Published:
        """Enter a written file as an original artifact of ``capture``; its bytes are already reserved."""
        now, wall = self._clock(), self._wall()
        blob = _Blob(
            handle=secrets.token_hex(16),
            path=path,
            size=size,
            sha256=sha256,
            expires_at=now + self._settings.lifetime_seconds,
            expires_wall=wall + self._settings.lifetime_seconds,
        )
        record = _Artifact(
            artifact_id="art_" + secrets.token_urlsafe(32),
            owner=owner,
            principal=invocation.principal,
            capture=capture,
            media_type=media_type,
            metadata=None if metadata is None else _frozen(metadata),
            size=blob.size,
            sha256=blob.sha256,
            blob=blob,
            created_wall=wall,
            expires_at=blob.expires_at,
            expires_wall=blob.expires_wall,
        )
        blob.origin = record
        self._blobs[blob.handle] = blob
        self._enter(record)
        return Published(record.descriptor(), None)

    # Staged uploads

    async def stage(
        self, invocation: Invocation, chunks: AsyncIterator[bytes], *, max_bytes: int
    ) -> Staged | Published:
        """Write ``chunks`` to a staged file for ``invocation``'s owner: kept, but no artifact until committed.

        The bytes are reserved as they arrive and the record slot is held until the staged file is committed
        or discarded. More than ``max_bytes`` is refused; a refused, failed or interrupted write keeps nothing.
        The store closes ``chunks`` (when it has ``aclose``) before returning.
        """
        try:
            context = invocation.context
            if invocation.principal is None:
                raise ValueError("an upload is staged only for an invocation with its principal")
            if self._closed:
                return Published(None, _STOPPING)
            if not self._fetchable(context):
                return Published(None, _NOT_FETCHABLE)
            self.expire()
            if len(self._live) + self._publishing >= MAX_ARTIFACTS:
                return Published(None, _FULL)
            owner = owner_of(context)
            self._publishing += 1
            try:
                written = await self._write(owner[0], chunks, max_bytes=max_bytes)
            except BaseException:
                self._publishing -= 1
                raise
            if isinstance(written, Published):
                self._publishing -= 1
                return written
            path, size, sha256 = written
            return Staged(self, invocation, owner, path, size, sha256)
        finally:
            aclose = getattr(chunks, "aclose", None)
            if aclose is not None:
                await aclose()

    def _commit(self, staged: Staged, capture: CaptureRecord, media_type: str) -> Published:
        if capture.owner != staged.owner:
            raise ValueError("a capture is published into only by its own owner")
        if _MEDIA_TYPE.fullmatch(media_type) is None:
            raise ValueError("an artifact needs a type/subtype media type")
        self._publishing -= 1
        if self._closed:
            self._discard_file(staged.path, staged.owner[0], staged.size)
            return Published(None, _STOPPING)
        return self._record(
            staged.invocation,
            staged.owner,
            capture,
            staged.path,
            staged.size,
            staged.sha256,
            media_type=media_type,
            metadata=None,
        )

    def _abandon(self, staged: Staged) -> None:
        self._publishing -= 1
        self._discard_file(staged.path, staged.owner[0], staged.size)

    def _discard_file(self, path: Path, application: str, size: int) -> None:
        path.unlink(missing_ok=True)
        self._release(application, size)

    async def _write(
        self, application: str, chunks: AsyncIterator[bytes], *, max_bytes: int | None = None
    ) -> tuple[Path, int, str] | Published:
        """Write ``chunks`` to a new owner-only file, reserving their bytes as they arrive, and make it read-only.

        Answers the file, its size and SHA-256, or the refusal; a refused or failed write keeps nothing. More
        than ``max_bytes``, when given, is refused.
        """
        path = self._directory / secrets.token_hex(16)
        reserved = 0
        digest = hashlib.sha256()
        kept = False
        try:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            except OSError as error:
                return _storage_failed(error)
            try:
                stream = os.fdopen(fd, "wb")
            except OSError as error:
                os.close(fd)
                return _storage_failed(error)
            try:
                # Only the storage calls are guarded: an error from the producer's chunks, such as a
                # network failure, propagates as it is.
                async for chunk in chunks:
                    if self._closed:
                        return Published(None, _STOPPING)
                    if max_bytes is not None and reserved + len(chunk) > max_bytes:
                        return Published(None, _TOO_LARGE)
                    if not self._reserve(application, len(chunk)):
                        return Published(None, _FULL)
                    reserved += len(chunk)
                    try:
                        # The write runs in a worker thread so a large artifact never stalls the event loop.
                        await anyio.to_thread.run_sync(stream.write, chunk)
                    except OSError as error:
                        return _storage_failed(error)
                    digest.update(chunk)
                try:
                    os.fchmod(stream.fileno(), 0o400)
                    stream.close()
                except OSError as error:
                    return _storage_failed(error)
            finally:
                # Already closed after a complete write; otherwise the partial file is discarded below anyway.
                with contextlib.suppress(OSError):
                    stream.close()
            if self._closed:
                return Published(None, _STOPPING)
            kept = True
            return path, reserved, digest.hexdigest()
        finally:
            if not kept:
                path.unlink(missing_ok=True)
                self._release(application, reserved)

    # Derived representations

    async def publish_derived(
        self,
        invocation: Invocation,
        parent_artifact_id: str,
        data: bytes,
        *,
        representation: Literal["text", "structured", "image"],
        media_type: str,
        processing: Mapping[str, Any],
    ) -> Published:
        """Retain ``data`` as a derived representation of the caller's own live original ``parent_artifact_id``.

        The record shares its parent's capture and expiry and ends when its parent does. It is refused as a
        publish is, and an original that is not the caller's, not live or itself derived is not found. Bytes
        identical to those of a live derived record of the same application, whose publish ends no earlier than
        the new record, are shared rather than written again, and the new record holds them as long as it lives.
        The total budget counts shared bytes once and each record's application share counts them in full.
        """
        context = invocation.context
        owner = owner_of(context)
        if invocation.principal is None:
            raise ValueError("an artifact is published only for an invocation with its principal")
        if representation not in ("text", "structured", "image"):
            raise ValueError("a derived representation is text, structured or an image")
        if _MEDIA_TYPE.fullmatch(media_type) is None:
            raise ValueError("an artifact needs a type/subtype media type")
        if self._closed:
            return Published(None, _STOPPING)
        if not self._fetchable(context):
            return Published(None, _NOT_FETCHABLE)
        self.expire()
        parent = self._live.get(parent_artifact_id)
        if parent is None or parent.owner != owner or parent.parent is not None:
            return Published(None, _NOT_FOUND)
        if len(self._live) + self._publishing >= MAX_ARTIFACTS:
            return Published(None, _FULL)
        application = owner[0]
        sha256 = hashlib.sha256(data).hexdigest()
        blob = self._derived_blobs.get((application, sha256, len(data)))
        if blob is not None and blob.live and blob.expires_at >= parent.expires_at:
            if not self._fits_share(application, blob.size):
                return Published(None, _FULL)
            self._application_bytes[application] += blob.size
        else:
            self._publishing += 1
            try:
                written = await self._write(application, _once(data))
            finally:
                self._publishing -= 1
            if isinstance(written, Published):
                return written
            path, size, digest = written
            if self._live.get(parent_artifact_id) is not parent:
                # The parent ended while the bytes were written: a child is never left without it.
                path.unlink(missing_ok=True)
                self._release(application, size)
                return Published(None, _NOT_FOUND)
            blob = _Blob(
                handle=secrets.token_hex(16),
                path=path,
                size=size,
                sha256=digest,
                expires_at=parent.expires_at,
                expires_wall=parent.expires_wall,
                derived=True,
            )
            self._blobs[blob.handle] = blob
            self._derived_blobs[(application, digest, size)] = blob
        record = _Artifact(
            artifact_id="art_" + secrets.token_urlsafe(32),
            owner=owner,
            principal=invocation.principal,
            capture=parent.capture,
            media_type=media_type,
            metadata=None,
            size=blob.size,
            sha256=blob.sha256,
            blob=blob,
            created_wall=self._wall(),
            expires_at=parent.expires_at,
            expires_wall=parent.expires_wall,
            representation=representation,
            parent=parent,
            processing=_frozen(processing),
            key=processing_key(processing),
        )
        if blob.origin is None:
            blob.origin = record
        parent.children.add(record)
        self._enter(record)
        return Published(record.descriptor(), None)

    def derived_of(
        self, context: InvocationContext, parent_artifact_id: str, representation: str, processing: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """The descriptor of ``context``'s live derived record of its original ``parent_artifact_id`` with this
        representation and processing (``performed_at`` aside); None when there is none."""
        self.expire()
        parent = self._live.get(parent_artifact_id)
        if parent is None or parent.owner != owner_of(context) or not self._fetchable(context):
            return None
        key = processing_key(processing)
        for child in parent.children:
            if child.representation == representation and child.key == key and self._live.get(child.artifact_id):
                return child.descriptor()
        return None

    def children_of(self, context: InvocationContext, original_id: str) -> list[dict[str, Any]]:
        """The descriptors of the live derived records of ``context``'s live original ``original_id``, newest
        first; empty for anyone else's original, an unknown or ended one, or when ``context`` may not fetch."""
        self.expire()
        parent = self._live.get(original_id)
        if parent is None or parent.owner != owner_of(context) or not self._fetchable(context):
            return []
        children = sorted(parent.children, key=lambda child: child.created_wall, reverse=True)
        return [child.descriptor() for child in children]

    def original_of(self, context: InvocationContext, artifact_id: str) -> str | None:
        """The ID of the original ``context``'s artifact was made from: its own for an original, its parent's for a
        derived record; None when the artifact is not one ``context`` may access."""
        record = self._access(context, artifact_id)
        if record is None:
            return None
        return record.artifact_id if record.parent is None else record.parent.artifact_id

    def _reserve(self, application: str, size: int) -> bool:
        """Reserve ``size`` new bytes: from the application's share and from the total budget."""
        if not self._fits_share(application, size):
            return False
        if not self._budget.try_reserve(size):
            return False
        self._application_bytes[application] += size
        return True

    def _fits_share(self, application: str, size: int) -> bool:
        share = self._settings.max_bytes_per_application
        return share is None or self._application_bytes[application] + size <= share

    def _release(self, application: str, size: int) -> None:
        """Release bytes reserved by ``_reserve``."""
        if size == 0:
            return
        self._budget.release(size)
        self._release_share(application, size)

    def _release_share(self, application: str, size: int) -> None:
        if size == 0:
            return
        self._application_bytes[application] -= size
        if self._application_bytes[application] == 0:
            del self._application_bytes[application]

    def _enter(self, record: _Artifact) -> None:
        """Put a new record in the live index, as a holder of its bytes, with its expiry timer."""
        self._live[record.artifact_id] = record
        record.blob.live.add(record)
        record.blob.holders.add(record)
        self._schedule(record)

    # Shared bytes

    def blob_of(self, context: InvocationContext, artifact_id: str) -> str | None:
        """The internal handle of the bytes of ``context``'s own live artifact; None for anything else."""
        record = self._owned(context, artifact_id)
        if record is None or self._live.get(artifact_id) is not record:
            return None
        return record.blob.handle

    def fetchable(self, context: InvocationContext) -> bool:
        """Whether ``context`` may be given artifacts: ``artifact_get`` is permitted and in its profile."""
        return self._fetchable(context)

    def blob_available(self, handle: str) -> bool:
        """Whether the bytes of ``handle`` are still held by a live record, so another owner may attach to them."""
        self.expire()
        blob = self._blobs.get(handle)
        return blob is not None and bool(blob.live)

    def attach(self, invocation: Invocation, handle: str) -> tuple[Published, bool]:
        """A record of the bytes ``handle`` for ``invocation``'s owner, and whether it was created now.

        The owner's own live record of them is answered as it is. Otherwise a new record is made, of the same
        observation (its ``capture_id``, facts and URLs) under the owner's own ``source_id``, with its own ID and
        creation time, and the expiry of the bytes' publish, so attaching never extends how long they are kept.
        It counts the full size against the owner's application share and nothing against the total budget,
        which the bytes already count against. It is refused as a publish would be: when the store is stopping,
        the context may not fetch artifacts, the record bound is reached or the share would be exceeded. Bytes
        no live record holds, or an unknown handle, are not found.
        """
        context = invocation.context
        owner = owner_of(context)
        if invocation.principal is None:
            raise ValueError("an artifact is attached only for an invocation with its principal")
        if self._closed:
            return Published(None, _STOPPING), False
        if not self._fetchable(context):
            return Published(None, _NOT_FETCHABLE), False
        self.expire()
        blob = self._blobs.get(handle)
        # Derived bytes are never attached: a derived record exists only beside its owner's original.
        if blob is None or not blob.live or blob.origin is None or blob.derived:
            return Published(None, _NOT_FOUND), False
        for held in blob.live:
            if held.owner == owner:
                return Published(held.descriptor(), None), False
        if len(self._live) + self._publishing >= MAX_ARTIFACTS:
            return Published(None, _FULL), False
        application = owner[0]
        if not self._fits_share(application, blob.size):
            return Published(None, _FULL), False
        self._application_bytes[application] += blob.size
        origin = blob.origin
        # A capture record of the caller's own, of the same observation: its facts are complete once the
        # observation was answered, so they are shared as they are.
        capture = CaptureRecord(
            origin.capture.capture_id,
            (
                origin.capture.source_id
                if origin.capture.facts.final_url is None
                else self._source_id(owner, origin.capture.facts.final_url)
            ),
            owner,
            origin.capture.facts,
        )
        record = _Artifact(
            artifact_id="art_" + secrets.token_urlsafe(32),
            owner=owner,
            principal=invocation.principal,
            capture=capture,
            media_type=origin.media_type,
            metadata=origin.metadata,
            size=blob.size,
            sha256=blob.sha256,
            blob=blob,
            created_wall=self._wall(),
            expires_at=blob.expires_at,
            expires_wall=blob.expires_wall,
        )
        self._enter(record)
        return Published(record.descriptor(), None), True

    def add_blob_end_listener(self, listener: Callable[[str], None]) -> None:
        """Call ``listener`` with the handle of bytes whose last live record ends, however it ends."""
        self._blob_listeners.append(listener)

    # Lookup

    def describe(self, context: InvocationContext, artifact_id: str) -> Published:
        """The descriptor of ``context``'s artifact, live or remembered; otherwise not found."""
        record = self._access(context, artifact_id)
        if record is None:
            return Published(None, _NOT_FOUND)
        return Published(record.descriptor(), None)

    def capture_of(self, context: InvocationContext, artifact_id: str) -> dict[str, Any] | None:
        """The public ``Capture`` of ``context``'s own artifact, live or remembered; None for anyone else's.

        It checks ownership only, not whether ``context`` may fetch artifacts or whether the artifact was
        released: a caller discloses it only alongside an answer that has already passed that access check,
        as ``artifact_get`` does.
        """
        record = self._owned(context, artifact_id)
        if record is None:
            return None
        # A derived record's capture observed its original, so it reports the original's media type.
        source = record if record.parent is None else record.parent
        return record.capture.to_wire(media_type=source.media_type)

    def record_of(self, context: InvocationContext, artifact_id: str) -> dict[str, Any] | None:
        """The descriptor of ``context``'s own record, live or remembered, released included; None for anyone
        else's, for an unknown ID, or when ``context`` may not fetch artifacts."""
        record = self._owned(context, artifact_id)
        if record is None or not self._fetchable(context):
            return None
        return record.descriptor()

    def capture_record(
        self, context: InvocationContext, capture_id: str
    ) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]] | None:
        """The public ``Capture`` with ``capture_id`` and the descriptors of every original it kept (a browser
        observation keeps its page, frames and screenshot), live ones first, each in the order published, for
        ``context``'s own capture, live or remembered; None for anyone else's, an unknown ID, or when ``context``
        may not fetch artifacts. The capture reports the first one's media type."""
        if not self._fetchable(context):
            return None
        self.expire()
        owner = owner_of(context)
        kept = [
            record
            for record in (*self._live.values(), *self._expired.values())
            if record.parent is None and record.owner == owner and record.capture.capture_id == capture_id
        ]
        if not kept:
            return None
        return kept[0].capture.to_wire(media_type=kept[0].media_type), tuple(record.descriptor() for record in kept)

    def source_url(self, context: InvocationContext, source_id: str) -> str | None:
        """The final URL ``context``'s owner was given ``source_id`` for, while it is remembered; None otherwise."""
        owner = owner_of(context)
        for (holder, final_url), known in self._sources.items():
            if holder == owner and known == source_id:
                return final_url
        return None

    def _access(self, context: InvocationContext, artifact_id: str) -> _Artifact | None:
        """The shared access check: the exact owner's unreleased record, when that context may fetch artifacts."""
        record = self._owned(context, artifact_id)
        if record is None or record.availability == "released" or not self._fetchable(context):
            return None
        return record

    def _owned(self, context: InvocationContext, artifact_id: str) -> _Artifact | None:
        """``context``'s own record, live or remembered, by exact owner; None for anyone else's or an unknown ID."""
        self.expire()
        record = self._live.get(artifact_id) or self._expired.get(artifact_id)
        if record is None or record.owner != owner_of(context):
            return None
        return record

    def record_metadata(
        self, context: InvocationContext, artifact_id: str, metadata: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Replace the metadata of ``context``'s own live artifact with a read-only copy of ``metadata``: its new
        descriptor, or None when the artifact is not ``context``'s or is no longer live.

        It is for metadata known only once the call that published the artifact was answered, such as the frame a
        DOM came from; the caller records it before any answer discloses the artifact.
        """
        record = self._owned(context, artifact_id)
        if record is None or self._live.get(artifact_id) is not record or record.availability != "available":
            return None
        record.metadata = _frozen(metadata)
        return record.descriptor()

    # Release

    def release(self, context: InvocationContext, artifact_id: str) -> Published:
        """Release ``context``'s own artifact at once, live or remembered; otherwise not found.

        A live artifact leaves the index now: its file and bytes go at once, or when its last open
        delivery exits. A remembered record has already given up its bytes. Either way the record is
        remembered as released, so a repeated release answers the same until it is forgotten.
        """
        record = self._owned(context, artifact_id)
        if record is None:
            return Published(None, _NOT_FOUND)
        if self._live.get(record.artifact_id) is record:
            record.released_from = "available"
            self._end(record, "released")
        elif record.availability != "released":
            record.released_from = record.availability
            record.availability = "released"
        return Published(record.descriptor(), None)

    # Delivery

    @asynccontextmanager
    async def deliver(self, context: InvocationContext, artifact_id: str) -> AsyncIterator[Delivery]:
        """``context``'s artifact, verified against its recorded size and digest, for as long as the context is open.

        Raises ``ArtifactRefused`` before yielding when the artifact is not found, has expired, or its
        bytes are corrupt, missing or unreadable; an unreadable artifact is then remembered as unavailable, with
        every other record of its bytes. A file that cannot be opened only because the service is short of
        descriptors or memory refuses this reader, retryable, and leaves every record as it was.
        """
        record = self._access(context, artifact_id)
        if record is None:
            raise ArtifactRefused(_NOT_FOUND)
        if record.availability != "available":
            raise ArtifactRefused(_REFUSALS[record.availability])
        found = record.descriptor()
        async with self._measured(record) as (fd, size, sha256):
            if (size, sha256) != (record.size, record.sha256):
                self._damaged(record.blob, "corrupt")
                raise ArtifactRefused(_CORRUPT)
            delivery = Delivery(record, fd, lambda: self._delivered(record), found)
            try:
                yield delivery
            finally:
                delivery._close()

    @asynccontextmanager
    async def _measured(self, record: _Artifact) -> AsyncIterator[tuple[int, int, str]]:
        """``record``'s file, open, with the size and SHA-256 it reads now, while the context is open.

        The record counts as a reader from before the first await until the context closes, so cleanup waits for
        it. A file that cannot be opened or read is remembered as unavailable, with every other record of its
        bytes, and refused; one that cannot be opened only because the service is short of descriptors or memory is
        refused, retryable, and every record is left as it was.
        """
        record.readers += 1
        self._readers += 1
        fd: int | None = None
        try:
            try:
                fd = os.open(record.blob.path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            except OSError as error:
                if error.errno in _TRANSIENT_OPEN_ERRORS:
                    _LOGGER.warning("an artifact could not be opened for reading (%s)", errno.errorcode[error.errno])
                    raise ArtifactRefused(_BUSY) from None
                self._damaged(record.blob, "unavailable")
                raise ArtifactRefused(_MISSING) from None
            try:
                size, sha256 = await anyio.to_thread.run_sync(_measure, fd)
            except OSError as error:
                _LOGGER.warning("an artifact could not be read for verification (%s)", type(error).__name__)
                self._damaged(record.blob, "unavailable")
                raise ArtifactRefused(_MISSING) from None
            yield fd, size, sha256
        finally:
            if fd is not None:
                os.close(fd)
            record.readers -= 1
            self._readers -= 1
            self._remove_unread(record)

    async def rehash(self, context: InvocationContext, artifact_id: str) -> Rehashed:
        """The digest ``context``'s live artifact's retained bytes have now (TC-040).

        Bytes that no longer match their recorded digest end every live record of them as corrupt, as a delivery
        would. An artifact that is not found, has ended or cannot be read answers the issue a delivery would be
        refused with, and no digest.
        """
        record = self._access(context, artifact_id)
        if record is None:
            return Rehashed(None, None, _NOT_FOUND)
        if record.availability != "available":
            return Rehashed(record.descriptor(), None, _REFUSALS[record.availability])
        try:
            async with self._measured(record) as (_, size, sha256):
                if (size, sha256) != (record.size, record.sha256):
                    self._damaged(record.blob, "corrupt")
        except ArtifactRefused as refused:
            return Rehashed(record.descriptor(), None, refused.issue)
        return Rehashed(record.descriptor(), sha256, None)

    def delivery_refusal(self, context: InvocationContext, delivery: Delivery) -> Issue | None:
        """What stops ``delivery`` from going on now, or None when its verified bytes may still be sent.

        The delivery's own record must still be held, live or remembered, by ``context``, and the context
        may still fetch artifacts. A release by its owner does not stop it (AD-435); expiry, corruption or
        unavailability found meanwhile answers with its own issue, even when the owner released the record
        afterwards, and a record removed by revocation or forgotten answers not found.
        """
        self.expire()
        record = delivery._record
        artifact_id = record.artifact_id
        held = self._live.get(artifact_id) or self._expired.get(artifact_id)
        if held is not record or record.owner != owner_of(context) or not self._fetchable(context):
            return _NOT_FOUND
        # Only a release of a live artifact lets the delivery go on; a record that had already expired or
        # been found damaged keeps that answer.
        ending = record.released_from if record.availability == "released" else record.availability
        if ending == "available":
            return None
        return _NOT_FOUND if ending is None else _REFUSALS[ending]

    def _delivered(self, record: _Artifact) -> None:
        grace = self._settings.retain_after_delivery_seconds
        if grace is None or self._live.get(record.artifact_id) is not record:
            return
        cut = record.expires_at - (self._clock() + grace)
        if cut <= 0:
            return
        end, end_wall = record.expires_at - cut, record.expires_wall - cut
        # Derived records never outlive their original, so they are shortened with it.
        for shortened in (record, *record.children):
            if shortened.expires_at <= end:
                continue
            shortened.expires_at, shortened.expires_wall = end, end_wall
            if shortened.timer is not None:
                shortened.timer.cancel()
            self._schedule(shortened)

    def _damaged(self, blob: _Blob, availability: Availability) -> None:
        """End every live record of bytes found corrupt or unavailable, remembered as ``availability``."""
        for record in list(blob.live):
            self._end(record, availability)

    def _end(self, record: _Artifact, availability: Availability) -> None:
        """Take a live artifact out of service and remember it as ``availability``."""
        if self._live.get(record.artifact_id) is not record:
            return
        now = self._clock()
        self._discard(record)
        record.availability = availability
        record.forget_at = now + self._settings.lifetime_seconds
        self._expired[record.artifact_id] = record
        while len(self._expired) > EXPIRED_KEPT:
            forgotten, _ = self._expired.popitem(last=False)
            self._forgotten(forgotten)
        # Derived records end with their original: released or expired as it was, otherwise unavailable.
        for child in list(record.children):
            if availability == "released":
                child.released_from = "available"
            self._end(child, availability if availability in ("released", "expired") else "unavailable")

    # Expiry

    def expire(self) -> None:
        """Expire live artifacts past their lifetime and forget remembered records past their keeping time."""
        now = self._clock()
        for record in list(self._live.values()):
            if now >= record.expires_at:
                self._end(record, "expired")
        for artifact_id, record in list(self._expired.items()):
            if record.forget_at is not None and now >= record.forget_at:
                del self._expired[artifact_id]
                self._forgotten(artifact_id)

    def _discard(self, record: _Artifact) -> None:
        """Take a live artifact out of the index; its file and bytes go once nobody is reading it.

        Every way a live artifact ends (expiry, release, revocation, a failed delivery check, shutdown) comes
        through here, so each end listener hears of it once.
        """
        if record.timer is not None:
            record.timer.cancel()
            record.timer = None
        del self._live[record.artifact_id]
        if record.parent is not None:
            record.parent.children.discard(record)
        blob = record.blob
        blob.live.discard(record)
        self._retiring.add(record)
        self._remove_unread(record)
        for listener in self._end_listeners:
            listener(record.artifact_id)
        if not blob.live:
            for blob_listener in self._blob_listeners:
                blob_listener(blob.handle)

    def add_end_listener(self, listener: Callable[[str], None]) -> None:
        """Call ``listener`` with the ID of each live artifact that leaves the index, for whatever reason."""
        self._end_listeners.append(listener)

    def add_forget_listener(self, listener: Callable[[str], None]) -> None:
        """Call ``listener`` with an artifact's ID once no record of it is kept, live or remembered: its remembered
        record passed its keeping time or the bound on remembered records, or revocation removed it."""
        self._forget_listeners.append(listener)

    def _forgotten(self, artifact_id: str) -> None:
        for listener in self._forget_listeners:
            listener(artifact_id)

    def _remove_unread(self, record: _Artifact) -> None:
        """Release a retired record's share once its last reader has gone, and with the last holder of its bytes,
        delete their file and release them from the total budget."""
        if record.readers > 0 or record not in self._retiring:
            return
        self._retiring.discard(record)
        self._release_share(record.owner[0], record.size)
        blob = record.blob
        blob.holders.discard(record)
        if not blob.holders and self._blobs.get(blob.handle) is blob:
            del self._blobs[blob.handle]
            index = (record.owner[0], blob.sha256, blob.size)
            if self._derived_blobs.get(index) is blob:
                del self._derived_blobs[index]
            blob.path.unlink(missing_ok=True)
            self._budget.release(blob.size)

    def _schedule(self, record: _Artifact) -> None:
        delay = max(0.0, record.expires_at - self._clock())
        record.timer = asyncio.get_running_loop().call_later(delay, self._on_timer, record)

    def _on_timer(self, record: _Artifact) -> None:
        record.timer = None
        if self._live.get(record.artifact_id) is not record:
            return
        if self._clock() >= record.expires_at:
            self._end(record, "expired")
        else:
            self._schedule(record)

    # Revocation

    def recheck(self) -> None:
        """Delete every artifact, live or remembered, whose publishing principal no longer reaches its owner."""
        if self._reach is None:
            return
        reach = self._reach

        def reaches(record: _Artifact) -> bool:
            return reach.still_reaches(record.principal, record.owner, ARTIFACT_TOOL)

        for record in [*self._live.values(), *self._expired.values()]:
            # A derived record goes with an original whose publishing principal no longer reaches its owner.
            if reaches(record) and (record.parent is None or reaches(record.parent)):
                continue
            if self._live.get(record.artifact_id) is record:
                self._discard(record)
            else:
                del self._expired[record.artifact_id]
            self._forgotten(record.artifact_id)

    # Shutdown

    async def shutdown(self, *, drain_seconds: float) -> None:
        """Refuse new publishes, wait up to ``drain_seconds`` for active reads, then delete every artifact."""
        self._closed = True
        with anyio.move_on_after(drain_seconds):
            while self._readers > 0:
                await asyncio.sleep(_DRAIN_POLL_SECONDS)
        for record in list(self._live.values()):
            self._discard(record)
        # Readers still open past the drain bound keep their descriptors, but the bytes are released now.
        for record in list(self._retiring):
            self._retiring.discard(record)
            self._release_share(record.owner[0], record.size)
        for blob in self._blobs.values():
            self._budget.release(blob.size)
        self._blobs.clear()
        self._expired.clear()
        self._sources.clear()
        shutil.rmtree(self._directory, ignore_errors=True)
        _OWN_DIRECTORIES.discard(self._directory.name)
