"""The ``document_*`` tools over a workbook's sheets: selection, and reading, finding and tables sheet by sheet.

A workbook is read one sheet at a time, each sheet its own stored
representation. A selection names one sheet, matched exactly or, when exactly
one sheet's name matches without regard to case, that sheet; with none it is
every visible sheet in workbook order, and the coverage names the hidden sheets
it left out. A hidden sheet is read when it is named, and the coverage says it
is hidden. ``cells``, ``paragraphs`` and ``character_range`` select within the
one sheet named. Each call derives at most ``SHEETS_PER_CALL`` sheets: sheets
already stored are reused, and the rest of the selection is left for the
continuation, which names the next sheet and how far into it the call got. A
continuation inside a sheet holds only while that sheet's stored
representation does.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction.representation import Representation, Scope
from grenslan.providers import contract as pc
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_pages import PagedDocuments, UnitCall
from grenslan.service.documents import TOKEN_REFUSED, failed
from grenslan.service.representations import Derived

SHEETS_PER_CALL = 4
"""The most sheets one call derives: a sheet already stored is reused, the rest wait for the continuation."""
_FOREIGN = ("pages", "slides", "section", "heading", "path", "records", "region", "frames")
_OMITTED_LISTED = 64
_NOTHING = "The workbook has no visible sheet."


def _invalid(message: str) -> Issue:
    return Issue(IssueCode.INVALID_REQUEST, message, retryable=False)


@dataclass(frozen=True, slots=True)
class SheetPlan:
    """The sheets a call's selection names, in workbook order, and what narrows the one sheet it may name."""

    sheets: tuple[str, ...]
    hidden: frozenset[str]
    """The selected sheets that are hidden: read because they were named."""
    skipped: tuple[str, ...]
    """The hidden sheets left out because none was named."""
    within: pc.Selection | None
    """``cells``, ``paragraphs`` or ``character_range`` within the single selected sheet."""
    unlisted: int = 0
    """How many of the workbook's sheets its inspection could not list, so a walk of every sheet misses them."""
    total: int = 0
    """How many sheets the workbook has, as its inspection counted them."""

    @property
    def pages(self) -> tuple[str, ...]:
        """The selected sheets, as the units the paged reader walks."""
        return self.sheets


def _resolve(name: str, sheets: list[str], total: int) -> str | Issue:
    if name in sheets:
        return name
    folded = [sheet for sheet in sheets if sheet.casefold() == name.casefold()]
    if len(folded) == 1:
        return folded[0]
    if folded:
        return _invalid(f"several sheets are named {name!r} apart from case; name one exactly as it is written")
    return _invalid(f"none of the workbook's {total} sheets is named {name!r}")


def sheet_scope(selection: Mapping[str, Any] | None, inspection: pc.Inspection) -> SheetPlan | Issue:
    """The sheets a public ``Selection`` names in an inspected workbook, or why the selection is refused."""
    listed = [
        (node.locator.sheet, node.label == "hidden")
        for node in inspection.structure
        if node.type == "sheet" and node.locator.sheet is not None
    ]
    names = [name for name, _ in listed]
    hidden = {name for name, is_hidden in listed if is_hidden}
    total = max(inspection.metadata.sheet_count or 0, len(names))
    selection = selection or {}
    foreign = [name for name in _FOREIGN if name in selection]
    if foreign:
        return _invalid(f"xlsx content cannot be selected by {', '.join(foreign)}")
    if "sheet" in selection:
        resolved = _resolve(str(selection["sheet"]), names, total)
        if isinstance(resolved, Issue):
            return resolved
        chosen: tuple[str, ...] = (resolved,)
        skipped: tuple[str, ...] = ()
    else:
        if "cells" in selection:
            return _invalid("cells selects within one sheet: name it in selection.sheet")
        chosen = tuple(name for name in names if name not in hidden)
        skipped = tuple(name for name in names if name in hidden)
    within = None
    if any(name in selection for name in ("cells", "paragraphs", "character_range")):
        if len(chosen) != 1:
            return _invalid("paragraphs and character_range select within one sheet: name it in selection.sheet")
        paragraphs = selection.get("paragraphs")
        characters = selection.get("character_range")
        within = pc.Selection(
            sheet=chosen[0],
            cells=selection.get("cells"),
            paragraphs=pc.Range(int(paragraphs["start"]), int(paragraphs["end"])) if paragraphs else None,
            character_range=pc.Range(int(characters["start"]), int(characters["end"])) if characters else None,
        )
    unlisted = 0 if "sheet" in selection else total - len(names)
    return SheetPlan(chosen, frozenset(name for name in chosen if name in hidden), skipped, within, unlisted, total)


