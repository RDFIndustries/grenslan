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
that inspects it. A DOCX or PPTX is read whole into stored representations and
answered as the text formats are; a workbook is answered sheet by sheet
(``document_sheets``), and a PDF page by page (``document_pages``).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.detect import declared_format
from grenslan.extraction.protocol import FORMATS, OFFICE_FORMATS
from grenslan.extraction.provider import MAX_QUERY_CHARS, PROCESSING, structure
from grenslan.extraction.replies import DocTable
from grenslan.extraction.representation import (
    NOTHING,
    PATHED,
    RECORDED,
    SECTIONED,
    TRUNCATED,
    Representation,
    Scope,
    SelectionError,
    foreign_selectors,
    mismatch,
)
from grenslan.extraction.tables import TABLE_FORMATS, tables_of
from grenslan.providers import contract as pc
from grenslan.service.artifacts import artifact_id_from_uri
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_media import DocumentMedia
from grenslan.service.document_pages import PagedDocuments
from grenslan.service.document_render import DocumentRenderer
from grenslan.service.document_sheets import SheetDocuments
from grenslan.service.documents import (
    NOT_FOUND,
    NOT_RECEIVED,
    NOTHING_FITS,
    TOKEN_REFUSED,
    TOKEN_SIZE,
    TRUNCATED_ISSUE,
    Inspection,
    Opened,
    coverage_wire,
    failed,
    fitted,
    locator_wire,
    output_size,
    table_wire,
)
from grenslan.service.intelligence import Interpreter
from grenslan.service.interpreted_read import NOT_RENDERED, InterpretedRead, with_refusal
from grenslan.service.representations import WHOLE_OFFICE, Derivations
from grenslan.service.uploads import FORMAT_FROM_LABEL, MEDIA_TYPES, Uploads
from grenslan.service.web_inspect import (
    DEFAULT_CONTEXT_CHARS,
    DEFAULT_MAX_MATCHES,
    DEFAULT_READ_CHARS,
    MAX_CONTEXT_CHARS,
)
from grenslan.service.web_inspect import (
    capped as _capped,
)
from grenslan.service.web_inspect import (
    lowered as _lowered,
)
from grenslan.service.web_open import WebOpenHandler

DOCUMENT_TOOLS: Mapping[str, str | None] = {
    "document_inspect": "content.inspect",
    "document_read": "content.read",
    "document_find": "content.find",
    "document_tables": "content.tables",
    "document_render": "content.render",
    "document_media": "content.media",
}
"""Each document tool and the content capability it needs; None for a tool no processor serves yet."""

_FORMAT_OF_MEDIA_TYPE = {media_type: format for format, media_type in MEDIA_TYPES.items()}
_SAME_FORMAT = frozenset({"html", "xhtml"})
_NOT_ACQUIRED = Issue(IssueCode.RETRIEVAL_FAILED, "the URL could not be acquired as a document")
_NOT_OPENED = Issue(
    IssueCode.ACCESS_RESTRICTED,
    "this context may not acquire URLs (web_open), so it cannot open a document by URL; nothing was acquired",
    retryable=False,
)
_ENDED = frozenset({
    IssueCode.NOT_FOUND, IssueCode.ARTIFACT_EXPIRED, IssueCode.ARTIFACT_UNAVAILABLE, IssueCode.INTEGRITY_ERROR,
})  # fmt: skip
"""Issues that say the original itself cannot be read, rather than that detecting its format failed."""


def reported_format(media_type: str) -> str | None:
    """The adopted format a media type names, or None for a type that names none, such as a generic binary."""
    essence = media_type.split(";", 1)[0].strip().lower()
    return declared_format(media_type) or _FORMAT_OF_MEDIA_TYPE.get(essence)


def format_mismatch(detected: str, media_type: str) -> bool:
    """Whether the detected format differs materially from what the media type reports."""
    if not media_type:
        return False
    reported = reported_format(media_type)
    return reported is not None and reported != detected and not {reported, detected} <= _SAME_FORMAT


