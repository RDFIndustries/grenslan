"""Direct uploads: the label a caller gives a file, and the text format its extension may name (TC-033).

The label is the ``Grenslan-File-Name`` header's value, kept only as a plain
name to show the caller: control and format characters (bidirectional
overrides and isolates among them) are removed, only the text after the last
``/`` or ``\\`` is kept, surrounding whitespace is dropped and at most 255
characters remain. It is never used as a path.

Plain text, Markdown, CSV and TSV cannot be told apart by content, so the
label's extension chooses among them: ``.md`` and ``.markdown`` are Markdown,
``.csv`` is CSV, ``.tsv`` and ``.tab`` are TSV, and anything else is plain
text. It never overrides what the content is: an HTML body named ``.csv`` is
HTML.

``Uploads.ingest`` stages the body in the artifact store, counting and
hashing it as it arrives, then has a confined worker detect its format. Only
one of the adopted formats is committed as an original artifact of a
supplied capture; every other outcome, including cancellation, removes the
staged file and keeps nothing. The service never examines the uploaded bytes
itself: the worker is sent the first 64 KiB, or the whole file when it starts
as a ZIP archive, whose Office type is read from its content types. Where
the worker cannot be confined, uploads are refused before the body is read.
"""

from __future__ import annotations

import contextlib
import math
import time
import unicodedata
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

import anyio

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction.protocol import FORMATS
from grenslan.extraction.replies import Detected, HostFailure
from grenslan.extraction.worker import (
    ExtractionFailed,
    ExtractionUnavailable,
    WorkerLimits,
    confinement_problem,
    run_extraction,
)
from grenslan.service.artifacts import ArtifactRefused, ArtifactStore, Delivery, Published, Staged
from grenslan.service.dispatch import Invocation

MAX_LABEL_CHARS = 255
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
TEXT_MEDIA_TYPE = "text/plain"
_BY_EXTENSION = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".tab": "text/tab-separated-values",
}


def sanitize_label(raw: str) -> str | None:
    """``raw`` as a plain name to show, or None when nothing nameable is left.

    Control, format, line and paragraph separator, private-use, surrogate and unassigned characters are removed,
    everything up to the last ``/`` or ``\\`` is dropped, and a name over ``MAX_LABEL_CHARS`` is shortened
    before its extension, which is kept.
    """
    visible = "".join(character for character in raw if unicodedata.category(character) not in _HIDDEN)
    name = visible.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if len(name) > MAX_LABEL_CHARS:
        stem, dot, extension = name.rpartition(".")
        if dot and stem and len(extension) < MAX_LABEL_CHARS // 2:
            name = stem[: MAX_LABEL_CHARS - len(extension) - 1].rstrip() + "." + extension
        else:
            name = name[:MAX_LABEL_CHARS]
    name = name.strip()
    if name in ("", ".", ".."):
        return None
    return name


def declared_media_type(label: str | None) -> tuple[str, bool]:
    """The text media type the label's extension names, and whether it named one; plain text otherwise."""
    if label is not None and "." in label:
        chosen = _BY_EXTENSION.get("." + label.rsplit(".", 1)[1].lower())
        if chosen is not None:
            return chosen, True
    return TEXT_MEDIA_TYPE, False


FORMAT_FROM_LABEL = "format_from_label"
"""The retrieval condition of a supplied capture whose text format its label's extension chose."""
_PREFIX_BYTES = 65536
_ZIP = b"PK\x03\x04"
MEDIA_TYPES = {
    "html": "text/html",
    "xhtml": "application/xhtml+xml",
    "json": "application/json",
    "xml": "application/xml",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "tiff": "image/tiff",
    "gif": "image/gif",
    "svg": "image/svg+xml",
}
_LABEL_FORMATS = frozenset({"text", "markdown", "csv", "tsv"})


@dataclass(frozen=True, slots=True)
class UploadSettings:
    """The ``uploads`` section of the service configuration, with its defaults."""

    max_bytes: int = 104_857_600
    stall_ms: int = 30_000
    detect_memory_bytes: int = 268_435_456
    detect_timeout_ms: int = 10_000
    max_concurrent_detections: int = 2

    @classmethod
    def from_service(cls, data: Mapping[str, Any]) -> UploadSettings:
        """The settings from a validated service configuration's data; every field is optional."""
        return cls(**{name: int(value) for name, value in data.get("uploads", {}).items()})

    def detection_limits(self) -> WorkerLimits:
        return WorkerLimits(
            memory_bytes=self.detect_memory_bytes,
            cpu_seconds=max(1, math.ceil(self.detect_timeout_ms / 1000)),
            output_bytes=4096,
            input_bytes=self.max_bytes,
            recursion=64,
            items=10_000,
            expansion_bytes=1 << 20,
        )


@dataclass(frozen=True, slots=True)
class UploadAnswer:
    """The HTTP status and ``UploadResult`` body of one upload."""

    status_code: int
    body: dict[str, Any]
    retry_after_ms: int | None = None


