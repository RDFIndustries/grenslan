"""``quotation_verify``: a quotation checked against the text the service holds for an artifact (TC-041, TC-055).

The text is the one the reading tools answer from: a document's or web page's stored representation, each
selected PDF page and workbook sheet, or each recognized frame of an image. Every selected page, sheet and frame
is read within the caller's time, since a mismatch may be answered only after the whole scope was read; what time
did not allow is reported as not inspected and makes the finding ``inconclusive``. Each occurrence is answered as
one match per cited artifact it spans, each with its locator in that artifact's text and, for a caller who may
resolve them, its citation. Matching itself is ``quotations``; no model is involved.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Any, cast

import anyio

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.protocol import IMAGE_FORMATS
from grenslan.extraction.replies import Block, Document
from grenslan.extraction.representation import SEPARATOR, Representation, SelectionError
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_pages import UnitCall
from grenslan.service.document_tools import DocumentTool, claimed_media_type, whole_coverage
from grenslan.service.documents import (
    NOTHING_FITS,
    TRUNCATED_ISSUE,
    certainty_wire,
    failed,
    fitted,
    locator_wire,
    output_size,
)
from grenslan.service.image_tools import OCR_FRAME_WINDOW, ImageOcrHandler, image_target
from grenslan.service.locating import HeldText
from grenslan.service.quotations import GAP, Normalization, Occurrence, Piece, finding, occurrences
from grenslan.service.representations import WHOLE_OFFICE, Derivations, Derived

__all__ = ["QuotationVerifyHandler"]

CONTEXT_CHARS = 100
"""The most surrounding text given on each side of an occurrence."""
OMITTED_LISTED = 64
"""The most pages, sheets or frames listed as not inspected; the rest are counted in a note."""

# A failure to reach the artifact or its text answers ``unavailable``; these stay refusals of the request.
_REFUSALS = frozenset(
    {IssueCode.INVALID_REQUEST, IssueCode.UNAUTHORIZED, IssueCode.ACCESS_RESTRICTED, IssueCode.UNSUPPORTED_CAPABILITY}
)


@dataclass(frozen=True, slots=True)
class _Source:
    """One cited artifact's text in the scope: where each of its pieces lies in its representation's text."""

    representation: Representation
    held: HeldText | None
    """The stored text the matches cite; None when nothing was kept to cite, as for a frame a full store refused."""
    pieces: tuple[tuple[int, int, int, int], ...]
    """(block, start in the representation's text, end there, start in the piece's text) of each block read."""
    kind: str
    """``whole``, ``page``, ``sheet`` or ``frame``."""
    unit: Any = None
    single_frame: bool = False


@dataclass
class _Gathered:
    sources: list[_Source] = dataclasses.field(default_factory=list)
    pieces: list[Piece] = dataclasses.field(default_factory=list)
    inspected: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    omitted: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)
    issues: list[Issue] = dataclasses.field(default_factory=list)
    complete: bool = True
    limit: int = 0
    first: dict[str, Any] | None = None
    """The descriptor answered as the result's ``artifact`` when no match names one."""

    def add(self, source: _Source, piece: Piece) -> None:
        """Add ``source``; its text continues from the previous source's only for the next page of a PDF."""
        previous = self.sources[-1] if self.sources else None
        follows = (
            previous is not None
            and source.kind == previous.kind == "page"
            and int(source.unit) == int(previous.unit) + 1
        )
        self.sources.append(source)
        self.pieces.append(dataclasses.replace(piece, key=len(self.pieces), follows=follows))


def _source(
    representation: Representation,
    scope_blocks: Sequence[tuple[int, int, int]],
    held: HeldText | None,
    kind: str,
    unit: Any = None,
    *,
    single_frame: bool = False,
) -> tuple[_Source, Piece]:
    """The blocks read of one cited artifact, and their text, joined by ``GAP`` where blocks were left out."""
    pieces: list[tuple[int, int, int, int]] = []
    texts: list[str] = []
    position = 0
    previous: int | None = None
    for block, start, end in scope_blocks:
        if previous is not None:
            texts.append(SEPARATOR if block == previous + 1 else GAP)
        pieces.append((block, start, end, position))
        texts.append(representation.text[start:end])
        position += end - start + len(SEPARATOR)
        previous = block
    source = _Source(representation, held, tuple(pieces), kind, unit, single_frame)
    blocks = tuple((block, local, local + end - start) for block, start, end, local in pieces)
    uncertain = frozenset(block for block, *_ in pieces if representation.certainty(block)[0])
    return source, Piece(len(texts), "".join(texts), blocks, uncertain)


