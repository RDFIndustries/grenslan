"""The ``document_*`` tools over a PDF's pages: selection to pages, and reading, finding and tables page by page.

A selection names pages directly, by an outline section or by an outline
title; with none it is every page. ``paragraphs`` and a ``character_range``
select within one page, so they need exactly one. Each call reads the
selected pages in order and derives at most ``PAGES_PER_CALL`` of them (T-455):
pages already stored are reused, and the rest of the selection is left for the
continuation, which names the next page and how far into it the call got.
Each page is read by its own method: ``native`` from the PDF's text layer,
``ocr`` by recognition; ``auto`` recognizes scanned and mixed pages and reads
the others natively. Every content item, match and cell names its page and its
region in points; recognized text is marked uncertain with its confidence
(TC-051). A page that cannot be read is reported with its own issue, and the
other pages are still answered.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.replies import Block
from grenslan.extraction.representation import Representation, Scope, SelectionError
from grenslan.extraction.tables import tables_of
from grenslan.providers import contract as pc
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.documents import (
    NOTHING_FITS,
    TOKEN_SIZE,
    TRUNCATED_ISSUE,
    Inspection,
    certainty_wire,
    failed,
    fitted,
    locator_wire,
    table_wire,
)
from grenslan.service.intelligence import Interpreter, not_used, route_ocr
from grenslan.service.representations import Derivations, Derived
from grenslan.service.web_inspect import (
    DEFAULT_CONTEXT_CHARS,
    DEFAULT_MAX_MATCHES,
    DEFAULT_READ_CHARS,
    MAX_CONTEXT_CHARS,
    capped,
    lowered,
)

if TYPE_CHECKING:
    from grenslan.service.document_sheets import SheetPlan

PAGES_PER_CALL = 8
"""The most pages one call derives when ``pdf`` reads them: a page already stored is reused, the rest wait for the
continuation. ``pdf-layout`` sets its own: 8 on a CPU, 32 on a GPU."""
PAGED_METHODS = frozenset({"auto", "native", "layout", "ocr"})
_NOT_RECOGNIZED = "No OCR processor is available, so the text in this page's images is not read; its own text is."
_IMAGES_UNREAD = (
    "The text in this page's images is not read: the native method reads the page's own text, and the layout "
    "method reads both."
)
_RECOGNIZED_KINDS = frozenset({"scanned", "mixed"})
_FOREIGN = ("sheet", "cells", "slides", "path", "records", "frames", "region")
_OMITTED_LISTED = 64
_NOTHING = "The selection matches no page of the document."


def _invalid(message: str) -> Issue:
    return Issue(IssueCode.INVALID_REQUEST, message, retryable=False)


@dataclass(frozen=True, slots=True)
class PagePlan:
    """The pages a call's selection names, in order, and what narrows the one page it may name."""

    pages: tuple[int, ...]
    within: pc.Selection | None
    """``paragraphs`` or ``character_range`` within the single selected page."""


def paged_scope(selection: Mapping[str, Any] | None, inspection: pc.Inspection) -> PagePlan | Issue:
    """The pages a public ``Selection`` names in an inspected PDF, or why the selection is refused.

    Pages must exist; a section is an outline entry's page range and a heading every entry with that title.
    """
    count = inspection.metadata.page_count or 0
    selection = selection or {}
    foreign = [name for name in _FOREIGN if name in selection]
    if foreign:
        return _invalid(f"PDF content cannot be selected by {', '.join(foreign)}")
    named = [name for name in ("pages", "section", "heading") if name in selection]
    if len(named) > 1:
        return _invalid("select pages by one of pages, section or heading, not several")
    if "pages" in selection:
        wanted = sorted(set(int(page) for page in selection["pages"]))
        outside = [page for page in wanted if not 1 <= page <= count]
        if outside:
            return _invalid(f"the document has {count} pages; page {outside[0]} is not one of them")
        pages = wanted
    elif named:
        sections = [node for node in inspection.structure if node.type == "section"]
        if "section" in selection:
            chosen = [node for node in sections if node.locator.section == selection["section"]]
        else:
            chosen = [node for node in sections if node.label == selection["heading"]]
        pages = sorted(
            {
                page
                for node in chosen
                if node.locator.page is not None
                for page in range(node.locator.page, node.locator.page + (node.count or 1))
                if page <= count
            }
        )
    else:
        pages = list(range(1, count + 1))
    within = None
    if "paragraphs" in selection or "character_range" in selection:
        if len(pages) != 1:
            return _invalid("paragraphs and character_range select within one page: name exactly one page")
        paragraphs = selection.get("paragraphs")
        characters = selection.get("character_range")
        within = pc.Selection(
            paragraphs=pc.Range(int(paragraphs["start"]), int(paragraphs["end"])) if paragraphs else None,
            character_range=pc.Range(int(characters["start"]), int(characters["end"])) if characters else None,
        )
    return PagePlan(tuple(pages), within)