def claimed_media_type(capture: Mapping[str, Any]) -> str:
    """The media type a source claimed for a capture, or "" when none did.

    A web capture's is the server's. An upload's is a claim only when its label's extension chose it; otherwise
    the service chose it, and it says nothing a detected format could disagree with.
    """
    if capture.get("origin") == "supplied" and FORMAT_FROM_LABEL not in capture.get("retrieval_conditions", ()):
        return ""
    return str(capture.get("media_type", ""))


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
    """``value``'s calendar date, as the public ``published_at`` requires, from a date or a timestamp; None
    otherwise."""
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    try:
        return dt.datetime.fromisoformat(value).date().isoformat()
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


def wire_issues(items: Sequence[Mapping[str, Any]]) -> list[Issue]:
    return [
        Issue(IssueCode(item["code"]), item["message"], retryable=item.get("retryable"))
        for item in items
        if item.get("code") in {code.value for code in IssueCode}
    ]


async def acquire_original(web_open: WebOpenHandler | None, invocation: Invocation, url: str) -> str | ToolOutcome:
    """The artifact ID of the original ``url`` was acquired as by ``web_open``'s default route, or the failed
    outcome."""
    if web_open is None or not web_open.receives(invocation):
        return failed(web_open.refusal if web_open is not None else _NOT_ACQUIRED)
    if not web_open.may_open(invocation):
        return failed(_NOT_OPENED)
    async with web_open.open_pages(invocation) as pages:
        item = await pages.open(0, url)
    retrieval = item.get("retrieval") or {}
    artifacts = retrieval.get("artifacts", ())
    chosen = next((a for a in artifacts if a["representation"] == "original"), None) or next(
        (a for a in artifacts if a["representation"] == "html"), None
    )
    if chosen is None:
        # Nothing the answer could name was acquired, so what was is released rather than kept unreachable.
        pages.release([item])
        pages.settle(None)
        return ToolOutcome(Status.FAILED, issues=wire_issues(item.get("issues", ())) or [_NOT_ACQUIRED])
    pages.settle([item])
    return str(chosen["artifact_id"])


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
            acquired = await acquire_original(self._web_open, invocation, str(arguments["url"]))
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

    async def _opened(
        self, invocation: Invocation, original_id: str, original: dict[str, Any], capture: dict[str, Any]
    ) -> ToolOutcome:
        reported = str(capture.get("media_type", original["media_type"]))
        label = capture.get("supplied_label")
        issues: list[Issue] = []
        result: dict[str, Any] = {"capture": capture, "original": original, "reported_media_type": reported}
        detected = await self._uploads.detect_artifact(invocation, original_id, reported)
        if isinstance(detected, Issue):
            if detected.code in _ENDED:
                return failed(detected)
            if detected.code is IssueCode.UNSUPPORTED_CAPABILITY:
                # Content of no adopted format: a complete answer, with nothing any tool can do.
                result["capabilities"] = sub_capabilities(self._derivations, None)
                return ToolOutcome(Status.COMPLETED, result=result)
            # Detection did not finish, which says nothing about the content.
            result["capabilities"] = sub_capabilities(self._derivations, None, unavailable=True)
            return ToolOutcome(Status.PARTIAL, result=result, issues=[detected])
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
        result["format_mismatch"] = format_mismatch(detected, claimed_media_type(capture))
        if metadata:
            result["metadata"] = metadata
        result["capabilities"] = sub_capabilities(self._derivations, detected)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


def _unsupported(message: str) -> Issue:
    return Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False)


def _invalid(message: str) -> Issue:
    return Issue(IssueCode.INVALID_REQUEST, message, retryable=False)


def _range(value: Mapping[str, Any]) -> pc.Range:
    return pc.Range(int(value["start"]), int(value["end"]))


def scope_of(selection: Mapping[str, Any], detected_format: str) -> pc.Selection | Issue:
    """The provider-contract selection for a public ``Selection`` of content in ``detected_format``.

    A selector the format has nothing for is refused with ``invalid_request`` naming it: page, frame and region
    selectors on any text or Office format, slides outside PPTX, sheet and cells outside XLSX, ``section`` and
    ``heading`` outside HTML, XHTML, Markdown and DOCX, ``path`` outside JSON and XML, and ``records`` outside
    CSV and TSV.
    """
    if detected_format in FORMATS or detected_format in OFFICE_FORMATS:
        refused = [name for name in foreign_selectors(detected_format) if name in selection]
        refused += [name for name in ("section", "heading") if name in selection and detected_format not in SECTIONED]
        refused += ["path"] if "path" in selection and detected_format not in PATHED else []
        refused += ["records"] if "records" in selection and detected_format not in RECORDED else []
        if refused:
            return _invalid(f"{detected_format} content cannot be selected by {', '.join(refused)}")
    return pc.Selection(
        pages=tuple(selection.get("pages", ())),
        section=selection.get("section"),
        heading=selection.get("heading"),
        paragraphs=_range(selection["paragraphs"]) if "paragraphs" in selection else None,
        sheet=selection.get("sheet"),
        cells=selection.get("cells"),
        slides=tuple(selection.get("slides", ())),
        path=selection.get("path"),
        records=_range(selection["records"]) if "records" in selection else None,
        frames=tuple(selection.get("frames", ())),
        character_range=_range(selection["character_range"]) if "character_range" in selection else None,
    )


