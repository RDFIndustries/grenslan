"""``document_media``: the images embedded in a PDF's pages or placed in an Office file, each once (TC-030).

A selection names pages, or none for every page. Images are listed in page
order, at most ``max_items`` (and the item limit of the processor) per call,
and a continuation resumes the listing. Each distinct image is extracted once:
JPEG and PNG keep their encoding, anything else becomes PNG, and a mask
becomes alpha. An image larger than the processor's ``max_pixels`` is not
extracted; a ``resource_limit`` issue names the pages it is drawn on. Each
extracted image is checked by a confined worker and published as a derived
``image`` artifact of the original naming its page and placement. Extraction
neither runs embedded content nor fetches anything it refers to.

An Office file's images are selected by slide for a PPTX and by sheet for an
XLSX, and a DOCX's are all its images; each is located by the object that
places it and its slide or sheet. One the processor could not extract (over
``max_pixels``, or a metafile) is named in a ``resource_limit`` issue, and a
picture linked from outside the file is listed in the coverage, never fetched.
"""

from __future__ import annotations

import dataclasses
import math
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.protocol import MAX_ATTACHMENTS
from grenslan.providers import contract as pc
from grenslan.search.cursors import owner_of
from grenslan.service.derived_reuse import STILL_DERIVING, ReuseKey, request_key
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_sheets import sheet_scope
from grenslan.service.documents import NOTHING_FITS, TOKEN_SIZE, Inspection, failed, locator_wire, output_size
from grenslan.service.recheck import recheck
from grenslan.service.representations import Derivations
from grenslan.service.web_inspect import capped

_SELECTORS = {"pdf": "pages", "pptx": "slides", "xlsx": "sheet"}
"""The one selector each format's images are selected by; a DOCX's images take none."""


def _invalid(message: str) -> Issue:
    return Issue(IssueCode.INVALID_REQUEST, message, retryable=False)


def _omission_issues(format: str, omitted: Sequence[pc.Locator]) -> list[Issue]:
    """Why the processor left images out: too large, or not raster images."""
    if not omitted:
        return []
    if format == "pdf":
        where = sorted({locator.page for locator in omitted if locator.page is not None})
        message = "images larger than max_pixels were not extracted, on pages " + ", ".join(map(str, where))
        return [Issue(IssueCode.RESOURCE_LIMIT, message, retryable=False)]
    placed = sorted({_placed(locator) for locator in omitted})
    message = "images larger than max_pixels, or not raster images, were not extracted: " + "; ".join(placed)
    return [Issue(IssueCode.RESOURCE_LIMIT, message[:1000], retryable=False)]


def _entry(artifact: dict[str, Any], locator: dict[str, Any], name: str | None) -> dict[str, Any]:
    entry: dict[str, Any] = {"artifact": artifact, "locator": locator}
    if name:
        entry["name"] = name
    return entry


def _placed(locator: pc.Locator) -> str:
    """Where an Office file places an image, in words."""
    where = f"slide {locator.slide}" if locator.slide is not None else f"sheet {locator.sheet}" if locator.sheet else ""
    name = locator.object or "an image"
    return f"{name} on {where}" if where else name