def _kinds(inspection: pc.Inspection) -> dict[int, str]:
    return {
        node.locator.page: node.label
        for node in inspection.structure
        if node.type == "page" and node.locator.page is not None and node.label
    }


def page_method(requested: str, kind: str | None, *, recognizing: bool) -> str:
    """The method a page is read by: the caller's, or for ``auto`` recognition of a scanned page when an OCR
    processor is serving. A mixed page keeps its own text, read natively; ``layout`` reads its images too."""
    if requested != "auto":
        return requested
    return "ocr" if kind == "scanned" and recognizing else "native"


def item_processing(processing: dict[str, Any], block: Block) -> dict[str, Any]:
    """A content item's processing: its page's, with ``kind: "ocr"`` for text recognized from the page's images,
    so native and recognized text stay apart item by item."""
    if block.source == "ocr" and processing.get("kind") != "ocr":
        return {**processing, "kind": "ocr"}
    return processing


def unread_images(answer: Derived, kind: str | None, *, recognizing: bool, layout_declared: bool) -> Issue | None:
    """Why the text in the images of a scanned or mixed page that ``auto`` or ``layout`` read is missing, if it is."""
    if kind not in _RECOGNIZED_KINDS:
        return None
    method = answer.structured["processing"]["method"]
    if method == "ocr":
        return None
    if not recognizing:
        return Issue(IssueCode.PROVIDER_UNAVAILABLE, _NOT_RECOGNIZED, retryable=False)
    if method == "layout":
        return None
    code = IssueCode.PROVIDER_UNAVAILABLE if layout_declared else IssueCode.UNSUPPORTED_CAPABILITY
    return Issue(code, _IMAGES_UNREAD, retryable=layout_declared)


@dataclass(frozen=True, slots=True)
class UnitCall:
    """What a paged call works on: the original, its selected pages, where it resumes and its bounds."""

    original_id: str
    capture: dict[str, Any]
    plan: PagePlan | SheetPlan
    index: int
    offset: int
    window: tuple[Any, ...]
    """The pages this call reads, or a workbook's sheets by name."""
    answers: dict[Any, Derived | Issue]
    limit: int
    caller_bound: bool
    max_items: int


def _page(page: int, **extra: Any) -> dict[str, Any]:
    return {"type": "page", "page": page, **extra}


def _page_issues(call: UnitCall) -> list[Issue]:
    issues: list[Issue] = []
    for page in call.window:
        answer = call.answers[page]
        for issue in [answer] if isinstance(answer, Issue) else answer.issues:
            if issue not in issues:
                issues.append(issue)
    return issues


def page_coverage(call: UnitCall, read: list[dict[str, Any]], following: tuple[int, int] | None) -> dict[str, Any]:
    """What the call inspected, page by page, and what it left out: failed pages and the pages still to come."""
    failed_pages = [page for page in call.window if isinstance(call.answers[page], Issue)]
    rest = [int(page) for page in call.plan.pages[following[0] :]] if following is not None else []
    omitted = [_page(page) for page in failed_pages]
    omitted += [_page(page) for page in rest[:_OMITTED_LISTED]]
    truncated = any(isinstance(answer, Derived) and answer.document.truncated for answer in call.answers.values())
    wire: dict[str, Any] = {
        "complete": following is None and not failed_pages and not truncated,
        "inspected": read,
        "omitted": omitted,
    }
    notes = []
    if not call.plan.pages:
        notes.append(_NOTHING)
    if len(rest) > _OMITTED_LISTED:
        notes.append(f"{len(rest) - _OMITTED_LISTED} more selected pages follow those listed as omitted.")
    if notes:
        wire["description"] = " ".join(notes)
    return wire