def _offset(start: int, end: int) -> dict[str, Any]:
    return {"type": "offset", "character_range": {"start": start, "end": end}}


def whole_coverage(
    representation: Representation, scope: Scope, chain_start: int, following: int | None, media_type: str
) -> dict[str, Any]:
    """What a read or find of ``scope`` has inspected over its chain of pages, and what it left out."""
    document = representation.document
    end = scope.end if following is None else following
    whole = chain_start <= scope.start and following is None
    wire: dict[str, Any] = {
        "complete": following is None and not document.truncated,
        "inspected": _inspected(scope, chain_start, end, whole=whole),
        "omitted": [] if following is None else [_offset(following, scope.end)],
    }
    notes = (
        NOTHING if not scope.blocks else None,
        TRUNCATED if document.truncated else None,
        mismatch(document, media_type),
        *document.notes,
        *scope.skipped,
    )
    if description := " ".join(note for note in notes if note):
        wire["description"] = description
    return wire


def _inspected(scope: Scope, start: int, end: int, *, whole: bool) -> list[dict[str, Any]]:
    """What a page chain inspected; nothing for a selection that matches no content."""
    if not scope.blocks:
        return []
    return [locator_wire(scope.locator) if whole else _offset(start, end)]


def _node(node: pc.StructureNode) -> dict[str, Any]:
    wire: dict[str, Any] = {"type": node.type, "locator": locator_wire(node.locator)}
    if node.label:
        wire["label"] = node.label
    if node.count is not None:
        wire["count"] = node.count
    if node.value_type:
        wire["value_type"] = node.value_type
    return wire


@dataclass(frozen=True, slots=True)
class _Target:
    """The original a call names, as stored: its artifact, its capture, and its format when that is binary."""

    original_id: str
    original: dict[str, Any]
    capture: dict[str, Any]
    binary: str | None


_METHODS = frozenset({"auto", "native"})
_LISTING_CONTINUES = "The structure listing continues on the next page."
_LISTING_CUT = "The content has more structure than the processing item limit; the rest is not listed."


class DocumentTool:
    """What the document tools share: the original a call names, and which source answers for its format."""

    def __init__(
        self, core: Inspection, derivations: Derivations, uploads: Uploads, *, interpreter: Interpreter | None = None
    ) -> None:
        self._core = core
        self._derivations = derivations
        self._uploads = uploads
        self._paged = PagedDocuments(core, derivations, interpreter=interpreter)
        self._sheets = SheetDocuments(core, derivations, interpreter=interpreter)

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    @staticmethod
    def _method_issue(arguments: Mapping[str, Any], format: str | None = None) -> Issue | None:
        """Why the call's method is refused for content of ``format``: PDF pages are also recognized by ``ocr``."""
        method = arguments.get("method", "auto")
        if format == "pdf":
            return None
        if method not in _METHODS:
            return _unsupported(f"the {method} method is not available; auto and native read the content as stored")
        return None

    async def _target(self, invocation: Invocation, *, detect: bool = True) -> _Target | ToolOutcome:
        """The named original; with ``detect``, a format its media type does not name as text is detected."""
        store = self._core.store
        context = invocation.context
        if not store.fetchable(context):
            return failed(NOT_RECEIVED)
        artifact_id = artifact_id_from_uri(str(invocation.arguments["artifact_uri"]))
        if artifact_id is None:
            return failed(NOT_FOUND)
        original_id = store.original_of(context, artifact_id)
        if original_id is None:
            return failed(store.describe(context, artifact_id).issue or NOT_FOUND)
        described = store.describe(context, original_id)
        capture = store.capture_of(context, original_id)
        if described.artifact is None or capture is None:
            return failed(described.issue or NOT_FOUND)
        media_type = str(described.artifact["media_type"])
        binary: str | None = None
        if detect and reported_format(media_type) not in FORMATS:
            detected = await self._uploads.detect_artifact(invocation, original_id, media_type)
            if isinstance(detected, Issue):
                return failed(detected)
            binary = None if detected in FORMATS else detected
        return _Target(original_id, described.artifact, capture, binary)

    async def _opened(self, invocation: Invocation, format: str | None = None) -> tuple[Opened, Scope] | ToolOutcome:
        """The original's stored representations, read as ``format`` when it is a DOCX or PPTX, and the scope the
        call's selection names in them."""
        opened = await self._core.open(invocation, uri_argument="artifact_uri", format=format)
        if isinstance(opened, ToolOutcome):
            return opened
        representation = opened.derived.representation
        selection = invocation.arguments.get("selection")
        chosen: pc.Selection | None = None
        if selection is not None:
            converted = scope_of(selection, representation.format)
            if isinstance(converted, Issue):
                return failed(converted)
            chosen = converted
        try:
            return opened, representation.select(chosen)
        except SelectionError as error:
            return failed(_invalid(str(error)))


