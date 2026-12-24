"""Publishing a browser observation's DOM and screenshot as originals of one capture (AD-391, AD-397, AD-430).

A ``CaptureStaging`` is the ``ResourceAccess`` the core hands the browser
provider for one observe call. Each ``stage`` streams the provider's bytes
straight into ``ArtifactStore.publish``, so the provider stages and the core
publishes without a second copy (PC-027). The first stage opens the call's one
browser capture; its ``captured_at`` is that moment, because the provider
stages before it answers with its own observation time.

Only the outputs the caller asked for are accepted, once each, and only with
their own media types, and only until the call is settled by ``reconcile``,
``moved`` or ``release_all``; anything else is refused before a byte is read. A
refusal by the store (stopping, a context that may not fetch artifacts, a byte
or record limit) or a failure of the provider's chunks is recorded for the
output, so a requested output that is not kept is always reported, even by a
provider that adds no issue of its own.

Once the page's own DOM is published, each later ``text/html`` stage is the
DOM of one of the page's frames, at most ``MAX_FRAME_DOMS`` of them, published
as an original of the same capture. Which frame it came from is known only
from the provider's answer: ``reconcile`` keeps a frame's DOM only when the
provider listed it as ``frame_html`` with a usable frame address, and records
that address on the artifact before any answer discloses it.

After the provider answers, ``reconcile`` keeps the published outputs whose
handles the provider listed, each under its own representation, and releases
the rest. ``moved`` releases what was
published for a page found at another address than the capture's, and
``release_all`` everything the call published, for a call that did not
complete or whose answer could not be delivered. Published artifacts outlive
the session (T-424).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.providers import contract as pc
from grenslan.service.artifacts import ArtifactStore, CaptureFacts, CaptureRecord
from grenslan.service.browser_observation import frame_address
from grenslan.service.dispatch import Invocation

__all__ = [
    "DOM_METADATA",
    "FRAME_DOM_METADATA",
    "MAX_FRAME_DOMS",
    "OUTPUT_MEDIA_TYPES",
    "OUTPUT_ORDER",
    "SCREENSHOT_METADATA",
    "CaptureStaging",
    "StagingRefused",
    "png_size",
]

_LOGGER = logging.getLogger(__name__)

OUTPUT_MEDIA_TYPES: Mapping[str, str] = {"text/html": "dom", "image/png": "screenshot"}
"""The media type each observation output is staged with, and the output it is."""

OUTPUT_ORDER = ("dom", "screenshot")
"""The order a result lists its artifacts in."""

DOM_METADATA: Mapping[str, str] = {
    "description": "the browser's serialization of the rendered DOM, with the open shadow roots it found as "
    "declarative shadow DOM, not the server's response body"
}
SCREENSHOT_METADATA: Mapping[str, str] = {"description": "a full-page screenshot of the rendered page"}
_METADATA: Mapping[str, Mapping[str, str]] = {"dom": DOM_METADATA, "screenshot": SCREENSHOT_METADATA}
FRAME_DOM_METADATA: Mapping[str, str] = {
    "description": "the browser's serialization of a frame's rendered DOM, not the server's response body"
}
MAX_FRAME_DOMS = 16
"""The most frame DOMs one observation publishes, one for each frame a browser observation reads."""
_REPRESENTATIONS: Mapping[str, str] = {"dom": "html", "screenshot": "image"}
"""The representation a provider lists each output's staged handle under."""

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_HEAD = 24
"""The signature, the IHDR chunk's length and type, and its width and height."""
_NOT_PNG = Issue(
    IssueCode.EXTRACTION_FAILED,
    "the screenshot was not kept: the browser did not produce a PNG image",
    retryable=False,
)

_NOT_PUBLISHING = Issue(
    IssueCode.ARTIFACT_UNAVAILABLE, "this deployment does not publish browser artifacts", retryable=False
)


def png_size(head: bytes) -> tuple[int, int] | None:
    """The width and height in a PNG's first 24 bytes, read from its IHDR chunk; None when it is not there."""
    if len(head) < _PNG_HEAD or not head.startswith(PNG_SIGNATURE) or head[12:16] != b"IHDR":
        return None
    width, height = int.from_bytes(head[16:20]), int.from_bytes(head[20:24])
    if width == 0 or height == 0:
        return None
    return width, height