class PagedDocuments:
    """Answers ``document_read``, ``document_find`` and ``document_tables`` for a PDF from its stored pages."""

    def __init__(self, core: Inspection, derivations: Derivations, *, interpreter: Interpreter | None = None) -> None:
        self._core = core
        self._derivations = derivations
        self._interpreter = interpreter

    async def windows(
        self, invocation: Invocation, original_id: str, capture: dict[str, Any]
    ) -> AsyncIterator[UnitCall | ToolOutcome]:
        """Each window of the selected pages in turn from the first, read as a read of that window is, while the
        invocation has time left; a refused window ends the walk."""
        start = 0
        while True:
            call = await self._call(invocation, original_id, capture, start=start)
            yield call
            if isinstance(call, ToolOutcome):
                return
            start = call.index + len(call.window)
            if start >= len(call.plan.pages) or not call.window or self._core.timeout(invocation) <= 0:
                return

    async def _call(
        self, invocation: Invocation, original_id: str, capture: dict[str, Any], *, start: int | None = None
    ) -> UnitCall | ToolOutcome:
        """The call's window: from its continuation, or from page ``start`` of the selection when given."""
        arguments = invocation.arguments
        method = str(arguments.get("method", "auto"))
        if method not in PAGED_METHODS:
            return failed(
                Issue(
                    IssueCode.UNSUPPORTED_CAPABILITY,
                    f"the {method} method is not available for PDF; auto, native, layout and ocr are",
                    retryable=False,
                )
            )
        timeout = self._core.timeout(invocation)
        inspected = await self._derivations.inspect(invocation, original_id, "pdf", timeout=timeout)
        if isinstance(inspected, Issue):
            return failed(inspected)
        plan = paged_scope(arguments.get("selection"), inspected)
        if isinstance(plan, Issue):
            return failed(plan)
        state = self._core.resume(invocation, original_id) if start is None else None
        if isinstance(state, Issue):
            return failed(state)
        index, offset = (start or 0, 0) if state is None else (state.position, state.chain_start)
        if index > len(plan.pages):
            return failed(_invalid("the continuation does not match this request"))
        layout = method in ("auto", "layout") and self._derivations.layout_reader() is not None
        window = plan.pages[index : index + (self._derivations.pages_per_call() if layout else PAGES_PER_CALL)]
        kinds = _kinds(inspected)
        if method in ("auto", "layout") and (unlisted := [page for page in window if page not in kinds]):
            # Inspection lists the first pages only; the kinds of later pages are asked for by number.
            more = await self._derivations.inspect(invocation, original_id, "pdf", timeout=timeout, pages=unlisted)
            if isinstance(more, Issue):
                return failed(more)
            kinds.update(_kinds(more))
        recognizing = self._derivations.ocr_languages() is not None
        ocr_provider = arguments.get("ocr_provider")
        answers: dict[int, Derived | Issue] = {}
        if layout:
            derived = await self._derivations.auto_pages(
                invocation,
                original_id,
                window,
                lambda page: page_method("auto", kinds.get(page), recognizing=recognizing),
                timeout=timeout,
            )
            answers.update(zip(window, derived, strict=True))
            # A scanned page layout found no text on at all, as when its fonts map no characters, is recognized
            # whole by the OCR processor rather than answered empty.
            blank = [
                page
                for page in window
                if kinds.get(page) == "scanned"
                and isinstance(answers[page], Derived)
                and not cast(Derived, answers[page]).document.blocks
            ]
            if blank and recognizing:
                recognized = await self._derivations.pages(
                    invocation, original_id, blank, method="ocr", timeout=timeout
                )
                answers.update(zip(blank, recognized, strict=True))
        else:
            groups: dict[str, list[int]] = {}
            for page in window:
                groups.setdefault(page_method(method, kinds.get(page), recognizing=recognizing), []).append(page)
            for page_method_name, pages in groups.items():
                if page_method_name == "ocr":
                    read = await self._recognized(invocation, original_id, pages, ocr_provider, timeout)
                    if isinstance(read, ToolOutcome):
                        return read
                    answers.update(zip(pages, read, strict=True))
                    continue
                derived = await self._derivations.pages(
                    invocation, original_id, pages, method=page_method_name, timeout=timeout
                )
                answers.update(zip(pages, derived, strict=True))
        if method in ("auto", "layout"):
            layout_declared = bool(self._derivations.layout_declared())
            for page in window:
                answer = answers[page]
                if not isinstance(answer, Derived):
                    continue
                unread = unread_images(
                    answer, kinds.get(page), recognizing=recognizing, layout_declared=layout_declared
                )
                if unread is not None and unread not in answer.issues:
                    answers[page] = dataclasses.replace(answer, issues=(*answer.issues, unread))
        provider = next(
            (
                str(answer.structured["processing"]["provider"])
                for answer in answers.values()
                if isinstance(answer, Derived)
            ),
            None,
        )
        eligible, declaring = self._derivations.serving("content.read", "pdf")
        provider = provider or next(iter(eligible or declaring), None)
        if provider is None:
            return failed(
                Issue(IssueCode.UNSUPPORTED_CAPABILITY, "no configured content processor reads PDF", retryable=False)
            )
        limit, caller_bound, max_items = self._core.bounds(invocation, provider)
        return UnitCall(original_id, capture, plan, index, offset, window, answers, limit, caller_bound, max_items)

    async def _recognized(
        self, invocation: Invocation, original_id: str, pages: list[int], named: Any, timeout: float
    ) -> list[Derived | Issue] | ToolOutcome:
        """``pages`` recognized by OCR: by a model-assisted instance when the call opts in and one may be used
        (``route_ocr``), else conventionally, with the reason a model was not used on each page's issues."""
        route = route_ocr(
            self._interpreter,
            self._derivations,
            invocation,
            "pdf",
            opted=bool(invocation.arguments.get("allow_model_assisted_ocr")),
            named=str(named) if named is not None else None,
        )
        if isinstance(route, Issue):
            return failed(route)
        notes = [route.issue] if route.issue is not None else []
        derived = await self._derivations.pages(
            invocation, original_id, pages, method="ocr", timeout=timeout, ocr_provider=route.provider
        )
        refused = [(page, answer) for page, answer in zip(pages, derived, strict=True) if isinstance(answer, Issue)]
        if route.model and refused:
            # A failed model path never hides conventional output.
            notes.append(not_used(refused[0][1]))
            again = await self._derivations.pages(
                invocation, original_id, [page for page, _ in refused], method="ocr", timeout=timeout
            )
            redone = dict(zip((page for page, _ in refused), again, strict=True))
            derived = [redone.get(page, answer) for page, answer in zip(pages, derived, strict=True)]
        if not notes:
            return derived
        return [
            dataclasses.replace(answer, issues=(*notes, *answer.issues)) if isinstance(answer, Derived) else answer
            for answer in derived
        ]

    def scope(self, unit: Any, representation: Representation, within: pc.Selection | None) -> Scope:
        """The scope of ``within`` in the representation of ``unit``, one page or sheet."""
        return representation.select(within)

    def where(self, unit: Any, **extra: Any) -> dict[str, Any]:
        """The public locator of ``unit``, one page or sheet, with ``extra`` fields."""
        return _page(unit, **extra)

    def coverage(self, call: UnitCall, read: list[dict[str, Any]], following: tuple[int, int] | None) -> dict[str, Any]:
        return page_coverage(call, read, following)

    def _token(self, invocation: Invocation, call: UnitCall, following: tuple[int, int]) -> str:
        return self._core.page_token(invocation, call.original_id, *following)

    def _finish(
        self,
        invocation: Invocation,
        call: UnitCall,
        build: Callable[[int], dict[str, Any]],
        wanted: int,
        name: str,
        issues: list[Issue],
        items_key: str,
    ) -> ToolOutcome:
        answer = fitted(build, max(1, wanted), call.limit)
        if answer is None:
            return failed(NOTHING_FITS)
        result, count = answer
        following = result.pop("_following", None)
        if following is not None:
            result["continuation"] = self._token(invocation, call, following)
            if count < wanted and not call.caller_bound:
                issues.append(lowered(name, count, call.limit))
        issues = [*issues, *_page_issues(call)]
        if any(isinstance(answer, Derived) and answer.document.truncated for answer in call.answers.values()):
            issues.append(TRUNCATED_ISSUE)
        if not result[items_key] and following is None and issues and not result["coverage"]["inspected"]:
            return ToolOutcome(Status.FAILED, issues=issues)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)

    async def read(
        self, invocation: Invocation, original_id: str, capture: dict[str, Any], *, structured: bool
    ) -> ToolOutcome:
        call = await self._call(invocation, original_id, capture)
        if isinstance(call, ToolOutcome):
            return call
        arguments = invocation.arguments
        issues: list[Issue] = []
        items: int | None = None
        if "max_items" in arguments:
            items = min(int(arguments["max_items"]), call.max_items)
            if items < int(arguments["max_items"]):
                issues.append(capped("max_items", items, "the processing item limit"))
        try:
            scopes = {
                page: self.scope(page, answer.representation, call.plan.within)
                for page, answer in call.answers.items()
                if isinstance(answer, Derived)
            }
        except SelectionError as error:
            return failed(_invalid(str(error)))

        def build(count: int) -> dict[str, Any]:
            content: list[dict[str, Any]] = []
            inspected: list[dict[str, Any]] = []
            artifacts: list[dict[str, Any]] = []
            remaining = count
            following: tuple[int, int] | None = None
            for position, page in enumerate(call.window):
                answer = call.answers[page]
                if isinstance(answer, Issue):
                    continue
                representation = answer.representation
                scope = scopes[page]
                begin = max(scope.start, call.offset) if position == 0 else scope.start
                pieces, cut = representation.read(dataclasses.replace(scope, start=begin), remaining)
                if items is not None and len(content) + len(pieces) > items:
                    keep = max(0, items - len(content))
                    cut = pieces[keep][1] if keep < len(pieces) else cut
                    pieces = pieces[:keep]
                for number, (block, start, end) in enumerate(pieces):
                    item: dict[str, Any] = {
                        "text": representation.text[start:end],
                        "locator": locator_wire(representation.locator(block, start, end)),
                        "processing": item_processing(answer.text["processing"], representation.blocks[block]),
                        **certainty_wire(*representation.certainty(block)),
                    }
                    if number == 0:
                        item["artifact"] = answer.text
                    content.append(item)
                    remaining -= end - start
                if structured:
                    artifacts.append(answer.structured)
                if cut is not None:
                    inspected.append(self.where(page, character_range={"start": begin, "end": cut}))
                    following = (call.index + position, cut)
                    break
                inspected.append(self.where(page))
                if remaining <= 0 and position + 1 < len(call.window):
                    following = (call.index + position + 1, 0)
                    break
            else:
                if call.index + len(call.window) < len(call.plan.pages):
                    following = (call.index + len(call.window), 0)
            result: dict[str, Any] = {
                "capture": call.capture,
                "content": content,
                "coverage": self.coverage(call, inspected, following),
            }
            if structured:
                result["artifacts"] = artifacts
            if following is not None:
                result["omitted"] = True
                result["continuation"] = TOKEN_SIZE
                result["_following"] = following
            return result

        wanted = int(arguments.get("max_chars", DEFAULT_READ_CHARS))
        return self._finish(invocation, call, build, wanted, "max_chars", issues, "content")

    async def find(self, invocation: Invocation, original_id: str, capture: dict[str, Any]) -> ToolOutcome:
        call = await self._call(invocation, original_id, capture)
        if isinstance(call, ToolOutcome):
            return call
        arguments = invocation.arguments
        issues: list[Issue] = []
        wanted = int(arguments.get("max_matches", DEFAULT_MAX_MATCHES))
        if wanted > call.max_items:
            wanted = call.max_items
            issues.append(capped("max_matches", wanted, "the processing item limit"))
        context_chars = int(arguments.get("context_chars", DEFAULT_CONTEXT_CHARS))
        if context_chars > MAX_CONTEXT_CHARS:
            context_chars = MAX_CONTEXT_CHARS
            issues.append(capped("context_chars", context_chars, "the most this service returns"))
        query = str(arguments["query"])
        case_sensitive = bool(arguments.get("case_sensitive", False))
        try:
            scopes = {
                page: self.scope(page, answer.representation, call.plan.within)
                for page, answer in call.answers.items()
                if isinstance(answer, Derived)
            }
        except SelectionError as error:
            return failed(_invalid(str(error)))

        def build(count: int) -> dict[str, Any]:
            matches: list[dict[str, Any]] = []
            inspected: list[dict[str, Any]] = []
            following: tuple[int, int] | None = None
            for position, page in enumerate(call.window):
                answer = call.answers[page]
                if isinstance(answer, Issue):
                    continue
                representation = answer.representation
                scope = scopes[page]
                begin = max(scope.start, call.offset) if position == 0 else scope.start
                found, cut = representation.find(
                    dataclasses.replace(scope, start=begin), query, case_sensitive, count - len(matches), context_chars
                )
                for item in found:
                    match: dict[str, Any] = {
                        "text": representation.text[item.start : item.end],
                        "locator": locator_wire(representation.locator(item.block, item.start, item.end)),
                        **certainty_wire(*representation.certainty(item.block)),
                    }
                    if item.before:
                        match["context_before"] = item.before
                    if item.after:
                        match["context_after"] = item.after
                    self._core.cite(invocation, answer.held(), match)
                    matches.append(match)
                if cut is not None:
                    inspected.append(self.where(page, character_range={"start": begin, "end": cut}))
                    following = (call.index + position, cut)
                    break
                inspected.append(self.where(page))
            else:
                if call.index + len(call.window) < len(call.plan.pages):
                    following = (call.index + len(call.window), 0)
            result: dict[str, Any] = {
                "capture": call.capture,
                "matches": matches,
                "coverage": self.coverage(call, inspected, following),
            }
            if following is not None:
                result["omitted"] = True
                result["continuation"] = TOKEN_SIZE
                result["_following"] = following
            return result

        return self._finish(invocation, call, build, wanted, "max_matches", issues, "matches")

    async def tables(self, invocation: Invocation, original_id: str, capture: dict[str, Any]) -> ToolOutcome:
        call = await self._call(invocation, original_id, capture)
        if isinstance(call, ToolOutcome):
            return call
        arguments = invocation.arguments
        issues: list[Issue] = []
        wanted = int(arguments.get("max_items", call.max_items))
        if wanted > call.max_items:
            wanted = call.max_items
            issues.append(capped("max_items", wanted, "the processing item limit"))
        try:
            scopes = {
                page: self.scope(page, answer.representation, call.plan.within)
                for page, answer in call.answers.items()
                if isinstance(answer, Derived)
            }
        except SelectionError as error:
            return failed(_invalid(str(error)))
        method_processing: dict[int, pc.Processing] = {}
        for page, answer in call.answers.items():
            if isinstance(answer, Derived):
                record = answer.structured["processing"]
                method_processing[page] = pc.Processing(
                    method=str(record["method"]), kind=record["kind"], implementation_id=str(record["provider"])
                )

        def build(count: int) -> dict[str, Any]:
            tables: list[dict[str, Any]] = []
            inspected: list[dict[str, Any]] = []
            listed = 0
            following: tuple[int, int] | None = None
            for position, page in enumerate(call.window):
                answer = call.answers[page]
                if isinstance(answer, Issue):
                    continue
                start = call.offset if position == 0 else 0
                found, cut = tables_of(
                    answer.representation, scopes[page], method_processing[page], count - listed, start
                )
                for table in found.tables:
                    tables.append(table_wire(table, answer.structured["processing"]))
                    listed += len(table.cells)
                if cut is not None:
                    following = (call.index + position, cut)
                    inspected.append(self.where(page))
                    break
                inspected.append(self.where(page))
            else:
                if call.index + len(call.window) < len(call.plan.pages):
                    following = (call.index + len(call.window), 0)
            result: dict[str, Any] = {
                "capture": call.capture,
                "tables": tables,
                "coverage": self.coverage(call, inspected, following),
            }
            if following is not None:
                result["omitted"] = True
                result["continuation"] = TOKEN_SIZE
                result["_following"] = following
            return result

        return self._finish(invocation, call, build, wanted, "max_items", issues, "tables")