class SheetDocuments(PagedDocuments):
    """Answers ``document_read``, ``document_find`` and ``document_tables`` for a workbook from its stored sheets."""

    async def _call(
        self, invocation: Invocation, original_id: str, capture: dict[str, Any], *, start: int | None = None
    ) -> UnitCall | ToolOutcome:
        timeout = self._core.timeout(invocation)
        inspected = await self._derivations.inspect(invocation, original_id, "xlsx", timeout=timeout)
        if isinstance(inspected, Issue):
            return failed(inspected)
        plan = sheet_scope(invocation.arguments.get("selection"), inspected)
        if isinstance(plan, Issue):
            return failed(plan)
        state = self._core.resume_sheets(invocation, original_id) if start is None else None
        if isinstance(state, Issue):
            return failed(state)
        index, offset = (start or 0, 0) if state is None else (state.position, state.chain_start)
        if index > len(plan.sheets):
            return failed(_invalid("the continuation does not match this request"))
        window = plan.sheets[index : index + SHEETS_PER_CALL]
        derived = await self._derivations.sheets(invocation, original_id, window, timeout=timeout)
        answers: dict[Any, Derived | Issue] = dict(zip(window, derived, strict=True))
        if state is not None and state.structured_id != original_id:
            # A token inside a sheet pages through the representation it was issued for, and no other.
            first = answers.get(window[0]) if window else None
            if not isinstance(first, Derived) or first.structured["artifact_id"] != state.structured_id:
                return failed(TOKEN_REFUSED)
        provider = next(
            (
                str(answer.structured["processing"]["provider"])
                for answer in answers.values()
                if isinstance(answer, Derived)
            ),
            None,
        )
        eligible, declaring = self._derivations.serving("content.read", "xlsx")
        provider = provider or next(iter(eligible or declaring), None)
        if provider is None:
            return failed(
                Issue(IssueCode.UNSUPPORTED_CAPABILITY, "no configured content processor reads xlsx", retryable=False)
            )
        limit, caller_bound, max_items = self._core.bounds(invocation, provider)
        return UnitCall(original_id, capture, plan, index, offset, window, answers, limit, caller_bound, max_items)

    def scope(self, unit: Any, representation: Representation, within: pc.Selection | None) -> Scope:
        # Naming the sheet reads it even when it is hidden: the plan only names a hidden sheet the caller named.
        return representation.select(within or pc.Selection(sheet=str(unit)))

    def where(self, unit: Any, **extra: Any) -> dict[str, Any]:
        return {"type": "sheet", "sheet": str(unit), **extra}

    def coverage(self, call: UnitCall, read: list[dict[str, Any]], following: tuple[int, int] | None) -> dict[str, Any]:
        """What the call inspected, sheet by sheet, and what it left out: failed sheets and the sheets still to come,
        with the notes on the sheets it read and the hidden sheets it skipped."""
        plan = call.plan
        assert isinstance(plan, SheetPlan)  # noqa: S101 - a sheet call is planned by sheet
        failed_sheets = [sheet for sheet in call.window if isinstance(call.answers[sheet], Issue)]
        rest = list(plan.sheets[following[0] :]) if following is not None else []
        omitted = [self.where(sheet) for sheet in failed_sheets]
        omitted += [self.where(sheet) for sheet in rest[:_OMITTED_LISTED]]
        truncated = any(isinstance(answer, Derived) and answer.document.truncated for answer in call.answers.values())
        notes: list[str] = []
        if not plan.sheets:
            notes.append(_NOTHING)
        read_sheets = {str(item["sheet"]) for item in read}
        for sheet in call.window:
            answer = call.answers[sheet]
            if sheet not in read_sheets or not isinstance(answer, Derived):
                continue
            if sheet in plan.hidden:
                notes.append(f"Sheet {sheet} is hidden.")
            notes.extend(answer.document.notes)
        notes.extend(
            f"Hidden sheet {name!r} is not read; name it in selection.sheet to read it." for name in plan.skipped
        )
        if len(rest) > _OMITTED_LISTED:
            notes.append(f"{len(rest) - _OMITTED_LISTED} more selected sheets follow those listed as omitted.")
        if plan.unlisted:
            are = "is" if plan.unlisted == 1 else "are"
            notes.append(
                f"{plan.unlisted} of the workbook's {plan.total} sheets {are} not listed, because the listing reached "
                "the processing item limit or a sheet's name is too long, and so not read."
            )
        wire: dict[str, Any] = {
            "complete": following is None and not failed_sheets and not truncated and not plan.unlisted,
            "inspected": read,
            "omitted": omitted,
        }
        if notes:
            wire["description"] = " ".join(dict.fromkeys(notes))
        return wire

    def _token(self, invocation: Invocation, call: UnitCall, following: tuple[int, int]) -> str:
        index, offset = following
        structured_id = call.original_id
        if offset:
            answer = call.answers.get(call.plan.pages[index])
            if isinstance(answer, Derived):
                structured_id = str(answer.structured["artifact_id"])
        return self._core.sheet_token(invocation, call.original_id, structured_id, index, offset)