class _Replay:
    """Chunks already read, then the rest of their stream; closing it closes the stream, read or not."""

    def __init__(self, held: list[bytes], rest: AsyncIterator[bytes]) -> None:
        self._held = held
        self._rest = rest

    def __aiter__(self) -> _Replay:
        return self

    async def __anext__(self) -> bytes:
        if self._held:
            return self._held.pop(0)
        return await anext(self._rest)

    async def aclose(self) -> None:
        self._held = []
        await _close(self._rest)


async def _peek(chunks: AsyncIterator[bytes], size: int) -> tuple[bytes, _Replay]:
    """The first ``size`` bytes of ``chunks`` (fewer when it ends sooner), and the whole stream unchanged."""
    held: list[bytes] = []
    total = 0
    while total < size:
        try:
            piece = await anext(chunks)
        except StopAsyncIteration:
            break
        held.append(piece)
        total += len(piece)
    return b"".join(held)[:size], _Replay(held, chunks)


class StagingRefused(PermissionError):
    """A stage the core did not accept or could not publish; why is recorded for the output, if it was requested."""


@dataclass(frozen=True, slots=True)
class _Kept:
    handle: str
    artifact_id: str
    descriptor: dict[str, Any]


class _Producer:
    """The provider's chunks, noting whether the provider itself raised while they were read."""

    def __init__(self, chunks: AsyncIterator[bytes]) -> None:
        self._chunks = chunks
        self.failed = False

    def __aiter__(self) -> _Producer:
        return self

    async def __anext__(self) -> bytes:
        try:
            return await anext(self._chunks)
        except StopAsyncIteration:
            raise
        except Exception:
            self.failed = True
            raise

    async def aclose(self) -> None:
        await _close(self._chunks)


async def _close(chunks: AsyncIterator[bytes]) -> None:
    """Close the provider's chunks when they can be closed; an unstarted generator runs nothing."""
    aclose = getattr(chunks, "aclose", None)
    if aclose is not None:
        await aclose()


