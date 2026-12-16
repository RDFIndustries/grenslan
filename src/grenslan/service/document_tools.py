"""The ``document_*`` tools over a retained original: open, inspect, read, find and tables (TC-025 to TC-029).

A document is named by a URL, acquired as ``web_open`` would (``document_open``
only), or by a ``grenslan://artifacts/`` URI of any origin: a web capture or
an upload. A representation's URI stands for its original. Access is the
shared core's (``documents``): exact-owner scope, the same ``not_found`` for
another context's artifact as for an unknown one.

The format is what the confined worker detects in the original's bytes, the
same detection as an upload's, with the reported media type choosing among the
text formats that content cannot tell apart. Text formats are answered from the
original's stored representations; a binary format only by a content processor
that inspects it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.detect import declared_format
from grenslan.extraction.protocol import FORMATS
from grenslan.providers import contract as pc
from grenslan.service.artifacts import artifact_id_from_uri
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.documents import NOT_FOUND, NOT_RECEIVED, Inspection, failed
from grenslan.service.representations import Derivations
from grenslan.service.uploads import MEDIA_TYPES, Uploads
from grenslan.service.web_open import WebOpenHandler

DOCUMENT_TOOLS: Mapping[str, str | None] = {
    "document_inspect": "content.inspect",
    "document_read": "content.read",
    "document_find": "content.find",
    "document_tables": "content.tables",
    "document_render": None,
    "document_media": None,
}
"""Each document tool and the content capability it needs; None for a tool no processor serves yet."""

_FORMAT_OF_MEDIA_TYPE = {media_type: format for format, media_type in MEDIA_TYPES.items()}
_SAME_FORMAT = frozenset({"html", "xhtml"})
_NOT_ACQUIRED = Issue(IssueCode.RETRIEVAL_FAILED, "the URL could not be acquired as a document")


def reported_format(media_type: str) -> str | None:
    """The adopted format a media type names, or None for a type that names none, such as a generic binary."""
    essence = media_type.split(";", 1)[0].strip().lower()
    return declared_format(media_type) or _FORMAT_OF_MEDIA_TYPE.get(essence)


def format_mismatch(detected: str, media_type: str) -> bool:
    """Whether the detected format differs materially from what the media type reports."""
    reported = reported_format(media_type)
    return reported is not None and reported != detected and not {reported, detected} <= _SAME_FORMAT


def sub_capabilities(
    derivations: Derivations, detected: str | None, *, unavailable: bool = False
) -> list[dict[str, Any]]:
    """Each document tool's ``Capability`` for content of ``detected`` format.

    Enabled when a processor that serves the tool's capability for the format is ready, unavailable when one is
    configured but not ready, unsupported when none is. Without a detected format each is ``unavailable`` when
    detection itself was, and unsupported otherwise.
    """
    capabilities: list[dict[str, Any]] = []
    for tool, capability in DOCUMENT_TOOLS.items():
        entry: dict[str, Any] = {"name": tool}
        if detected is None or capability is None:
            entry["status"] = "unavailable" if detected is None and unavailable and capability else "unsupported"
        else:
            eligible, declaring = derivations.serving(capability, detected)
            entry["status"] = "enabled" if eligible else "unavailable" if declaring else "unsupported"
            entry["formats"] = [detected]
            if eligible or declaring:
                entry["providers"] = list(eligible or declaring)
        capabilities.append(entry)
    return capabilities


def _date(value: str | None) -> str | None:
    """``value`` when it is a calendar date, as the public ``published_at`` requires; None otherwise."""
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _text_metadata(metadata: Mapping[str, str], label: str | None) -> dict[str, Any]:
    wire: dict[str, Any] = {}
    if title := metadata.get("title"):
        wire["title"] = title
    if author := metadata.get("author"):
        wire["author"] = [author]
    if published := _date(metadata.get("date")):
        wire["published_at"] = published
    if language := metadata.get("language"):
        wire["language"] = language
    if label is not None:
        wire["filename"] = label
    if description := metadata.get("description"):
        wire["description"] = description
    return wire


def _inspected_metadata(metadata: pc.Metadata, label: str | None) -> dict[str, Any]:
    wire: dict[str, Any] = {}
    if metadata.title:
        wire["title"] = metadata.title
    if metadata.authors:
        wire["author"] = list(metadata.authors)
    if published := _date(metadata.published_at):
        wire["published_at"] = published
    if metadata.language:
        wire["language"] = metadata.language
    if label is not None or metadata.filename:
        wire["filename"] = label or metadata.filename
    if metadata.description:
        wire["description"] = metadata.description
    for name in ("page_count", "sheet_count", "slide_count"):
        if (count := getattr(metadata, name)) is not None:
            wire[name] = count
    return wire


def _wire_issues(items: Sequence[Mapping[str, Any]]) -> list[Issue]:
    return [
        Issue(IssueCode(item["code"]), item["message"], retryable=item.get("retryable"))
        for item in items
        if item.get("code") in {code.value for code in IssueCode}
    ]


class DocumentOpenHandler:
    """``document_open``: a document's capture, original, detected format, metadata and sub-capabilities (TC-025).

    It returns no content excerpt; the other document tools read the content. A URL is acquired by ``web_open``'s
    default route, so a browser is used only for a caller who may have pages rendered.
    """

    def __init__(
        self,
        core: Inspection,
        derivations: Derivations,
        uploads: Uploads,
        providers: Any,
        *,
        web_open: WebOpenHandler | None = None,
    ) -> None:
        self._core = core
        self._derivations = derivations
        self._uploads = uploads
        self._providers = providers
        self._web_open = web_open

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        store = self._core.store
        if not store.fetchable(invocation.context):
            return failed(NOT_RECEIVED)
        arguments = invocation.arguments
        if "url" in arguments:
            acquired = await self._acquire(invocation, str(arguments["url"]))
            if isinstance(acquired, ToolOutcome):
                return acquired
            artifact_id: str | None = acquired
        else:
            artifact_id = artifact_id_from_uri(str(arguments["artifact_uri"]))
        if artifact_id is None:
            return failed(NOT_FOUND)
        original_id = store.original_of(invocation.context, artifact_id)
        if original_id is None:
            return failed(NOT_FOUND)
        described = store.describe(invocation.context, original_id)
        capture = store.capture_of(invocation.context, original_id)
        if described.artifact is None or capture is None:
            return failed(described.issue or NOT_FOUND)
        return await self._opened(invocation, original_id, described.artifact, capture)

    async def _acquire(self, invocation: Invocation, url: str) -> str | ToolOutcome:
        """The artifact ID of the original ``url`` was acquired as, or the failed outcome."""
        web_open = self._web_open
        if web_open is None or not web_open.receives(invocation):
            return failed(web_open.refusal if web_open is not None else _NOT_ACQUIRED)
        async with web_open.open_pages(invocation) as pages:
            item = await pages.open(0, url)
        pages.settle([item])
        retrieval = item.get("retrieval")
        if retrieval is None:
            issues = _wire_issues(item.get("issues", ())) or [_NOT_ACQUIRED]
            return ToolOutcome(Status.FAILED, issues=issues)
        artifacts = retrieval.get("artifacts", ())
        chosen = next((a for a in artifacts if a["representation"] == "original"), None) or next(
            (a for a in artifacts if a["representation"] == "html"), None
        )
        if chosen is None:
            return ToolOutcome(Status.FAILED, issues=_wire_issues(item.get("issues", ())) or [_NOT_ACQUIRED])
        return str(chosen["artifact_id"])

    async def _opened(
        self, invocation: Invocation, original_id: str, original: dict[str, Any], capture: dict[str, Any]
    ) -> ToolOutcome:
        reported = str(capture.get("media_type", original["media_type"]))
        label = capture.get("supplied_label")
        issues: list[Issue] = []
        result: dict[str, Any] = {"capture": capture, "original": original, "reported_media_type": reported}
        detected = await self._uploads.detect_artifact(invocation, original_id, reported)
        if isinstance(detected, Issue):
            unavailable = detected.code is IssueCode.PROVIDER_UNAVAILABLE
            if unavailable:
                issues.append(detected)
            result["capabilities"] = sub_capabilities(self._derivations, None, unavailable=unavailable)
            return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)
        metadata: dict[str, Any] | None = None
        timeout = self._core.timeout(invocation)
        if detected in FORMATS:
            derived = await self._derivations.representation(invocation, original_id, timeout=timeout)
            if isinstance(derived, Issue):
                issues.append(derived)
            else:
                detected = derived.document.format
                metadata = _text_metadata(derived.document.metadata, label)
        else:
            eligible, _ = self._derivations.serving("content.inspect", detected)
            if eligible:
                inspected = await self._derivations.inspect(invocation, original_id, detected, timeout=timeout)
                if isinstance(inspected, Issue):
                    issues.append(inspected)
                else:
                    metadata = _inspected_metadata(inspected.metadata, label)
        result["detected_format"] = detected
        result["format_mismatch"] = format_mismatch(detected, reported)
        if metadata:
            result["metadata"] = metadata
        result["capabilities"] = sub_capabilities(self._derivations, detected)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)