class DocumentMedia:
    """Extracts, checks and publishes the images embedded in a PDF."""

    def __init__(self, core: Inspection, derivations: Derivations) -> None:
        self._core = core
        self._derivations = derivations

    async def __call__(
        self, invocation: Invocation, original_id: str, capture: dict[str, Any], format: str = "pdf"
    ) -> ToolOutcome:
        arguments = invocation.arguments
        selection = arguments.get("selection") or {}
        selector = _SELECTORS.get(format)
        others = sorted(name for name in selection if name != selector)
        if others:
            by = f"by {selector}" if selector else "all together"
            return failed(_invalid(f"the images of {format} content are selected {by}, not by {', '.join(others)}"))
        timeout = self._core.timeout(invocation)
        pages: tuple[int, ...] = ()
        chosen: pc.Selection | None = None
        if format == "pptx" and selection.get("slides"):
            chosen = pc.Selection(slides=tuple(sorted({int(slide) for slide in selection["slides"]})))
        elif format == "xlsx" and "sheet" in selection:
            inspected = await self._derivations.inspect(invocation, original_id, "xlsx", timeout=timeout)
            if isinstance(inspected, Issue):
                return failed(inspected)
            plan = sheet_scope({"sheet": selection["sheet"]}, inspected)  # matched as reading matches it
            if isinstance(plan, Issue):
                return failed(plan)
            chosen = pc.Selection(sheet=plan.sheets[0])
        if format == "pdf" and selection.get("pages"):
            inspected = await self._derivations.inspect(invocation, original_id, "pdf", timeout=timeout)
            if isinstance(inspected, Issue):
                return failed(inspected)
            count = inspected.metadata.page_count or 0
            pages = tuple(sorted({int(page) for page in selection["pages"]}))
            outside = [page for page in pages if not 1 <= page <= count]
            if outside:
                return failed(_invalid(f"the document has {count} pages; page {outside[0]} is not one of them"))
        state = self._core.resume(invocation, original_id)
        if isinstance(state, Issue):
            return failed(state)
        start = 0 if state is None else state.position
        eligible, declaring = self._derivations.serving("content.media", format)
        provider = next(iter(eligible or declaring), None)
        if provider is None:
            message = f"no configured content processor extracts images from {'PDF' if format == 'pdf' else format}"
            return failed(Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False))
        instance = self._core.instance_limits(provider)
        limit, _, max_items = self._core.bounds(invocation, provider)
        issues: list[Issue] = []
        bound = min(max_items, MAX_ATTACHMENTS)
        wanted = int(arguments.get("max_items", bound))
        if wanted > bound:
            wanted = bound
            issues.append(capped("max_items", bound, "the processing item limit"))
        media_types = tuple(arguments.get("media_types", ()))
        if pages:
            chosen = pc.Selection(pages=pages)

        def request(content: pc.ContentRequest) -> pc.MediaRequest:
            return pc.MediaRequest(
                content=replace(content, selection=chosen, continuation=str(start) if start else None),
                media_types=media_types,
            )

        inputs = {
            "format": format,
            "selection": dataclasses.asdict(chosen) if chosen is not None else None,
            "start": start,
            "max_items": wanted,
            "media_types": media_types,
        }
        key = ReuseKey(owner_of(invocation.context), original_id, "media", provider, request_key(inputs))
        reuse = self._derivations.reuse
        async with reuse.serialized(key, timeout) as left:
            if left is None:
                return failed(STILL_DERIVING)
            timeout = left
            found = reuse.find(invocation.context, key)
            if found is not None:
                facts = found.facts
                media = [
                    _entry(artifact, locator, name)
                    for artifact, (locator, name) in zip(found.artifacts, facts["entries"], strict=True)
                ]
                issues.extend(_omission_issues(format, facts["omitted"]))
                return self._result(
                    invocation, original_id, capture, format, media, facts, issues, limit, checked=len(media)
                )
            made = await self._derivations.images(
                invocation, original_id, "content.media", request, timeout=timeout, max_items=wanted, format=format
            )
            if isinstance(made, Issue):
                return failed(made)
            issues.extend(_omission_issues(format, made.coverage.omitted))
            checked = await recheck(
                made.images,
                memory_bytes=int(instance["max_memory_bytes"]),
                cpu_seconds=max(1, math.ceil(int(instance["max_cpu_ms"]) / 1000)),
                max_pixels=int(instance["max_pixels"]),
                deadline_monotonic=time.monotonic() + self._core.timeout(invocation),
                cancellation=invocation.cancellation,
            )
            store = self._core.store
            media = []
            names: list[str | None] = []
            for item in checked:
                if isinstance(item, Issue):
                    issues.append(item)
                    continue
                published = await store.publish_derived(
                    invocation,
                    original_id,
                    item.data,
                    representation="image",
                    media_type=item.media_type,
                    processing=item.processing,
                )
                if published.artifact is None:
                    if published.issue is not None:
                        issues.append(published.issue)
                    continue
                media.append(_entry(published.artifact, locator_wire(item.locator), item.name))
                names.append(item.name)
            facts = {
                "entries": [(entry["locator"], name) for entry, name in zip(media, names, strict=True)],
                "omitted": made.coverage.omitted,
                "description": made.coverage.description,
                "following": made.continuation,
            }
            outcome = self._result(
                invocation, original_id, capture, format, media, facts, issues, limit, checked=len(checked), fresh=True
            )
            if outcome.result is not None and len(media) == len(checked) and made.provider_id == provider:
                # Only a listing every image of which was published, by the instance the key names, is kept: a
                # missing one is extracted again later.
                reuse.keep(key, [str(entry["artifact"]["artifact_id"]) for entry in media], facts)
            return outcome

    def _result(
        self,
        invocation: Invocation,
        original_id: str,
        capture: dict[str, Any],
        format: str,
        media: list[dict[str, Any]],
        facts: dict[str, Any] | Any,
        issues: list[Issue],
        limit: int,
        *,
        checked: int,
        fresh: bool = False,
    ) -> ToolOutcome:
        """The listing's answer; a fresh listing's images are released again when it does not fit."""
        omitted: Sequence[pc.Locator] = facts["omitted"]
        following = facts["following"]
        coverage: dict[str, Any] = {
            "complete": following is None and not omitted and len(media) == checked,
            "inspected": [entry["locator"] for entry in media],
            "omitted": [locator_wire(locator) for locator in omitted],
        }
        notes = []
        if following is not None:
            notes.append("More embedded images follow; continue to list them.")
        if format != "pdf" and facts["description"]:
            notes.append(facts["description"])
        if notes:
            coverage["description"] = " ".join(notes)
        result: dict[str, Any] = {"capture": capture, "media": media, "coverage": coverage}
        if following is not None:
            result["omitted"] = True
            result["continuation"] = TOKEN_SIZE
        if output_size(result) > limit:
            if fresh:
                for entry in media:
                    self._core.store.release(invocation.context, str(entry["artifact"]["artifact_id"]))
            return failed(NOTHING_FITS)
        if following is not None:
            result["continuation"] = self._core.page_token(invocation, original_id, int(following), 0)
        if not media and issues and following is None and checked:
            return ToolOutcome(Status.FAILED, issues=issues)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)