def _global(source: _Source, local: int, *, end: bool) -> tuple[int, int]:
    """The (block, offset in the representation's text) of a position in the piece's text: a start within a block,
    or an end just past one of its characters, as every occurrence's parts are."""
    for block, start, stop, at in source.pieces:
        length = stop - start
        if (at < local <= at + length) if end else (at <= local < at + length):
            return block, start + local - at
    raise ValueError("an occurrence starts or ends outside the blocks read")


class QuotationVerifyHandler(DocumentTool):
    """``quotation_verify``: where a quotation occurs in an artifact's stored text, and whether that settles it."""

    def __init__(self, core: Any, derivations: Derivations, uploads: Any, ocr: ImageOcrHandler | None = None) -> None:
        super().__init__(core, derivations, uploads)
        self._ocr = ocr

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        normalized = arguments.get("match_mode") == "normalized"
        steps = cast(list[Normalization], arguments["normalization"]) if normalized else None
        method = "literal" + (f"; normalized: {', '.join(steps)}" if steps else "")
        gathered = await self._gather(invocation)
        if isinstance(gathered, ToolOutcome):
            if gathered.status is not Status.FAILED or any(issue.code in _REFUSALS for issue in gathered.issues):
                return gathered
            return self._unavailable(gathered.issues, method)
        pieces = gathered.pieces
        # Matching and normalization run in a worker thread, so a long text does not hold up other requests.
        found, more = await anyio.to_thread.run_sync(
            functools.partial(occurrences, pieces, str(arguments["quotation"]), steps)
        )
        any_uncertain = any(piece.uncertain for piece in pieces)
        verdict = finding(found, complete=gathered.complete, any_uncertain=any_uncertain)
        if any(len(occurrence.parts) > 1 for occurrence in found):
            method += "; spans artifacts"
        entries = [(occurrence, index, part) for occurrence in found for index, part in enumerate(occurrence.parts)]

        def build(count: int) -> dict[str, Any]:
            # Fitted with previews of the citations, so only the ones answered are made and kept.
            matches = [
                self._match(invocation, gathered, pieces, occurrence, index, part, preview=True)
                for occurrence, index, part in entries[:count]
            ]
            result: dict[str, Any] = {
                "finding": verdict,
                "capture": None,
                "artifact": None,
                "coverage": self._coverage(gathered),
                "method": method,
            }
            if matches:
                result["matches"] = matches
            if verdict == "normalized_match":
                result["normalization"] = list(steps or ())
            return result

        answer = fitted(build, len(entries), gathered.limit) if entries else None
        if answer is None:
            empty = build(0)
            if output_size(empty) > gathered.limit:
                return failed(NOTHING_FITS)
            answer = (empty, 0)
        result, count = answer
        for match, (_, _, (key, _, _)) in zip(result.get("matches", ()), entries, strict=False):
            held = gathered.sources[int(cast(int, key))].held
            if "citation" in match and held is not None:
                self._core.cite(invocation, held, match)
        issues = list(gathered.issues)
        if more or count < len(entries):
            issues.append(TRUNCATED_ISSUE)
        self._identify(invocation, result, gathered, entries[:count])
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)

    # The text in scope

    async def _gather(self, invocation: Invocation) -> _Gathered | ToolOutcome:
        target = await self._target(invocation)
        if isinstance(target, ToolOutcome):
            return target
        if target.binary in IMAGE_FORMATS:
            return await self._frames(invocation, target.binary)
        if (issue := self._method_issue(invocation.arguments, target.binary)) is not None:
            return failed(issue)
        gathered = _Gathered(first=target.original)
        if target.binary in ("pdf", "xlsx"):
            return await self._units(invocation, target.original_id, target.capture, target.binary, gathered)
        if target.binary is not None and target.binary not in WHOLE_OFFICE:
            message = f"no configured content processor reads {target.binary} content for quotation checks"
            return failed(Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False))
        opened = await self._opened(invocation, target.binary)
        if isinstance(opened, ToolOutcome):
            return opened
        found, scope = opened
        derived = found.derived
        representation = derived.representation
        taken, _ = representation.read(scope, len(representation.text))
        gathered.add(*_source(representation, taken, derived.held(), "whole"))
        coverage = whole_coverage(representation, scope, scope.start, None, claimed_media_type(derived.capture))
        gathered.inspected += coverage["inspected"]
        gathered.complete = bool(coverage["complete"])
        if "description" in coverage:
            gathered.notes.append(str(coverage["description"]))
        gathered.limit = found.limit
        gathered.first = derived.text
        return gathered

    async def _units(
        self, invocation: Invocation, original_id: str, capture: dict[str, Any], format: str, gathered: _Gathered
    ) -> _Gathered | ToolOutcome:
        reader = self._paged if format == "pdf" else self._sheets
        kind = "page" if format == "pdf" else "sheet"
        last: UnitCall | None = None
        async for call in reader.windows(invocation, original_id, capture):
            if isinstance(call, ToolOutcome):
                return call
            last = call
            read: list[dict[str, Any]] = []
            for unit in call.window:
                answer = call.answers[unit]
                if not isinstance(answer, Derived):
                    if answer not in gathered.issues:
                        gathered.issues.append(answer)
                    continue
                gathered.issues.extend(issue for issue in answer.issues if issue not in gathered.issues)
                try:
                    scope = reader.scope(unit, answer.representation, call.plan.within)
                except SelectionError as error:
                    return failed(Issue(IssueCode.INVALID_REQUEST, str(error), retryable=False))
                taken, _ = answer.representation.read(scope, len(answer.representation.text))
                gathered.add(*_source(answer.representation, taken, answer.held(), kind, unit))
                read.append(reader.where(unit))
                if gathered.first is None or gathered.first.get("representation") == "original":
                    gathered.first = answer.text
            coverage = reader.coverage(call, read, None)
            gathered.inspected += coverage["inspected"]
            gathered.omitted += coverage["omitted"]
            gathered.complete = gathered.complete and bool(coverage["complete"])
            if "description" in coverage:
                gathered.notes.append(str(coverage["description"]))
            gathered.limit = call.limit
        if last is not None:
            following = last.index + len(last.window)
            rest = list(last.plan.pages[following:])
            if rest:
                gathered.complete = False
                gathered.omitted += [reader.where(unit) for unit in rest[:OMITTED_LISTED]]
                plural = "s" if len(rest) > 1 else ""
                gathered.notes.append(f"{len(rest)} selected {kind}{plural} could not be read in the time allowed.")
        return gathered

    async def _frames(self, invocation: Invocation, format: str) -> _Gathered | ToolOutcome:
        if self._ocr is None:
            message = "no OCR processor is configured to read the text in images"
            return failed(Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False))
        selection = invocation.arguments.get("selection") or {}
        if extra := sorted(set(selection) - {"frames"}):
            message = f"an image's text is selected by frames, not {', '.join(extra)}"
            return failed(Issue(IssueCode.INVALID_REQUEST, message, retryable=False))
        target = await image_target(self._core, self._uploads, invocation, str(invocation.arguments["artifact_uri"]))
        if isinstance(target, ToolOutcome):
            return target
        timeout = self._core.timeout(invocation)
        inspected = await self._derivations.inspected(invocation, target.named_id, format, timeout=timeout)
        if isinstance(inspected, Issue):
            return failed(inspected)
        image = inspected[0].image
        count = image.frame_count if image is not None and image.frame_count else 1
        frames = [int(frame) for frame in selection.get("frames", range(1, count + 1))]
        if beyond := [frame for frame in frames if frame > count]:
            message = f"the image has {count} frame{'s' if count > 1 else ''}; frame {beyond[0]} is not one of them"
            return failed(Issue(IssueCode.INVALID_REQUEST, message, retryable=False))
        single = count == 1
        gathered = _Gathered(first=target.artifact)
        position = 0
        while position < len(frames):
            if self._core.timeout(invocation) <= 0:
                break
            window = frames[position : position + OCR_FRAME_WINDOW]
            position += len(window)
            recognized = await self._ocr.recognized(
                invocation, target, format, window, timeout=self._core.timeout(invocation)
            )
            if isinstance(recognized, Issue):
                gathered.issues.append(recognized)
                gathered.omitted += [{"type": "frame", "frame": frame} for frame in window]
                gathered.complete = False
                continue
            value, issues, provider_id, kept = recognized
            gathered.issues.extend(issue for issue in issues if issue not in gathered.issues)
            gathered.complete = gathered.complete and value.coverage.complete and not issues
            gathered.limit = self._core.bounds(invocation, provider_id)[0]
            for frame in window:
                blocks = tuple(block for block in value.blocks if int(block.locator.frame or 1) == frame)
                held = None
                if frame in kept:
                    # The stored frame this text was read from or kept as, and no other recognition of it.
                    found = await self._derivations.held(invocation, kept[frame], {"type": "frame", "frame": frame})
                    held = found if isinstance(found, HeldText) else None
                if held is not None:
                    representation = held.representation
                else:
                    document = Document(
                        "text",
                        {},
                        tuple(Block("paragraph", block.text, source="ocr", uncertain=True) for block in blocks),
                        (),
                        (),
                        (),
                        False,
                    )
                    representation = Representation.of(document)
                taken, _ = representation.read(representation.select(None), len(representation.text))
                unit = frame if held is not None else (frame, blocks)
                gathered.add(*_source(representation, taken, held, "frame", unit, single_frame=single))
                gathered.inspected.append({"type": "whole"} if single else {"type": "frame", "frame": frame})
        rest = frames[position:]
        if rest:
            gathered.complete = False
            gathered.omitted += [{"type": "frame", "frame": frame} for frame in rest[:OMITTED_LISTED]]
            gathered.notes.append(f"{len(rest)} selected frames could not be read in the time allowed.")
        return gathered

    # The answer

    def _locator(self, source: _Source, start: int, end: int) -> dict[str, Any]:
        """The locator of the characters ``start`` to ``end`` of ``source``'s representation text."""
        representation = source.representation
        first = next(block for block, low, high, _ in source.pieces if low <= start < high)
        last = next(block for block, low, high, _ in reversed(source.pieces) if low < end <= high)
        characters = {"start": start, "end": end}
        if source.kind == "frame":
            frame, blocks = source.unit if isinstance(source.unit, tuple) else (source.unit, None)
            wire: dict[str, Any] = {"type": "whole"} if source.single_frame else {"type": "frame", "frame": frame}
            if first == last:
                ocr_blocks = source.held.frame_blocks if source.held is not None else blocks
                if ocr_blocks is not None and first < len(ocr_blocks):
                    region = locator_wire(ocr_blocks[first].locator).get("region")
                    if region is not None:
                        wire["region"] = region
                        if source.single_frame:
                            wire["type"] = "region"
                wire["paragraph"] = first + 1
            return {**wire, "character_range": characters}
        if first == last:
            return locator_wire(representation.locator(first, start, end))
        if source.kind == "page":
            return {"type": "page", "page": int(source.unit), "character_range": characters}
        if source.kind == "sheet":
            return {"type": "sheet", "sheet": str(source.unit), "character_range": characters}
        return {"type": "offset", "character_range": characters}

    def _match(
        self,
        invocation: Invocation,
        gathered: _Gathered,
        pieces: Sequence[Piece],
        occurrence: Occurrence,
        index: int,
        part: tuple[Hashable, int, int],
        *,
        preview: bool = False,
    ) -> dict[str, Any]:
        key, low, high = part
        source = gathered.sources[int(cast(int, key))]
        piece = pieces[int(cast(int, key))]
        (_, start), (_, end) = _global(source, low, end=False), _global(source, high, end=True)
        representation = source.representation
        match: dict[str, Any] = {
            "text": representation.text[start:end],
            "locator": self._locator(source, start, end),
        }
        blocks = [block for block, low_at, high_at, _ in source.pieces if low_at < end and high_at > start]
        if len(blocks) == 1:
            match.update(certainty_wire(*representation.certainty(blocks[0])))
        elif any(representation.certainty(block)[0] for block in blocks):
            match["uncertain"] = True
        if index == 0 and (before := piece.text[max(0, low - CONTEXT_CHARS) : low]):
            match["context_before"] = before
        if index == len(occurrence.parts) - 1 and (after := piece.text[high : high + CONTEXT_CHARS]):
            match["context_after"] = after
        if source.held is not None:
            self._core.cite(invocation, source.held, match, preview=preview)
        return match

    def _coverage(self, gathered: _Gathered) -> dict[str, Any]:
        wire: dict[str, Any] = {
            "complete": gathered.complete,
            "inspected": gathered.inspected,
            "omitted": gathered.omitted,
        }
        if gathered.notes:
            wire["description"] = " ".join(dict.fromkeys(gathered.notes))
        return wire

    def _identify(
        self,
        invocation: Invocation,
        result: dict[str, Any],
        gathered: _Gathered,
        entries: Sequence[tuple[Occurrence, int, tuple[Hashable, int, int]]],
    ) -> None:
        """Fill in the result's capture, and as its artifact the first match's cited text, else the first read."""
        artifact = gathered.first
        for _, _, (key, _, _) in entries:
            held = gathered.sources[int(cast(int, key))].held
            if held is not None:
                artifact = held.artifact
                break
        store = self._core.store
        context = invocation.context
        original_id = store.original_of(context, str(artifact["artifact_id"])) if artifact is not None else None
        capture = store.capture_of(context, original_id) if original_id is not None else None
        if capture is not None:
            result["capture"] = capture
        else:
            del result["capture"]
        if artifact is not None:
            result["artifact"] = artifact
        else:
            del result["artifact"]

    @staticmethod
    def _unavailable(issues: Sequence[Issue], method: str) -> ToolOutcome:
        coverage: dict[str, Any] = {"complete": False, "inspected": [], "omitted": [{"type": "whole"}]}
        if issues:
            coverage["description"] = issues[0].message
        result = {"finding": "unavailable", "coverage": coverage, "method": method}
        return ToolOutcome(Status.PARTIAL, result=result, issues=list(issues))
