"""``document_read`` with ``interpretation``: each unit's text, then a model's reading of it (TC-057, PC-049).

The selection is divided into units (``interpretation_units``), and a call
returns, for each unit it reaches in order, the unit's deterministic items
followed by one generated item: the model's answer, its locator the unit's,
its processing naming the provider instance, model and material settings, and
the answer kept as a derived text artifact of the original. The output limit
is fitted over whole units, and the continuation resumes at the first unit not
returned, so original text is never sent twice and never runs ahead of its
reading. A unit whose generation fails or is refused keeps its deterministic
items, and coverage names it.

Generated text is the model's, not the source's: it is never reused by a later
call, never sent to another model, and never read by ``document_find``,
``quotation_verify`` or citations, which read the deterministic representations
only.

When interpretation cannot be served at all (no permission, intelligence off,
no instance for the capability, none serving, or every instance's disclosure
scope refusing), nothing is sent and the deterministic read answers, ``partial``,
with the reason.
"""

from __future__ import annotations

import math
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.representation import Scope
from grenslan.providers import contract as pc
from grenslan.service.artifacts import ArtifactStore
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.document_pages import PagedDocuments, item_processing
from grenslan.service.document_render import DEFAULT_DPI
from grenslan.service.documents import (
    NOTHING_FITS,
    TOKEN_SIZE,
    Inspection,
    Opened,
    certainty_wire,
    failed,
    locator_wire,
    output_size,
)
from grenslan.service.intelligence import Image, Interpreted, Interpreter, Material
from grenslan.service.interpretation_units import Uncovered, Unit, text_units
from grenslan.service.representations import Derivations, Derived, public_processing
from grenslan.service.web_inspect import DEFAULT_READ_CHARS

NOT_CONFIGURED = Issue(
    IssueCode.UNSUPPORTED_CAPABILITY, "optional intelligence is not configured in this service; nothing was sent"
)
_MIN_SECONDS = 1.0
"""Below this much time left, no further unit is started: its reading could not finish."""


ImageLoader = Callable[[], Awaitable[Image | Issue]]


@dataclass(frozen=True, slots=True)
class _Segment:
    unit: Unit
    answer: Derived
    resume: tuple[int, int]
    """Where a continuation that starts at this unit resumes."""
    image: ImageLoader | None = None
    """For ``vision``, what makes the image the model is sent instead of the unit's text."""
    refused: Issue | None = None
    """Why nothing is sent for the unit, whose text is still answered."""


@dataclass(slots=True)
class _Plan:
    """The units a call may reach, what no unit holds, and how its answer is bounded and continued."""

    segments: list[_Segment]
    uncovered: list[Uncovered]
    issues: list[Issue]
    after: tuple[int, int] | None
    """Where the call continues once every segment is returned: the next window of a paged document."""
    limit: int
    caller_bound: bool
    token: Callable[[tuple[int, int]], str]
    paged: bool


def describe(locator: Mapping[str, Any]) -> str:
    """A short name for what ``locator`` covers, for coverage descriptions."""
    kind = locator.get("type")
    if kind in ("page", "slide"):
        return f"{kind} {locator[kind]}"
    if kind == "sheet":
        return f"sheet {locator['sheet']!r}"
    characters = locator.get("character_range")
    if characters is not None:
        return f"characters {characters['start']} to {characters['end']}"
    return "the selection"


MODEL_READ = Issue(
    IssueCode.UNSUPPORTED_CAPABILITY,
    "text a model recognized is not sent to a model again; its pages are answered without a reading",
    retryable=False,
)
NOT_RENDERED = Issue(
    IssueCode.UNSUPPORTED_CAPABILITY,
    "vision reads rendered PDF pages, and image_inspect reads images; nothing was sent for this document",
)