class DocumentInspectHandler(DocumentTool):
    """``document_inspect``: a document's structure, metadata and sub-capabilities, in bounded pages (TC-026)."""

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        target = await self._target(invocation)
        if isinstance(target, ToolOutcome):
            return target
        if target.binary is not None:
            return await self._binary(invocation, target, target.binary)
        answer = await self._opened(invocation)
        if isinstance(answer, ToolOutcome):
            return answer
        opened, scope = answer
        arguments = invocation.arguments
        derived = opened.derived
        representation = derived.representation
        document = representation.document
        within = None if "selection" not in arguments else frozenset(scope.blocks)
        listed, summary = structure(representation, within)
        issues: list[Issue] = []
        wanted = int(arguments.get("max_items", opened.max_items))
        if wanted > opened.max_items:
            wanted = opened.max_items
            issues.append(_capped("max_items", wanted, "the processing item limit"))
        start = min(opened.start(0), len(listed))
        metadata = _text_metadata(document.metadata, target.capture.get("supplied_label"))
        media_type = claimed_media_type(derived.capture)

        def build(count: int) -> dict[str, Any]:
            end = start + count
            following = end if end < len(listed) else None
            notes = (
                NOTHING if not scope.blocks else None,
                TRUNCATED if document.truncated else None,
                _LISTING_CUT if document.listing_truncated else None,
                _LISTING_CONTINUES if following is not None else None,
                mismatch(document, media_type),
            )
            coverage: dict[str, Any] = {
                "complete": following is None and not document.truncated and not document.listing_truncated,
                "inspected": _inspected(scope, scope.start, scope.end, whole=True),
                "omitted": [],
            }
            if description := " ".join(note for note in notes if note):
                coverage["description"] = description
            result: dict[str, Any] = {"capture": derived.capture}
            if metadata:
                result["metadata"] = metadata
            result["structure"] = [_node(node) for node in (*listed[start:end], *summary)]
            result["coverage"] = coverage
            result["capabilities"] = sub_capabilities(self._derivations, document.format)
            if following is not None:
                result["omitted"] = True
                result["continuation"] = TOKEN_SIZE
                result["_following"] = following
            return result

        answer_fitted = fitted(build, max(1, wanted), opened.limit)
        if answer_fitted is None:
            return failed(NOTHING_FITS)
        result, count = answer_fitted
        following = result.pop("_following", None)
        if following is not None:
            result["continuation"] = self._core.token(invocation, opened, following, 0)
        if count < wanted and not opened.caller_bound and start + count < len(listed):
            issues.append(_lowered("max_items", count, opened.limit))
        if document.truncated:
            issues.append(TRUNCATED_ISSUE)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)

    async def _binary(self, invocation: Invocation, target: _Target, format: str) -> ToolOutcome:
        arguments = invocation.arguments
        if "continuation" in arguments:
            return failed(TOKEN_REFUSED)
        if "selection" in arguments:
            return failed(_unsupported(f"{format} content cannot be inspected by selection yet"))
        inspected = await self._derivations.inspect(
            invocation, target.original_id, format, timeout=self._core.timeout(invocation)
        )
        if isinstance(inspected, Issue):
            return failed(inspected)
        result: dict[str, Any] = {"capture": target.capture}
        if metadata := _inspected_metadata(inspected.metadata, target.capture.get("supplied_label")):
            result["metadata"] = metadata
        result["structure"] = [_node(node) for node in inspected.structure]
        result["coverage"] = coverage_wire(inspected.coverage)
        result["capabilities"] = sub_capabilities(self._derivations, format)
        if inspected.coverage.complete:
            return ToolOutcome(Status.COMPLETED, result=result)
        issue = Issue(
            IssueCode.EXTRACTION_FAILED,
            inspected.coverage.description or "the content was inspected only in part",
            retryable=False,
        )
        return ToolOutcome(Status.PARTIAL, result=result, issues=[issue])


