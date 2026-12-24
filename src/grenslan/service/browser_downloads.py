"""Publishing the files a browser action downloaded, each as the original of a capture of its own (AD-391, AD-430).

A ``DownloadStaging`` is the ``ResourceAccess`` and ``DownloadAccess`` the core
hands the browser provider for one navigate or interact call. Each
``stage_download`` streams the provider's bytes straight into
``ArtifactStore.publish``, charged chunk by chunk to the call's download
budget, so a file over the allowance is never kept, whole or in part.

A download is a capture of its own, made by the browser at the moment it is
staged. One the page generated itself, from a blob or data URL, is captured at
the page's address and says so with the ``generated_by_page`` retrieval
condition; a page-generated download claiming any other address is refused.
At most ``max_files`` downloads are accepted; the rest are refused and the
call reports that once.

After the provider answers, ``reconcile`` keeps the published downloads it
listed, in its order, and releases the rest; ``release_all`` releases
everything for a call that did not complete or whose answer could not be
delivered. Published artifacts outlive the session (T-424).
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.providers import contract as pc
from grenslan.providers.downloads import clean_filename, download_media_type
from grenslan.service.artifacts import ArtifactStore, CaptureFacts, CaptureRecord
from grenslan.service.browser_capture import _NOT_PUBLISHING, StagingRefused, _close, _Producer
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import BudgetExhausted, InvocationBudget

__all__ = ["DownloadStaging"]

_LOGGER = logging.getLogger(__name__)

PAGE_GENERATED = "generated_by_page"


@dataclass(frozen=True, slots=True)
class _Kept:
    artifact_id: str
    descriptor: dict[str, Any]
    capture: CaptureRecord
    media_type: str


class _Charged:
    """The provider's chunks, each charged to the call's download budget before it is passed on."""

    def __init__(self, chunks: _Producer, budget: InvocationBudget) -> None:
        self._chunks = chunks
        self._budget = budget
        self.exhausted = False

    def __aiter__(self) -> _Charged:
        return self

    async def __anext__(self) -> bytes:
        chunk = await anext(self._chunks)
        try:
            self._budget.charge_download(len(chunk))
        except BudgetExhausted:
            self.exhausted = True
            await self._chunks.aclose()
            raise
        return chunk

    async def aclose(self) -> None:
        await self._chunks.aclose()


class DownloadStaging:
    """The ``ResourceAccess`` and ``DownloadAccess`` of one browser call: it publishes the files downloaded."""

    def __init__(
        self,
        artifacts: ArtifactStore | None,
        invocation: Invocation,
        *,
        budget: InvocationBudget,
        max_files: int,
        page_url: str,
        description: str,
        browser_session_id: str,
        provider: str | None = None,
        page_state_id: str | None,
        wall: Callable[[], float] = time.time,
    ) -> None:
        """``artifacts`` is None in a deployment that does not publish browser artifacts.

        ``page_url`` is the page URL the core last recorded; ``description``
        is the description each published file carries. ``browser_session_id`` and
        ``page_state_id`` are the public IDs of the session and of the page state the
        action ran on, recorded on each download's capture (TC-061); the page state is
        None for a navigation made before the session had a page.
        """
        self._artifacts = artifacts
        self._invocation = invocation
        self._budget = budget
        self._max_files = max_files
        self._page_url = page_url
        self._description = description
        self._browser_session_id = browser_session_id
        self._provider = provider
        self._page_state_id = page_state_id
        self._wall = wall
        self._started = 0
        self._published: dict[str, _Kept] = {}
        self._issues: list[Issue] = []
        self._too_many = False
        self._settled = False

    @property
    def download_bytes(self) -> int:
        """What remains of the call's download allowance: what each file and all of them together may still take."""
        return self._budget.remaining_download

    @property
    def issues(self) -> tuple[Issue, ...]:
        """The issues recorded at staging for downloads that were not kept."""
        return tuple(self._issues)

    def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("browser actions have no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        """Refused: a browser action stages only files it downloaded, through ``stage_download``."""
        await _close(chunks)
        raise StagingRefused("this output is not accepted for a browser action")

    async def stage_download(
        self,
        chunks: AsyncIterator[bytes],
        *,
        media_type: str,
        requested_url: str,
        final_url: str,
        generated_by_page: bool,
        filename: str | None,
    ) -> pc.StagedResource:
        """Publish ``chunks`` as a downloaded file's original; ``StagingRefused`` when it is not kept.

        The capture's ``captured_at`` is taken when staging begins, which the
        browser does only after the download has completed, so it is the
        download's completion time.
        """
        if self._settled:
            await _close(chunks)
            raise StagingRefused("the call was settled")
        if self._artifacts is None:
            await _close(chunks)
            if _NOT_PUBLISHING not in self._issues:
                self._issues.append(_NOT_PUBLISHING)
            raise StagingRefused("this deployment does not publish browser artifacts")
        # Counted before the first await, so a download started meanwhile is counted too.
        self._started += 1
        if self._started > self._max_files:
            await _close(chunks)
            if not self._too_many:
                self._too_many = True
                self._issues.append(
                    Issue(
                        IssueCode.RESOURCE_LIMIT,
                        f"more than {self._max_files} downloads were started by one action; the rest were not kept",
                        retryable=False,
                    )
                )
            raise StagingRefused("too many downloads in one action")
        if generated_by_page and (requested_url != self._page_url or final_url != self._page_url):
            await _close(chunks)
            self._issues.append(
                Issue(
                    IssueCode.RETRIEVAL_FAILED,
                    "a download was not kept: the page that generated it is not at the address last reported",
                    retryable=True,
                )
            )
            raise StagingRefused("a page-generated download is captured at the page's address")
        facts = CaptureFacts(
            "browser",
            requested_url,
            final_url,
            self._wall(),
            (PAGE_GENERATED,) if generated_by_page else (),
            browser_session_id=self._browser_session_id,
            provider=self._provider,
            page_state_id=self._page_state_id,
        )
        try:
            capture = self._artifacts.open_capture(self._invocation.context, facts)
        except ValueError as error:
            await _close(chunks)
            self._issues.append(
                Issue(
                    IssueCode.RETRIEVAL_FAILED,
                    "a download was not kept: it has no http or https address to attribute it to",
                    retryable=False,
                )
            )
            raise StagingRefused("a download needs an http or https address") from error
        kind = download_media_type(media_type)
        metadata = {"description": self._description}
        name = clean_filename(filename)
        if name is not None:
            metadata["filename"] = name
        producer = _Producer(chunks)
        charged = _Charged(producer, self._budget)
        try:
            published = await self._artifacts.publish(
                self._invocation, capture, charged, media_type=kind, metadata=metadata
            )
        except Exception as error:
            if charged.exhausted:
                self._issues.append(
                    Issue(
                        IssueCode.RESOURCE_LIMIT,
                        "a download was not kept: it is larger than the download limit of "
                        f"{self._budget.download_bytes} bytes",
                        retryable=False,
                    )
                )
                raise StagingRefused("the download is over the download limit") from error
            if producer.failed:
                message = "a download was not kept: its transfer from the browser stopped"
            else:
                _LOGGER.warning("a browser download could not be published (%s)", type(error).__name__)
                message = "a download could not be published"
            self._issues.append(Issue(IssueCode.EXTRACTION_FAILED, message, retryable=False))
            # Recorded here, so the provider reports nothing more for it.
            raise StagingRefused("the download could not be published") from error
        if published.artifact is None:
            refusal = published.issue
            if refusal is None:  # a Published carries exactly one of the two
                raise ValueError("a refused publish carries an issue")
            self._issues.append(
                Issue(
                    refusal.code,
                    f"a download was not published: {refusal.message}",
                    retryable=refusal.retryable,
                )
            )
            raise StagingRefused("the download was not published")
        descriptor = published.artifact
        artifact_id = str(descriptor["artifact_id"])
        if self._settled:
            # Settled while the store published: nothing may be kept for the call any more.
            self._artifacts.release(self._invocation.context, artifact_id)
            raise StagingRefused("the call was settled while this download was published")
        handle = "stg_" + secrets.token_hex(8)
        self._published[handle] = _Kept(artifact_id, descriptor, capture, kind)
        return pc.StagedResource(handle, kind, int(descriptor["size_bytes"]), str(descriptor["sha256"]))

    def reconcile(
        self, downloads: tuple[pc.BrowserDownload, ...], *, provider_id: str, conditions: tuple[str, ...] = ()
    ) -> tuple[tuple[dict[str, Any], ...], tuple[Issue, ...]]:
        """The ``{artifact, capture}`` items to answer with, in the provider's order, and the core's issues.

        A published download is kept only when the provider listed its handle,
        once; the others are released. ``provider_id`` is the provider whose
        answer is reconciled; ``conditions`` are retrieval conditions known only
        from that answer, added to each kept download's capture.
        """
        self._settled = True
        items: list[dict[str, Any]] = []
        for download in downloads:
            kept = self._published.pop(download.original.handle, None)
            if kept is None:
                continue
            if conditions:
                kept.capture.record_conditions(conditions)
            items.append(
                {
                    "artifact": kept.descriptor,
                    "capture": kept.capture.to_wire(cache_status="live", media_type=kept.media_type),
                }
            )
        for handle in list(self._published):
            self._release(handle)
        return tuple(items), self.issues

    def release_all(self) -> None:
        """Release every artifact this call published and still holds; later stages are refused."""
        self._settled = True
        for handle in list(self._published):
            self._release(handle)

    def _release(self, handle: str) -> None:
        kept = self._published.pop(handle)
        if self._artifacts is not None:
            self._artifacts.release(self._invocation.context, kept.artifact_id)