async def publish_reading(
    store: ArtifactStore, invocation: Invocation, parent_id: str, locator: dict[str, Any], found: Interpreted
) -> dict[str, Any] | Issue:
    """The generated item for a model's answer, its text kept as a derived text artifact of ``parent_id``."""
    assert found.passage is not None  # noqa: S101 - published only for an answer
    assert found.provider_id is not None  # noqa: S101 - an answer names its instance
    processing = public_processing(found.passage.processing, found.provider_id, found.performed_at)
    published = await store.publish_derived(
        invocation,
        parent_id,
        str(found.passage.text).encode("utf-8"),
        representation="text",
        media_type="text/plain",
        processing=processing,
    )
    if published.artifact is None:
        assert published.issue is not None  # noqa: S101 - a publish answers an artifact or an issue
        return published.issue
    return {"text": found.passage.text, "locator": locator, "processing": processing, "artifact": published.artifact}


class InterpretedRead:
    def __init__(self, core: Inspection, derivations: Derivations, interpreter: Interpreter | None) -> None:
        self._core = core
        self._derivations = derivations
        self._interpreter = interpreter

    def refusal(self, invocation: Invocation) -> Issue | None:
        """Why the call's interpretation cannot be served at all, or None when an instance may be asked."""
        interpretation = invocation.arguments["interpretation"]
        if self._interpreter is None:
            return NOT_CONFIGURED
        return self._interpreter.refusal(
            invocation,
            str(interpretation["capability"]),
            sends_images=interpretation["capability"] == "vision",
            sends_prompt="prompt" in interpretation,
            provider=interpretation.get("provider"),
        )

    async def paged(
        self,
        invocation: Invocation,
        source: PagedDocuments,
        original_id: str,
        capture: dict[str, Any],
        *,
        pdf: bool,
        vision: bool = False,
    ) -> _Plan | ToolOutcome:
        """The units of the window of pages or sheets this call reads, from where its continuation resumes.

        With ``vision`` each page is one unit, and the model is sent the page rendered as ``document_render``
        renders it, within the model's pixel and input limits.
        """
        call = await source._call(invocation, original_id, capture)
        if isinstance(call, ToolOutcome):
            return call
        max_bytes = self._max_bytes(invocation)
        segments: list[_Segment] = []
        uncovered: list[Uncovered] = []
        issues: list[Issue] = []
        for position, key in enumerate(call.window):
            answer = call.answers[key]
            if isinstance(answer, Issue):
                issues.append(answer)
                uncovered.append(Uncovered(source.where(key), answer.message, answer.code))
                continue
            issues += [issue for issue in answer.issues if issue not in issues]
            scope = source.scope(key, answer.representation, call.plan.within)
            if vision:
                if position > 0 or call.offset == 0:
                    unit = _page_unit(answer, scope, int(key))
                    loader = self._renderer(invocation, original_id, int(key), max_bytes)
                    segments.append(_Segment(unit, answer, (call.index + position, 0), loader))
                continue
            units, left = text_units(answer.representation, scope, max_bytes, page=key if pdf else None)
            uncovered += left
            first = call.offset if position == 0 else 0
            refused = MODEL_READ if (answer.text.get("processing") or {}).get("model_assisted") else None
            segments += [
                _Segment(unit, answer, (call.index + position, number), refused=refused)
                for number, unit in enumerate(units)
                if number >= first
            ]
        following = call.index + len(call.window)
        after = (following, 0) if following < len(call.plan.pages) else None
        return _Plan(
            segments,
            uncovered,
            issues,
            after,
            call.limit,
            call.caller_bound,
            lambda resume: source._token(invocation, call, resume),
            paged=pdf,
        )

    def whole(self, invocation: Invocation, opened: Opened, selected: Scope) -> _Plan:
        """The units of a document read whole, from the unit its continuation resumes at."""
        answer = opened.derived
        units, uncovered = text_units(answer.representation, selected, self._max_bytes(invocation))
        first = opened.start(0)
        segments = [_Segment(unit, answer, (number, 0)) for number, unit in enumerate(units) if number >= first]
        return _Plan(
            segments,
            uncovered,
            [],
            None,
            opened.limit,
            opened.caller_bound,
            lambda resume: self._core.token(invocation, opened, resume[0], 0),
            paged=False,
        )

    def _max_bytes(self, invocation: Invocation) -> int:
        assert self._interpreter is not None  # noqa: S101 - asked only once interpretation may be served
        interpretation = invocation.arguments["interpretation"]
        return self._interpreter.max_input_bytes(str(interpretation["capability"]), interpretation.get("provider"))

    def _side(self, invocation: Invocation) -> int:
        """The longest side an image sent for the call's capability may have, so it stays within the pixel limit."""
        assert self._interpreter is not None  # noqa: S101 - asked only once interpretation may be served
        interpretation = invocation.arguments["interpretation"]
        pixels = self._interpreter.max_pixels(str(interpretation["capability"]), interpretation.get("provider"))
        return max(1, math.isqrt(pixels))

    def _renderer(self, invocation: Invocation, original_id: str, page: int, max_bytes: int) -> ImageLoader:
        side = self._side(invocation)

        async def render() -> Image | Issue:
            def request(content: pc.ContentRequest) -> pc.RenderRequest:
                selected = replace(content, selection=pc.Selection(pages=(page,)))
                return pc.RenderRequest(
                    content=selected, format="png", dpi=DEFAULT_DPI, max_width=side, max_height=side
                )

            made = await self._derivations.images(
                invocation, original_id, "content.render", request, timeout=self._core.timeout(invocation)
            )
            if isinstance(made, Issue):
                return made
            if not made.images:
                return Issue(IssueCode.EXTRACTION_FAILED, f"page {page} could not be rendered")
            image = made.images[0]
            if len(image.data) > max_bytes:
                return Issue(
                    IssueCode.RESOURCE_LIMIT,
                    f"page {page}, rendered, exceeds the model's input limit of {max_bytes} bytes and was not sent",
                )
            return Image(image.data, image.media_type)

        return render

    async def answer(
        self, invocation: Invocation, plan: _Plan, capture: dict[str, Any], *, structured: bool
    ) -> ToolOutcome:
        """Each unit in turn, its text and then its reading, while they fit the output limit and time remains."""
        assert self._interpreter is not None  # noqa: S101 - answered only once interpretation may be served
        arguments = invocation.arguments
        interpretation = arguments["interpretation"]
        capability = str(interpretation["capability"])
        wanted = int(arguments.get("max_chars", DEFAULT_READ_CHARS))
        content: list[dict[str, Any]] = []
        inspected: list[dict[str, Any]] = []
        unread: list[dict[str, Any]] = []
        artifacts: list[dict[str, Any]] = []
        issues: list[Issue] = list(plan.issues)
        with_artifact: set[str] = set()
        characters = 0
        following: tuple[int, int] | None = plan.after
        for number, segment in enumerate(plan.segments):
            if content and (characters >= wanted or self._core.timeout(invocation) < _MIN_SECONDS):
                following = segment.resume
                break
            items = self._deterministic(segment, with_artifact)
            material: Material | Issue = Material(text=segment.unit.text)
            if segment.image is not None:
                loaded = await segment.image()
                material = loaded if isinstance(loaded, Issue) else Material(images=(loaded,))
            if segment.refused is not None:
                found = Interpreted(None, None, [segment.refused])
            elif segment.unit.oversized is not None:
                found = Interpreted(None, None, [Issue(IssueCode.RESOURCE_LIMIT, segment.unit.oversized)])
            elif isinstance(material, Issue):
                found = Interpreted(None, None, [material])
            else:
                found = await self._interpreter.interpret(
                    invocation,
                    capability,
                    material,
                    prompt=interpretation.get("prompt"),
                    target_language=interpretation.get("target_language"),
                    provider=interpretation.get("provider"),
                    deadline=time.monotonic() + self._core.timeout(invocation),
                )
            if found.passage is not None:
                parent = str(segment.answer.text["parent_artifact_ids"][0])
                generated = await publish_reading(self._core.store, invocation, parent, segment.unit.locator, found)
                if isinstance(generated, Issue):
                    found.issues.append(generated)
                else:
                    items.append(generated)
            more = [*artifacts, segment.answer.structured] if structured else artifacts
            trial = self._result(capture, [*content, *items], [*inspected, segment.unit.locator], more, structured)
            rest = plan.segments[number + 1] if number + 1 < len(plan.segments) else None
            if rest is not None or plan.after is not None:
                trial["continuation"] = TOKEN_SIZE
            if output_size(trial) > plan.limit:
                if not content:
                    return failed(NOTHING_FITS)
                following = segment.resume
                break
            content += items
            inspected.append(segment.unit.locator)
            if structured and segment.answer.structured not in artifacts:
                artifacts.append(segment.answer.structured)
            characters += segment.unit.end - segment.unit.start
            if not any(item["processing"]["kind"] == "generated" for item in items):
                unread.append(segment.unit.locator)
            issues += [issue for issue in found.issues if issue not in issues]
        for left in plan.uncovered:
            issue = Issue(left.code, f"{describe(left.locator)}: {left.reason}")
            if issue not in issues:
                issues.append(issue)
        result = self._result(capture, content, inspected, artifacts, structured)
        coverage = result["coverage"]
        coverage["omitted"] = [left.locator for left in plan.uncovered]
        notes = []
        if unread:
            notes.append(f"No reading was generated for {', '.join(describe(locator) for locator in unread)}.")
        if plan.uncovered:
            notes.append(f"Not sent: {', '.join(describe(left.locator) for left in plan.uncovered)}.")
        if notes:
            coverage["description"] = " ".join(notes)
        coverage["complete"] = following is None and not unread and not plan.uncovered
        if following is not None:
            result["omitted"] = True
            result["continuation"] = plan.token(following)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)

    @staticmethod
    def _result(
        capture: dict[str, Any],
        content: list[dict[str, Any]],
        inspected: list[dict[str, Any]],
        artifacts: list[dict[str, Any]],
        structured: bool,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "capture": capture,
            "content": content,
            "coverage": {"complete": True, "inspected": list(inspected), "omitted": []},
        }
        if structured:
            result["artifacts"] = list(artifacts)
        return result

    @staticmethod
    def _deterministic(segment: _Segment, with_artifact: set[str]) -> list[dict[str, Any]]:
        """The unit's text items, as a read returns them; the first item of each representation names it."""
        answer = segment.answer
        representation = answer.representation
        unit = segment.unit
        if not unit.blocks:
            return []
        scope = Scope(unit.blocks, unit.start, unit.end, representation.locator(unit.blocks[0]))
        pieces, _ = representation.read(scope, unit.end - unit.start + 1)
        items: list[dict[str, Any]] = []
        for block, start, end in pieces:
            item: dict[str, Any] = {
                "text": representation.text[start:end],
                "locator": locator_wire(representation.locator(block, start, end)),
                "processing": item_processing(answer.text["processing"], representation.blocks[block]),
                **certainty_wire(*representation.certainty(block)),
            }
            if answer.text["artifact_id"] not in with_artifact:
                item["artifact"] = answer.text
                with_artifact.add(answer.text["artifact_id"])
            items.append(item)
        return items


def _page_unit(answer: Derived, scope: Scope, page: int) -> Unit:
    """One page as a unit: all its selected text, which may be none."""
    representation = answer.representation
    pieces, _ = representation.read(scope, len(representation.text) + 1)
    blocks = tuple(block for block, _, _ in pieces)
    start, end = (pieces[0][1], pieces[-1][2]) if pieces else (0, 0)
    text = "\n\n".join(representation.text[first:last] for _, first, last in pieces)
    return Unit({"type": "page", "page": page}, blocks, text, start, end)


Deterministic = Callable[[], Awaitable[ToolOutcome]]


async def with_refusal(read: Deterministic, refusal: Issue) -> ToolOutcome:
    """The deterministic read, ``partial`` with the reason interpretation was not served."""
    outcome = await read()
    if outcome.result is None:
        return outcome
    return ToolOutcome(Status.PARTIAL, result=outcome.result, issues=(*outcome.issues, refusal))