class Detector(Protocol):
    async def __call__(
        self, data: bytes, media_type: str, *, deadline_monotonic: float, cancellation: Any
    ) -> Detected | HostFailure: ...


def detector(settings: UploadSettings) -> Detector:
    """The confined worker's ``detect`` operation, bounded by ``settings``."""
    limits = settings.detection_limits()

    async def detect(
        data: bytes, media_type: str, *, deadline_monotonic: float, cancellation: Any
    ) -> Detected | HostFailure:
        reply = await run_extraction(
            media_type,
            None,
            data,
            limits=limits,
            deadline_monotonic=deadline_monotonic,
            cancellation=cancellation,
            operation="detect",
        )
        if not isinstance(reply, Detected | HostFailure):
            raise ExtractionFailed("protocol", "the worker answered a detection with another operation's reply")
        return reply

    return detect


def _issue(code: IssueCode, message: str, *, retryable: bool = False) -> Issue:
    return Issue(code, message, retryable=retryable)


_UNCONFINED = _issue(
    IssueCode.PROVIDER_UNAVAILABLE,
    "uploads are unavailable: the format detection worker cannot be confined on this host",
)
_TOO_LARGE = _issue(IssueCode.RESOURCE_LIMIT, "the upload is larger than the service accepts")
_UNSUPPORTED = _issue(IssueCode.UNSUPPORTED_CAPABILITY, "the upload is not in a supported format")
_UNDETECTED = _issue(IssueCode.RESOURCE_LIMIT, "the upload's format could not be detected within the detection limits")
_CANCELLED = _issue(IssueCode.CANCELED, "the upload was canceled before it was kept")
_WORKER_FAILED = _issue(IssueCode.PROVIDER_UNAVAILABLE, "the format detection worker failed; try again", retryable=True)
_NOT_RECEIVED = _issue(
    IssueCode.ACCESS_RESTRICTED, "this context may not fetch artifacts (artifact_get), so it cannot upload"
)
_DETECTIONS_KEPT = 1024
_STATUS = {
    IssueCode.ACCESS_RESTRICTED: 403,
    IssueCode.CANCELED: 503,
    IssueCode.RESOURCE_LIMIT: 413,
    IssueCode.UNSUPPORTED_CAPABILITY: 415,
    IssueCode.ARTIFACT_UNAVAILABLE: 403,
    IssueCode.PROVIDER_UNAVAILABLE: 503,
}