class CaptureStaging:
    """The ``ResourceAccess`` of one browser observe call: it publishes the requested DOM and screenshot."""

    def __init__(
        self,
        artifacts: ArtifactStore | None,
        invocation: Invocation,
        *,
        requested_url: str,
        final_url: str,
        browser_session_id: str,
        provider: str | None = None,
        outputs: frozenset[str],
        wall: Callable[[], float] = time.time,
        descriptions: Mapping[str, str] | None = None,
        conditions: tuple[str, ...] = (),
        captured_at: float | None = None,
    ) -> None:
        """``artifacts`` is None in a deployment that does not publish browser artifacts.

        ``requested_url`` is the URL the session's last navigate requested and
        ``final_url`` the page URL the core last recorded for it; ``browser_session_id``
        is the public ID of the session the capture comes from; ``outputs`` are
        the requested outputs among ``dom`` and ``screenshot``. ``descriptions``
        replaces an output's default description; a screenshot's description
        also gives its size in pixels, read from the PNG. ``conditions`` are the
        capture's ``retrieval_conditions``. ``captured_at`` is the wall-clock time the
        bytes were captured when they were held before this staging; by default it
        is the moment of the first stage.
        """
        self._artifacts = artifacts
        self._invocation = invocation
        self.requested_url = requested_url
        self.final_url = final_url
        self._browser_session_id = browser_session_id
        self._provider = provider
        self._outputs = outputs
        self._wall = wall
        self._descriptions = dict(descriptions or {})
        self._conditions = conditions
        self._captured_at = captured_at
        self._capture: CaptureRecord | None = None
        self._attempted: set[str] = set()
        self._published: dict[str, _Kept] = {}
        self._issues: dict[str, Issue] = {}
        self._stopped: dict[str, Issue] = {}
        self._kept: set[str] = set()
        self._settled = False
        self._refusals: list[Issue] = []
        self._refused: set[str] = set()
        self._unkept_outputs: set[str] = set()
        self._frames: list[_Kept] = []
        self._frame_attempts = 0
        self._frame_issues: list[Issue] = []

    @property
    def refusals(self) -> tuple[Issue, ...]:
        """The issues recorded at staging for requested outputs that were not kept, as last answered."""
        return tuple(self._refusals)

    @property
    def refused_outputs(self) -> frozenset[str]:
        """The requested outputs the core itself refused, as last answered: at staging, or for a moved page.

        The core's issue is the one explanation of such an output (PC-058).
        """
        return frozenset(self._refused)

    @property
    def unkept_outputs(self) -> frozenset[str]:
        """The requested outputs answered without an artifact, as last answered, whatever issue explains them."""
        return frozenset(self._unkept_outputs)

    def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("browser observations have no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        """Publish ``chunks`` as the output ``media_type`` stands for; ``StagingRefused`` when it is not kept."""
        output = OUTPUT_MEDIA_TYPES.get(media_type)
        if output == "dom" and output in self._attempted:
            return await self._stage_frame(chunks, media_type)
        if self._settled or output is None or output not in self._outputs or output in self._attempted:
            await _close(chunks)
            raise StagingRefused("this output is not accepted for this observation")
        # Marked before the first await, so a second stage of the same output is refused even meanwhile.
        self._attempted.add(output)
        if self._artifacts is None:
            self._issues[output] = _NOT_PUBLISHING
            await _close(chunks)
            raise StagingRefused("this deployment does not publish browser artifacts")
        if self._capture is None:
            facts = CaptureFacts(
                "browser",
                self.requested_url,
                self.final_url,
                self._wall() if self._captured_at is None else self._captured_at,
                retrieval_conditions=self._conditions,
                browser_session_id=self._browser_session_id,
                provider=self._provider,
            )
            self._capture = self._artifacts.open_capture(self._invocation.context, facts)
        producer = _Producer(chunks)
        metadata = dict(_METADATA[output])
        if output in self._descriptions:
            metadata["description"] = self._descriptions[output]
        stream: AsyncIterator[bytes] = producer
        if output == "screenshot":
            # A screenshot is served as image/png, so bytes that are not a PNG are never kept under that type.
            try:
                head, stream = await _peek(producer, _PNG_HEAD)
            except asyncio.CancelledError:
                await producer.aclose()
                raise
            except Exception:
                message = f"the {output} was not kept: its transfer from the browser stopped"
                self._stopped[output] = Issue(IssueCode.EXTRACTION_FAILED, message, retryable=False)
                await producer.aclose()
                raise
            if not head.startswith(PNG_SIGNATURE):
                self._issues[output] = _NOT_PNG
                await producer.aclose()
                raise StagingRefused("the screenshot is not a PNG image")
            size = png_size(head)
            if size is not None:
                metadata["description"] += f", {size[0]}x{size[1]} pixels"
        try:
            published = await self._artifacts.publish(
                self._invocation, self._capture, stream, media_type=media_type, metadata=metadata
            )
        except Exception as error:
            if producer.failed:
                # Neutral about the cause, and not a refusal by the core: an issue of the provider's that names
                # this output explains it instead.
                message = f"the {output} was not kept: its transfer from the browser stopped"
                self._stopped[output] = Issue(IssueCode.EXTRACTION_FAILED, message, retryable=False)
            else:
                _LOGGER.warning("a browser %s could not be published (%s)", output, type(error).__name__)
                message = f"the {output} could not be published"
                self._issues[output] = Issue(IssueCode.EXTRACTION_FAILED, message, retryable=False)
            raise
        if published.artifact is None:
            refusal = published.issue
            if refusal is None:  # a Published carries exactly one of the two
                raise ValueError("a refused publish carries an issue")
            self._issues[output] = Issue(
                refusal.code, f"the {output} was not published: {refusal.message}", retryable=refusal.retryable
            )
            raise StagingRefused("the output was not published")
        descriptor = published.artifact
        if self._settled:
            # The call was settled while the store published (a close, or the provider's answer): nothing may be
            # kept for it any more, so the output is released at once.
            self._artifacts.release(self._invocation.context, str(descriptor["artifact_id"]))
            raise StagingRefused("the observation was settled while this output was published")
        handle = "stg_" + secrets.token_hex(8)
        self._published[output] = _Kept(handle, str(descriptor["artifact_id"]), descriptor)
        return pc.StagedResource(handle, media_type, int(descriptor["size_bytes"]), str(descriptor["sha256"]))

    async def _stage_frame(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        """Publish one frame's DOM, staged after the page's own; ``StagingRefused`` when it is not kept."""
        if (
            self._settled
            or self._artifacts is None
            or self._capture is None
            or "dom" not in self._published
            or self._frame_attempts >= MAX_FRAME_DOMS
        ):
            await _close(chunks)
            raise StagingRefused("this frame's dom is not accepted for this observation")
        self._frame_attempts += 1
        producer = _Producer(chunks)
        try:
            published = await self._artifacts.publish(
                self._invocation, self._capture, producer, media_type=media_type, metadata=FRAME_DOM_METADATA
            )
        except Exception as error:
            # A transfer the provider stopped is the provider's to report, as the frame it could not read.
            if not producer.failed:
                _LOGGER.warning("a browser frame dom could not be published (%s)", type(error).__name__)
                self._frame_issues.append(
                    Issue(IssueCode.EXTRACTION_FAILED, "a frame's dom could not be published", retryable=False)
                )
            raise
        if published.artifact is None:
            refusal = published.issue
            if refusal is None:  # a Published carries exactly one of the two
                raise ValueError("a refused publish carries an issue")
            self._frame_issues.append(
                Issue(refusal.code, f"a frame's dom was not published: {refusal.message}", retryable=refusal.retryable)
            )
            raise StagingRefused("the frame's dom was not published")
        descriptor = published.artifact
        if self._settled:
            self._artifacts.release(self._invocation.context, str(descriptor["artifact_id"]))
            raise StagingRefused("the observation was settled while this frame's dom was published")
        handle = "stg_" + secrets.token_hex(8)
        self._frames.append(_Kept(handle, str(descriptor["artifact_id"]), descriptor))
        return pc.StagedResource(handle, media_type, int(descriptor["size_bytes"]), str(descriptor["sha256"]))

    def reconcile(
        self,
        staged: tuple[pc.BrowserRepresentation, ...],
        *,
        provider_id: str | None = None,
        explained: frozenset[str] = frozenset(),
    ) -> tuple[tuple[dict[str, Any], ...], tuple[Issue, ...]]:
        """The artifacts to answer with, in output order, and the core's issues for requested outputs not kept.

        A published output is kept only when the provider listed its handle;
        the others are released. A requested output without an artifact gets
        the issue recorded when it was staged; otherwise, unless it is among
        ``explained``, the outputs a provider issue names, an ``extraction_failed``
        issue attributed to ``provider_id`` saying the browser did not produce it.
        """
        self._settle()
        listed: dict[str, pc.BrowserRepresentation] = {
            item.staged.handle: item
            for item in staged
            if isinstance(item, pc.BrowserRepresentation) and isinstance(item.staged, pc.StagedResource)
        }
        artifacts: list[dict[str, Any]] = []
        issues: list[Issue] = []
        for output in OUTPUT_ORDER:
            if output not in self._outputs:
                continue
            kept = self._published.get(output)
            item = listed.get(kept.handle) if kept is not None else None
            if kept is not None and item is not None and item.representation == _REPRESENTATIONS[output]:
                self._kept.add(output)
                artifacts.append(kept.descriptor)
            else:
                if kept is not None:
                    self._release(output)
                issue = self._unkept(output, provider_id, explained)
                if issue is not None:
                    issues.append(issue)
            if output == "dom":
                artifacts.extend(self._kept_frames(listed))
                issues.extend(self._frame_issues)
                self._refusals.extend(self._frame_issues)
        return tuple(artifacts), tuple(issues)

    def _kept_frames(self, listed: Mapping[str, pc.BrowserRepresentation]) -> list[dict[str, Any]]:
        """The descriptors of the frame DOMs the provider listed as ``frame_html`` with a usable address, in
        staging order, each recording the frame's address; the others are released. None is kept without the
        page's own DOM."""
        descriptors: list[dict[str, Any]] = []
        for kept in self._frames:
            item = listed.get(kept.handle)
            url = frame_address(item.frame_url) if item is not None else None
            recorded = None
            if (
                item is not None
                and item.representation == "frame_html"
                and url is not None
                and isinstance(item.frame_inline, bool)
                and "dom" in self._kept
                and self._artifacts is not None
            ):
                metadata = {**FRAME_DOM_METADATA, "frame_url": url, "frame_inline": item.frame_inline}
                recorded = self._artifacts.record_metadata(self._invocation.context, kept.artifact_id, metadata)
            if recorded is None:
                if self._artifacts is not None:
                    self._artifacts.release(self._invocation.context, kept.artifact_id)
                continue
            descriptors.append(recorded)
        self._frames = []
        return descriptors

    def moved(self, *, provider_id: str | None = None, explained: frozenset[str] = frozenset()) -> tuple[Issue, ...]:
        """Release everything published for a page found at another address, and say what was not kept.

        Outputs that were published are named in one ``retrieval_failed``
        issue; an output that was never published keeps the issue recorded
        when it was staged, or, unless it is among ``explained``, the one
        saying the browser did not produce it.
        """
        self._settle()
        released = [output for output in OUTPUT_ORDER if output in self._published]
        issues = [
            issue
            for output in OUTPUT_ORDER
            if output in self._outputs - set(released)
            if (issue := self._unkept(output, provider_id, explained)) is not None
        ]
        self._refused.update(released)
        self._unkept_outputs.update(released)
        self.release_all()
        if released:
            issues.append(
                Issue(
                    IssueCode.RETRIEVAL_FAILED,
                    "the page's address changed since it was last reported; its "
                    + " and ".join(released)
                    + (" were" if len(released) > 1 else " was")
                    + " not kept, observe again to capture them",
                    retryable=True,
                )
            )
        return tuple(issues)

    def release_all(self) -> None:
        """Release every artifact this call published and still holds, kept or not; later stages are refused."""
        self._settled = True
        for output in list(self._published):
            self._release(output)
        for kept in self._frames:
            if self._artifacts is not None:
                self._artifacts.release(self._invocation.context, kept.artifact_id)
        self._frames = []

    def capture_wire(self, page_state_id: str, conditions: tuple[str, ...] = ()) -> dict[str, Any] | None:
        """The public ``Capture`` of this call's kept artifacts, from ``page_state_id``; None when none was kept.

        ``page_state_id`` is the page state the answer reports, which is the page the bytes show (TC-061). It is
        recorded on the capture every kept artifact shares, before the answer discloses any of them, with
        ``conditions``, the retrieval conditions known only from the answer.
        """
        if self._capture is None or not self._kept:
            return None
        self._capture.record_page_state(page_state_id)
        if conditions:
            self._capture.record_conditions(conditions)
        return self._capture.to_wire()

    def _settle(self) -> None:
        self._settled = True
        self._refusals = []
        self._refused = set()
        self._unkept_outputs = set()

    def _unkept(self, output: str, provider_id: str | None, explained: frozenset[str]) -> Issue | None:
        """The core's issue for a requested output without an artifact; None when a provider issue explains it.

        The core's refusal recorded at staging comes first, then the provider's
        explanation, then the core's own: that the transfer from the browser
        stopped, or that the output was not produced.
        """
        self._unkept_outputs.add(output)
        issue = self._issues.get(output)
        if issue is not None:
            self._refusals.append(issue)
            self._refused.add(output)
            return issue
        if output in explained:
            return None
        issue = self._stopped.get(output)
        if issue is not None:
            self._refusals.append(issue)
            return issue
        return Issue(
            IssueCode.EXTRACTION_FAILED,
            f"the {output} was requested but the browser did not produce it",
            provider=provider_id,
        )

    def _release(self, output: str) -> None:
        kept = self._published.pop(output)
        self._kept.discard(output)
        if self._artifacts is not None:
            self._artifacts.release(self._invocation.context, kept.artifact_id)