def text_alone(invocation: Invocation) -> Invocation:
    """The call without its ``interpretation``, for the read that answers when none is served.

    Its continuation is bound to the arguments without ``interpretation``, so a token resumes only the kind of
    read that issued it: an interpreted read counts units, the text alone characters, and either refuses the
    other's token rather than resume at the wrong place.
    """
    arguments = {name: value for name, value in invocation.arguments.items() if name != "interpretation"}
    return dataclasses.replace(invocation, arguments=arguments)


class DocumentReadHandler(DocumentTool):
    """``document_read``: a selection's text in bounded pages, the original by reference, or the metadata (TC-027).

    ``text`` and ``structured`` return the same passages; ``structured`` also references the stored structured
    representation. The ``image`` and ``html`` representations are not available. PDF is read page by page, by
    ``auto``, ``native`` or ``ocr``; a workbook sheet by sheet; other formats by ``auto`` or ``native``, and binary
    formats no processor reads only as their original. ``interpretation`` adds a model's reading of each unit of the
    text (``interpreted_read``) when an intelligence instance may serve it, and otherwise answers the text alone with
    the reason.
    """

    def __init__(
        self, core: Inspection, derivations: Derivations, uploads: Uploads, *, interpreter: Interpreter | None = None
    ) -> None:
        super().__init__(core, derivations, uploads, interpreter=interpreter)
        self._interpreted = InterpretedRead(core, derivations, interpreter)

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        refused = self._refusal(arguments)
        if refused is not None:
            return failed(refused)
        if "interpretation" in arguments:
            refusal = self._interpreted.refusal(invocation)
            if refusal is not None:
                return await with_refusal(lambda: self._read(text_alone(invocation)), refusal)
            return await self._interpret(invocation)
        return await self._read(invocation)

    async def _interpret(self, invocation: Invocation) -> ToolOutcome:
        """The read with each unit's reading added, for the text and structured representations."""
        arguments = invocation.arguments
        structured = arguments.get("representation", "text") == "structured"
        target = await self._target(invocation)
        if isinstance(target, ToolOutcome):
            return target
        if (issue := self._method_issue(arguments, target.binary)) is not None:
            return failed(issue)
        vision = arguments["interpretation"]["capability"] == "vision"
        if vision and target.binary != "pdf":
            return await with_refusal(lambda: self._read(text_alone(invocation)), NOT_RENDERED)
        plan: Any
        if target.binary in ("pdf", "xlsx"):
            source = self._paged if target.binary == "pdf" else self._sheets
            plan = await self._interpreted.paged(
                invocation, source, target.original_id, target.capture, pdf=target.binary == "pdf", vision=vision
            )
            if isinstance(plan, ToolOutcome):
                return plan
        elif target.binary is not None and target.binary not in WHOLE_OFFICE:
            return failed(_unsupported(f"no configured content processor reads {target.binary} text"))
        else:
            answer = await self._opened(invocation, target.binary)
            if isinstance(answer, ToolOutcome):
                return answer
            plan = self._interpreted.whole(invocation, *answer)
        return await self._interpreted.answer(invocation, plan, target.capture, structured=structured)

    async def _read(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        wanted_representation = str(arguments.get("representation", "text"))
        if wanted_representation in ("original", "metadata"):
            extra = [name for name in ("selection", "continuation") if name in arguments]
            if extra:
                message = f"the {wanted_representation} representation is whole; it takes no {' or '.join(extra)}"
                return failed(_invalid(message))
        target = await self._target(invocation, detect=wanted_representation != "original")
        if isinstance(target, ToolOutcome):
            return target
        if wanted_representation == "original":
            result = {
                "capture": target.capture,
                "content": [],
                "coverage": {"complete": True, "inspected": [{"type": "whole"}], "omitted": []},
                "artifacts": [target.original],
            }
            return ToolOutcome(Status.COMPLETED, result=result)
        if (issue := self._method_issue(arguments, target.binary)) is not None:
            return failed(issue)
        if target.binary == "pdf" and wanted_representation in ("text", "structured"):
            return await self._paged.read(
                invocation, target.original_id, target.capture, structured=wanted_representation == "structured"
            )
        if target.binary == "xlsx" and wanted_representation in ("text", "structured"):
            return await self._sheets.read(
                invocation, target.original_id, target.capture, structured=wanted_representation == "structured"
            )
        if target.binary is not None and target.binary not in WHOLE_OFFICE:
            return failed(
                _unsupported(f"no configured content processor reads {target.binary} {wanted_representation}")
            )
        answer = await self._opened(invocation, target.binary)
        if isinstance(answer, ToolOutcome):
            return answer
        opened, selected = answer
        if wanted_representation == "metadata":
            return self._metadata(opened, target)
        return self._passages(invocation, opened, selected, structured=wanted_representation == "structured")

    @classmethod
    def _refusal(cls, arguments: Mapping[str, Any]) -> Issue | None:
        representation = arguments.get("representation", "text")
        if representation in ("image", "html"):
            return _unsupported(f"the {representation} representation is not available for documents")
        if "interpretation" in arguments and representation not in ("text", "structured"):
            return _invalid("interpretation reads the text or structured representation")
        return None

    def _metadata(self, opened: Opened, target: _Target) -> ToolOutcome:
        derived = opened.derived
        metadata = _text_metadata(derived.document.metadata, target.capture.get("supplied_label"))
        item = {
            "text": json.dumps(metadata, ensure_ascii=False),
            "media_type": "application/json",
            "locator": {"type": "whole"},
            "processing": derived.text["processing"],
        }
        result = {
            "capture": derived.capture,
            "content": [item],
            "coverage": {"complete": True, "inspected": [{"type": "whole"}], "omitted": []},
        }
        if output_size(result) > opened.limit:
            return failed(NOTHING_FITS)
        return ToolOutcome(Status.COMPLETED, result=result)

    def _passages(self, invocation: Invocation, opened: Opened, selected: Scope, *, structured: bool) -> ToolOutcome:
        arguments = invocation.arguments
        derived = opened.derived
        representation = derived.representation
        scope = dataclasses.replace(selected, start=max(selected.start, opened.start(selected.start)))
        chain_start = opened.chain_start(selected.start)
        processing = derived.text["processing"]
        media_type = claimed_media_type(derived.capture)
        issues: list[Issue] = []
        items: int | None = None
        if "max_items" in arguments:
            items = int(arguments["max_items"])
            if items > opened.max_items:
                items = opened.max_items
                issues.append(_capped("max_items", items, "the processing item limit"))

        def build(count: int) -> dict[str, Any]:
            pieces, following = representation.read(scope, count)
            if items is not None and len(pieces) > items:
                following = pieces[items][1]
                pieces = pieces[:items]
            content: list[dict[str, Any]] = [
                {
                    "text": representation.text[start:end],
                    "locator": locator_wire(representation.locator(index, start, end)),
                    "processing": processing,
                }
                for index, start, end in pieces
            ]
            if content:
                content[0]["artifact"] = derived.text
            result: dict[str, Any] = {
                "capture": derived.capture,
                "content": content,
                "coverage": whole_coverage(representation, selected, chain_start, following, media_type),
            }
            if structured:
                result["artifacts"] = [derived.structured]
            if following is not None:
                result["omitted"] = True
                result["continuation"] = TOKEN_SIZE
                result["_following"] = following
            return result

        wanted = int(arguments.get("max_chars", DEFAULT_READ_CHARS))
        wanted = max(1, min(wanted, scope.end - scope.start))
        answer = fitted(build, wanted, opened.limit)
        if answer is None:
            return failed(NOTHING_FITS)
        result, count = answer
        following = result.pop("_following", None)
        if following is not None:
            result["continuation"] = self._core.token(invocation, opened, following, chain_start)
        if count < wanted and not opened.caller_bound and following is not None:
            issues.append(_lowered("max_chars", count, opened.limit))
        if derived.document.truncated:
            issues.append(TRUNCATED_ISSUE)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


class DocumentRenderHandler(DocumentTool):
    """``document_render``: images of a PDF's selected pages or regions (TC-030); other formats are unsupported."""

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        target = await self._target(invocation)
        if isinstance(target, ToolOutcome):
            return target
        if target.binary in OFFICE_FORMATS:
            return failed(
                _unsupported(
                    f"no configured content processor renders {target.binary} content; read it, or deliver the "
                    "original with document_read representation original"
                )
            )
        if target.binary != "pdf":
            format = target.binary or reported_format(str(target.original["media_type"])) or "this"
            return failed(_unsupported(f"no configured content processor renders {format} content"))
        return await DocumentRenderer(self._core, self._derivations)(invocation, target.original_id, target.capture)


class DocumentMediaHandler(DocumentTool):
    """``document_media``: the images embedded in a PDF's pages (TC-030); other formats are unsupported."""

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        target = await self._target(invocation)
        if isinstance(target, ToolOutcome):
            return target
        if target.binary in OFFICE_FORMATS:
            return await DocumentMedia(self._core, self._derivations)(
                invocation, target.original_id, target.capture, target.binary
            )
        if target.binary != "pdf":
            format = target.binary or reported_format(str(target.original["media_type"])) or "this"
            return failed(_unsupported(f"no configured content processor extracts images from {format} content"))
        return await DocumentMedia(self._core, self._derivations)(invocation, target.original_id, target.capture)


class DocumentFindHandler(DocumentTool):
    """``document_find``: literal matches in a selection of a document's text, with the search's coverage (TC-028)."""

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        if len(arguments.get("query", "")) > MAX_QUERY_CHARS:
            return (_invalid(f"the query must be at most {MAX_QUERY_CHARS} characters"),)
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        if arguments.get("match_mode", "literal") != "literal":
            return failed(_unsupported("regular expressions are not supported; find matches literal text only"))
        target = await self._target(invocation)
        if isinstance(target, ToolOutcome):
            return target
        if (issue := self._method_issue(arguments, target.binary)) is not None:
            return failed(issue)
        if target.binary == "pdf":
            return await self._paged.find(invocation, target.original_id, target.capture)
        if target.binary == "xlsx":
            return await self._sheets.find(invocation, target.original_id, target.capture)
        if target.binary is not None and target.binary not in WHOLE_OFFICE:
            return failed(_unsupported(f"no configured content processor searches {target.binary} content yet"))
        answer = await self._opened(invocation, target.binary)
        if isinstance(answer, ToolOutcome):
            return answer
        opened, selected = answer
        derived = opened.derived
        representation = derived.representation
        scope = dataclasses.replace(selected, start=max(selected.start, opened.start(selected.start)))
        chain_start = opened.chain_start(selected.start)
        media_type = claimed_media_type(derived.capture)
        issues: list[Issue] = []
        wanted = int(arguments.get("max_matches", DEFAULT_MAX_MATCHES))
        if wanted > opened.max_items:
            wanted = opened.max_items
            issues.append(_capped("max_matches", wanted, "the processing item limit"))
        context_chars = int(arguments.get("context_chars", DEFAULT_CONTEXT_CHARS))
        if context_chars > MAX_CONTEXT_CHARS:
            context_chars = MAX_CONTEXT_CHARS
            issues.append(_capped("context_chars", context_chars, "the most this service returns"))
        query = str(arguments["query"])
        case_sensitive = bool(arguments.get("case_sensitive", False))

        def build(count: int) -> dict[str, Any]:
            found, following = representation.find(scope, query, case_sensitive, count, context_chars)
            matches = []
            for item in found:
                match: dict[str, Any] = {
                    "text": representation.text[item.start : item.end],
                    "locator": locator_wire(representation.locator(item.block, item.start, item.end)),
                }
                if item.before:
                    match["context_before"] = item.before
                if item.after:
                    match["context_after"] = item.after
                self._core.cite(invocation, derived.held(), match)
                matches.append(match)
            result: dict[str, Any] = {
                "capture": derived.capture,
                "matches": matches,
                "coverage": whole_coverage(representation, selected, chain_start, following, media_type),
            }
            if following is not None:
                result["omitted"] = True
                result["continuation"] = TOKEN_SIZE
                result["_following"] = following
            return result

        answer_fitted = fitted(build, wanted, opened.limit)
        if answer_fitted is None:
            return failed(NOTHING_FITS)
        result, count = answer_fitted
        following = result.pop("_following", None)
        if following is not None:
            result["continuation"] = self._core.token(invocation, opened, following, chain_start)
        if count < wanted and not opened.caller_bound and following is not None:
            issues.append(_lowered("max_matches", count, opened.limit))
        if derived.document.truncated:
            issues.append(TRUNCATED_ISSUE)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


def _table_selected(table: DocTable, selected: frozenset[int]) -> bool:
    """Whether a selection of ``selected`` blocks includes ``table``: by its first row, or a records table by
    any of its rows."""
    if table.records:
        return any(index in selected for index in range(table.block - 1, table.block - 1 + table.rows))
    return table.block - 1 in selected


_INCOMPLETE_TABLE = Issue(
    IssueCode.RESOURCE_LIMIT,
    "a table has more cells than the parser could list; the rest of that table is not described",
    retryable=False,
)


class DocumentTablesHandler(DocumentTool):
    """``document_tables``: the tables of a selection as typed cells, continued by cell (TC-029).

    ``max_items`` bounds the cells of one page, never more than the processing item limit. A table is in a
    selection when its first row is; a CSV or TSV selection of records keeps the header row. HTML, XHTML,
    Markdown, CSV, TSV, PDF and the Office formats have tables; other formats are unsupported.
    """

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        target = await self._target(invocation)
        if isinstance(target, ToolOutcome):
            return target
        if (issue := self._method_issue(arguments, target.binary)) is not None:
            return failed(issue)
        if target.binary == "pdf":
            return await self._paged.tables(invocation, target.original_id, target.capture)
        if target.binary == "xlsx":
            return await self._sheets.tables(invocation, target.original_id, target.capture)
        if target.binary is not None and target.binary not in WHOLE_OFFICE:
            return failed(
                _unsupported(f"no configured content processor extracts tables from {target.binary} content yet")
            )
        answer = await self._opened(invocation, target.binary)
        if isinstance(answer, ToolOutcome):
            return answer
        opened, scope = answer
        derived = opened.derived
        representation = derived.representation
        if representation.format not in TABLE_FORMATS:
            return failed(_unsupported(f"{representation.format} content has no tables"))
        issues: list[Issue] = []
        wanted = int(arguments.get("max_items", opened.max_items))
        if wanted > opened.max_items:
            wanted = opened.max_items
            issues.append(_capped("max_items", wanted, "the processing item limit"))
        start = opened.start(0)
        processing = derived.structured["processing"]
        selected = frozenset(scope.blocks)
        incomplete = any(
            not table.complete and _table_selected(table, selected) for table in representation.document.tables
        )

        def build(count: int) -> dict[str, Any]:
            listed, following = tables_of(representation, scope, PROCESSING, count, start)
            coverage: dict[str, Any] = {
                "complete": listed.coverage.complete,
                "inspected": _inspected(scope, scope.start, scope.end, whole=True),
                "omitted": [],
            }
            notes = (
                NOTHING if not scope.blocks else None,
                listed.coverage.description,
                *representation.document.notes,
                *scope.skipped,
            )
            if description := " ".join(note for note in notes if note):
                coverage["description"] = description
            result: dict[str, Any] = {
                "capture": derived.capture,
                "tables": [table_wire(table, processing) for table in listed.tables],
                "coverage": coverage,
            }
            if following is not None:
                result["omitted"] = True
                result["continuation"] = TOKEN_SIZE
                result["_following"] = following
            return result

        fitted_answer = fitted(build, wanted, opened.limit)
        if fitted_answer is None:
            return failed(NOTHING_FITS)
        result, count = fitted_answer
        following = result.pop("_following", None)
        if following is not None:
            result["continuation"] = self._core.token(invocation, opened, following, 0)
        if count < wanted and not opened.caller_bound and following is not None:
            issues.append(_lowered("max_items", count, opened.limit))
        if incomplete:
            issues.append(_INCOMPLETE_TABLE)
        if derived.document.truncated:
            issues.append(TRUNCATED_ISSUE)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)