@dataclass(eq=False)
class Uploads:
    """Direct uploads into one artifact store, with the format detection worker's bounds."""

    store: ArtifactStore
    settings: UploadSettings
    detect: Detector | None = None
    wall: Callable[[], float] = time.time
    problem: str | None = None
    """Why the detection worker cannot be confined here, once ``initialize`` found it; None when it can."""
    _detections: anyio.Semaphore = field(init=False)
    _formats: OrderedDict[tuple[str, str], str] = field(init=False, default_factory=OrderedDict)
    """Detected formats of stored bytes, by digest and declared media type: detection depends on nothing else."""

    def __post_init__(self) -> None:
        if self.detect is None:
            self.detect = detector(self.settings)
        self._detections = anyio.Semaphore(self.settings.max_concurrent_detections)

    async def initialize(self, deadline_monotonic: float) -> None:
        """Probe once whether the detection worker can be confined; uploads are refused when it cannot."""
        self.problem = await confinement_problem(self.settings.detection_limits(), deadline_monotonic)

    async def ingest(
        self,
        invocation: Invocation,
        chunks: AsyncIterator[bytes],
        *,
        raw_label: str | None,
        content_length: int | None,
    ) -> UploadAnswer:
        """Stage, detect and commit one upload; every refusal keeps nothing.

        An error raised by ``chunks``, such as a dropped connection, propagates after the staged bytes are
        removed.
        """
        if self.problem is not None:
            return self._failed(invocation, _UNCONFINED)
        if not self.store.fetchable(invocation.context):
            return self._failed(invocation, _NOT_RECEIVED)
        if content_length is not None and content_length > self.settings.max_bytes:
            return self._failed(invocation, _TOO_LARGE)
        label = sanitize_label(raw_label) if raw_label is not None else None
        declared, chosen = declared_media_type(label)
        staged = await self.store.stage(invocation, chunks, max_bytes=self.settings.max_bytes)
        if isinstance(staged, Published):
            assert staged.issue is not None  # noqa: S101 - a refusal carries its issue
            return self._failed(invocation, staged.issue)
        try:
            captured_at = self.wall()
            detected = await self._detect(staged, declared, invocation)
            if isinstance(detected, Issue):
                return self._failed(invocation, detected)
            if invocation.cancellation.requested():
                return self._failed(invocation, _CANCELLED)
            # A JSON start is only a candidate: under the declared text type the parser decides whether the
            # content is JSON, and reads it as that text type when it is not.
            media_type = declared if detected in _LABEL_FORMATS or detected == "json" else MEDIA_TYPES[detected]
            capture = self.store.open_supplied_capture(
                invocation.context,
                label=label,
                captured_at=captured_at,
                conditions=(FORMAT_FROM_LABEL,) if chosen else (),
                declared_media_type=declared if chosen else None,
            )
            published = await staged.commit(capture, media_type=media_type)
        finally:
            staged.discard()
        if published.artifact is None:
            assert published.issue is not None  # noqa: S101 - a refusal carries its issue
            return self._failed(invocation, published.issue)
        artifact_id = published.artifact["artifact_id"]
        self._remember(str(published.artifact["sha256"]), media_type, detected)
        wire = self.store.capture_of(invocation.context, artifact_id)
        return UploadAnswer(
            201,
            {
                "schema_version": "1.0",
                "request_id": invocation.request_id,
                "status": "completed",
                "artifact": published.artifact,
                "capture": wire,
                "issues": [],
            },
        )

    async def _detect(self, staged: Staged, declared: str, invocation: Invocation) -> str | Issue:
        """The detected adopted format, or the issue that refuses the upload."""

        async def read() -> bytes:
            return await anyio.to_thread.run_sync(_detection_input, staged)

        return await self._detected(read, declared, invocation)

    async def _detected(
        self, read: Callable[[], Awaitable[bytes]], declared: str, invocation: Invocation
    ) -> str | Issue:
        """Detection of what ``read`` returns, read only once a detection slot is held, so that at most
        ``max_concurrent_detections`` inputs are in memory at once."""
        assert self.detect is not None  # noqa: S101 - set in __post_init__
        try:
            async with self._detections:
                data = await read()
                deadline = time.monotonic() + self.settings.detect_timeout_ms / 1000
                reply = await self.detect(
                    data, declared, deadline_monotonic=deadline, cancellation=invocation.cancellation
                )
        except ExtractionUnavailable:
            return _UNCONFINED
        except ExtractionFailed as error:
            if error.code == "cancelled":
                return _CANCELLED
            return _UNDETECTED if error.code in ("timeout", "resource_limit") else _WORKER_FAILED
        if isinstance(reply, HostFailure):
            return _UNDETECTED if reply.code == "limit" else _UNSUPPORTED
        if reply.format not in FORMATS and reply.format not in MEDIA_TYPES:
            return _UNSUPPORTED
        return reply.format

    async def detect_artifact(self, invocation: Invocation, artifact_id: str, media_type: str) -> str | Issue:
        """The adopted format of a stored artifact's bytes, by the same confined detection as an upload's.

        ``media_type`` is the declared type that tells the text formats apart. Bytes detected before, by digest,
        are not read again. Reading the bytes is not a delivery.
        """
        if self.problem is not None:
            return _UNCONFINED
        described = self.store.describe(invocation.context, artifact_id)
        if described.artifact is None:
            return described.issue or _issue(IssueCode.NOT_FOUND, "no artifact with this URI is available")
        key = (str(described.artifact["sha256"]), media_type)
        known = self._formats.get(key)
        if known is not None:
            self._formats.move_to_end(key)
            return known
        refused: list[Issue] = []

        async def read() -> bytes:
            try:
                async with self.store.deliver(invocation.context, artifact_id) as delivery:
                    return await _delivered_input(delivery, self.settings.max_bytes)
            except ArtifactRefused as refusal:
                refused.append(refusal.issue)
                return b""

        detected = await self._detected(read, media_type, invocation)
        if refused:
            return refused[0]
        if not isinstance(detected, Issue):
            self._remember(*key, detected)
        return detected

    def _remember(self, sha256: str, media_type: str, format: str) -> None:
        self._formats[(sha256, media_type)] = format
        while len(self._formats) > _DETECTIONS_KEPT:
            self._formats.popitem(last=False)

    def _failed(self, invocation: Invocation, issue: Issue) -> UploadAnswer:
        status = 503 if issue.code is IssueCode.RESOURCE_LIMIT and issue.retryable else _STATUS.get(issue.code, 500)
        body = {
            "schema_version": "1.0",
            "request_id": invocation.request_id,
            "status": "failed",
            "issues": [issue.to_wire()],
        }
        return UploadAnswer(status, body, issue.retry_after_ms)


async def _delivered_input(delivery: Delivery, max_bytes: int) -> bytes:
    """``_detection_input`` from a delivery's chunks: the prefix, or a ZIP archive up to ``max_bytes``."""
    data = bytearray()
    async with contextlib.aclosing(delivery.chunks()) as chunks:
        async for chunk in chunks:
            data += chunk
            if len(data) >= _PREFIX_BYTES and not data.startswith(_ZIP):
                del data[_PREFIX_BYTES:]
                break
            if len(data) > max_bytes:
                del data[max_bytes:]
                break
    return bytes(data)


def _detection_input(staged: Staged) -> bytes:
    """What the detection worker needs: the first 64 KiB, or a whole ZIP archive, for its central directory."""
    with staged.path.open("rb") as stream:
        prefix = stream.read(_PREFIX_BYTES)
        if not prefix.startswith(_ZIP):
            return prefix
        return prefix + stream.read()
