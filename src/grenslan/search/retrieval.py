"""Retrieval of ranked ``web_search`` results (TC-013).

The discovery results a call returns are attempted one at a time, in their returned order, each acquired as a
``web_open`` item would be, until ``max_sources`` of them are readable. A result that cannot be fetched at all is
skipped without counting as an attempt; an attempt that is not readable is kept, with its own status and issues,
and the next result is attempted. Attempts are bounded by twice ``max_sources`` and by
``retrieval.max_batch_urls``, and each may use only its share of the time that remains.
"""

from __future__ import annotations

import dataclasses
import json
import time
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit, urlunsplit

import anyio

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.retrieval.page_reader import PageReading
from grenslan.service.browser_observation import DEFAULT_MAX_CHARS
from grenslan.service.dispatch import Invocation
from grenslan.service.page_text import read_static, share_bytes, static_content
from grenslan.service.web_open import PageSession

Stop = Literal["results", "ceiling", "deadline", "budget", "cancelled"]
SkipReason = Literal["no_url", "duplicate", "unsupported", "network_denied"]

_ANSWERED = frozenset({"completed", "partial"})
# Issues that leave a page readable: a cut text, or a representation that was not produced.
_HARMLESS = frozenset({IssueCode.RESOURCE_LIMIT.value, IssueCode.UNSUPPORTED_CAPABILITY.value})
_NOT_PRODUCED = "the text representation is not produced; the original is returned"


class PageRetriever(Protocol):
    """What search retrieval needs of ``web_open``: its settings, a page session and its network scope."""

    @property
    def settings(self) -> RetrievalSettings: ...

    def open_pages(
        self, invocation: Invocation, *, text_chars: int | None = None, text_by_caller: bool = False
    ) -> AbstractAsyncContextManager[PageSession]: ...

    def denies(self, url: str) -> bool: ...

    def permits(self, invocation: Invocation) -> bool: ...


@dataclass
class Retrieval:
    """The attempts of one call, in order, and why the walk ended short of ``wanted`` readable pages."""

    wanted: int
    items: list[dict[str, Any]] = field(default_factory=list)
    readable_flags: list[bool] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)
    issues: list[Issue] = field(default_factory=list)
    stop: Stop | None = None

    @property
    def readable(self) -> int:
        return sum(self.readable_flags)


def _key(url: str) -> str | None:
    """``url`` without its fragment, with its scheme and host lower-cased; None unless it is http(s)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        return None
    return urlunsplit((scheme, parts.netloc.lower(), parts.path, parts.query, ""))


def _text(item: Mapping[str, Any]) -> str:
    return "".join(entry.get("text", "") for entry in item.get("retrieval", {}).get("content", ()))


def readable(item: Mapping[str, Any], reading: PageReading | None, threshold: int, *, text: bool) -> bool:
    """Whether the attempt ``item`` is a page read (TC-013 Readable).

    ``reading`` is what its HTML showed when it was read from its original; ``text`` says whether text was asked
    for. An error page, a challenge and a failure carry an issue other than a cut or an unproduced representation.
    """
    retrieval = item.get("retrieval")
    if item["status"] not in _ANSWERED or retrieval is None:
        return False
    if any(issue["code"] not in _HARMLESS for issue in item["issues"]):
        return False
    if not text:
        return True
    if reading is not None:
        return len(reading.text) >= threshold or (reading.scripts == 0 and bool(reading.text))
    if retrieval.get("capture", {}).get("method") == "browser":
        # A render ran the page's scripts; a placeholder or a banner it shows is still not the page's text.
        return len(_text(item)) >= threshold
    # A document other than HTML, answered by its original.
    return bool(retrieval.get("artifacts"))


def _too_little_text(item: Mapping[str, Any], reading: PageReading | None, threshold: int) -> int | None:
    """How much text an answered HTML page showed, when too little text is what kept it from being read.

    None when something else did: a failure, an issue other than a cut, or a document that is not HTML.
    """
    if item["status"] not in _ANSWERED or any(issue["code"] not in _HARMLESS for issue in item["issues"]):
        return None
    if reading is not None:
        return len(reading.text)
    if item.get("retrieval", {}).get("capture", {}).get("method") == "browser":
        return len(_text(item))
    return None


async def retrieve_results(
    retriever: PageRetriever,
    invocation: Invocation,
    results: Sequence[Mapping[str, Any]],
    options: Mapping[str, Any],
    *,
    deadline: float,
    download_bytes: int,
    output_bytes: int,
) -> tuple[Retrieval, PageSession]:
    """Attempt ``results`` in order under what remains of the search call's budget.

    ``options`` is the request's ``retrieve`` object. The page session is returned ended but not settled: the
    caller settles it with the items it keeps once its output is fitted.
    """
    settings = retriever.settings
    requested = int(options["max_sources"])
    wanted = min(requested, settings.max_batch_urls)
    run = Retrieval(wanted=wanted)
    if requested > wanted:
        run.issues.append(
            Issue(
                IssueCode.RESOURCE_LIMIT,
                f"max_sources was reduced to the configured maximum of {wanted} (retrieval.max_batch_urls)",
            )
        )
    representation = options.get("representation", "text")
    reads_text = representation == "text"
    cache_only = invocation.arguments.get("freshness") == "cache_only"
    arguments = {
        "representation": representation,
        "freshness": invocation.arguments.get("freshness", "default"),
        "challenges": options.get("challenges", "refuse"),
        "execution": {"max_download_bytes": max(0, download_bytes), "max_output_bytes": output_bytes},
    }
    call = dataclasses.replace(invocation, arguments=arguments, deadline=deadline)
    async with retriever.open_pages(call, text_by_caller=reads_text) as pages:
        stop = invocation.cancellation
        async with anyio.create_task_group() as group:

            async def watch() -> None:
                await stop.wait()
                group.cancel_scope.cancel()

            async def run_walk() -> None:
                try:
                    await _walk(retriever, pages, run, results, settings, reads_text=reads_text, cache_only=cache_only)
                finally:
                    group.cancel_scope.cancel()

            group.start_soon(watch)
            group.start_soon(run_walk)
        if stop.requested():
            run.stop = "cancelled"
    return run, pages


async def _walk(
    retriever: PageRetriever,
    pages: PageSession,
    run: Retrieval,
    results: Sequence[Mapping[str, Any]],
    settings: RetrievalSettings,
    *,
    reads_text: bool,
    cache_only: bool,
) -> None:
    budget = pages.budget
    end = budget.deadline
    ceiling = min(run.wanted * 2, settings.max_batch_urls)
    text_cap = min(DEFAULT_MAX_CHARS, budget.output_bytes)
    attempted: set[str] = set()
    for result in results:
        if run.readable >= run.wanted:
            return
        if len(run.items) >= ceiling:
            run.stop = "ceiling"
            return
        url = result.get("url")
        if not url:
            run.skipped["no_url"] += 1
            continue
        key = _key(str(url))
        if key is None:
            run.skipped["unsupported"] += 1
            continue
        if key in attempted:
            run.skipped["duplicate"] += 1
            continue
        if retriever.denies(str(url)):
            run.skipped["network_denied"] += 1
            continue
        now = time.monotonic()
        if now >= end:
            run.stop = "deadline"
            return
        if budget.remaining_download < 1 and not cache_only:
            # A cache_only walk downloads nothing, so its allowance never ends it.
            run.stop = "budget"
            return
        attempted.add(key)
        # One attempt may use only its share of the time left, so a page that hangs leaves time for the rest.
        budget.deadline = min(end, now + (end - now) / (run.wanted - run.readable))
        # Whether this attempt, not an earlier one, was refused for the download allowance.
        budget.download_refused = False
        try:
            item = await pages.open(len(run.items), str(url))
        finally:
            budget.deadline = end
        item["discovery_source_id"] = result["source_id"]
        reading = await _read_text(pages, item, settings, text_cap) if reads_text else None
        run.items.append(item)
        threshold = settings.auto_render_max_text_chars
        is_readable = readable(item, reading, threshold, text=reads_text)
        run.readable_flags.append(is_readable)
        if not is_readable and reads_text:
            shown = _too_little_text(item, reading, threshold)
            if shown is not None:
                item["issues"].append(
                    Issue(
                        IssueCode.EXTRACTION_FAILED,
                        f"the page showed {shown} characters of text; at least {threshold} are needed to read it",
                    ).to_wire()
                )
        if item["status"] == "failed" and budget.download_refused and not cache_only:
            run.stop = "budget"
            return
    if run.readable < run.wanted:
        # The results ran out, unless the last attempt was cut by its share of the time, or no time is left.
        cut = bool(run.items) and run.items[-1]["status"] == "timed_out"
        run.stop = "deadline" if cut or time.monotonic() >= end else "results"


async def _read_text(
    pages: PageSession, item: dict[str, Any], settings: RetrievalSettings, text_cap: int
) -> PageReading | None:
    """Read a direct page's text from its original into ``content``; what its HTML showed, or None."""
    retrieval = item.get("retrieval")
    if item["status"] not in _ANSWERED or retrieval is None:
        return None
    if retrieval.get("capture", {}).get("method") != "http":
        return None
    reading = await read_static(pages, item, read_bytes=settings.traverse_read_bytes, max_links=0)
    if reading is None:
        if retrieval.get("artifacts"):
            item["issues"].append(Issue(IssueCode.UNSUPPORTED_CAPABILITY, _NOT_PRODUCED).to_wire())
        return None
    if reading.text:
        text = reading.text[:text_cap]
        retrieval["content"] = static_content(text)
        if len(reading.text) > text_cap:
            item["issues"].append(
                Issue(IssueCode.RESOURCE_LIMIT, f"the page's text was cut to {text_cap} characters").to_wire()
            )
        if len(reading.text) > text_cap or reading.cut:
            # Only the beginning of the page is returned: say where it ends, never that it is the whole page.
            retrieval["content"][0]["locator"] = _prefix(len(text))
            retrieval["omitted"] = True
    return reading


_MARGIN = 512
_WHY: Mapping[Stop, tuple[IssueCode, str]] = {
    "results": (IssueCode.RETRIEVAL_FAILED, "the results ran out"),
    "ceiling": (
        IssueCode.RESOURCE_LIMIT,
        "the attempts reached twice max_sources, or retrieval.max_batch_urls if lower",
    ),
    "deadline": (IssueCode.TIMEOUT, "the deadline came first"),
    "budget": (IssueCode.RESOURCE_LIMIT, "the download allowance ran out"),
    "cancelled": (IssueCode.CANCELED, "the search was stopped"),
}


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def mark_relationships(results: Sequence[dict[str, Any]], items: Sequence[Mapping[str, Any]]) -> None:
    """Mark discovery results whose retrieved pages are the same (TC-013 Relationships).

    Results whose originals have the same SHA-256 are ``identical_bytes``; otherwise results whose pages ended at
    the same final URL are ``duplicate_url``. Each names the others in ``related_source_ids``. Only results whose
    item was answered are compared; nothing judges the similarity of different content.
    """
    pages: dict[str, tuple[str | None, str | None]] = {}
    for item in items:
        retrieval = item.get("retrieval")
        if item.get("status") not in _ANSWERED or not isinstance(retrieval, Mapping):
            continue
        digest = next(
            (
                artifact.get("sha256")
                for artifact in retrieval.get("artifacts", ())
                if artifact.get("representation") == "original"
            ),
            None,
        )
        pages[str(item.get("discovery_source_id"))] = (digest, retrieval.get("capture", {}).get("final_url"))
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for source_id, (digest, _) in pages.items():
        if digest is not None:
            groups["identical_bytes", digest].append(source_id)
    same_bytes = {source_id for members in groups.values() if len(members) > 1 for source_id in members}
    for source_id, (_, final_url) in pages.items():
        if final_url is not None and source_id not in same_bytes:
            groups["duplicate_url", final_url].append(source_id)
    marks: dict[str, tuple[str, list[str]]] = {}
    for (relationship, _), members in groups.items():
        if len(members) > 1:
            for source_id in members:
                marks[source_id] = (relationship, [other for other in members if other != source_id])
    for result in results:
        mark = marks.get(result.get("source_id", ""))
        if mark is not None:
            result["relationship"], result["related_source_ids"] = mark


_ANSWERED = frozenset({"completed", "partial"})


def fit(result: dict[str, Any], run: Retrieval, pages: PageSession, limit: int) -> list[Issue]:
    """Put ``run``'s items into ``result`` within ``limit`` bytes (TC-013 Budget and output).

    The pages' text is shared evenly first; then trailing discovery results without an item are omitted; then
    failed attempts, and after them readable ones, are dropped from the end, releasing what they acquired.
    Whatever still does not fit is left to the search's own bound on its results.
    """
    issues: list[Issue] = []
    result["retrieved"] = run.items
    if run.skipped:
        result["retrieval_skipped"] = {reason: count for reason, count in sorted(run.skipped.items()) if count}
    if _size(result) > limit:
        _share_text(result, run.items, limit)
    results = result["results"]
    taken = {item.get("discovery_source_id") for item in run.items}
    omitted = 0
    while _size(result) > limit and results and results[-1]["source_id"] not in taken:
        results.pop()
        omitted += 1
    if omitted:
        result["omitted"] = True
        issues.append(
            Issue(IssueCode.RESOURCE_LIMIT, f"{omitted} result(s) were omitted to stay within the output limit")
        )
    dropped: list[dict[str, Any]] = []
    while _size(result) > limit and run.items:
        failed = [index for index, flag in enumerate(run.readable_flags) if not flag]
        index = failed[-1] if failed else len(run.items) - 1
        dropped.append(run.items.pop(index))
        run.readable_flags.pop(index)
    if dropped:
        pages.release(dropped)
        issues.append(
            Issue(
                IssueCode.RESOURCE_LIMIT,
                f"{len(dropped)} retrieved item(s) were dropped to stay within the output limit",
            )
        )
    if not run.items:
        del result["retrieved"]
    return issues


def _share_text(result: dict[str, Any], items: list[dict[str, Any]], limit: int) -> None:
    """Cut the items' text to even shares of the room the rest of ``result`` leaves."""
    entries = [
        (item, entry)
        for item in items
        for entry in item.get("retrieval", {}).get("content", ())
        if isinstance(entry.get("text"), str)
    ]
    if not entries:
        return
    texts = [entry["text"] for _, entry in entries]
    locators = [entry.get("locator") for _, entry in entries]
    issued = [list(item["issues"]) for item in items]
    budget = limit
    for _ in range(4):
        for _, entry in entries:
            entry["text"] = ""
            entry.pop("locator", None)
        for item, before in zip(items, issued, strict=True):
            item["issues"] = list(before)
        room = budget - _size(result) - _MARGIN
        cut: list[int] = []
        portions = share_bytes(texts, room)
        for (item, entry), text, locator, shown in zip(entries, texts, locators, portions, strict=True):
            entry["text"] = shown
            if len(shown) < len(text):
                entry["locator"] = _prefix(len(shown))
                item.setdefault("retrieval", {})["omitted"] = True
                if id(item) not in cut:
                    cut.append(id(item))
                    item["issues"].append(
                        Issue(
                            IssueCode.RESOURCE_LIMIT, "the page's text was cut to its share of the output limit"
                        ).to_wire()
                    )
            elif locator is not None:
                entry["locator"] = locator
        over = _size(result) - limit
        if over <= 0:
            break
        budget -= over + _MARGIN
    for item in items:
        retrieval = item.get("retrieval", {})
        content = retrieval.get("content")
        if content is not None:
            kept = [entry for entry in content if entry.get("text")]
            if kept:
                retrieval["content"] = kept
            else:
                del retrieval["content"]


def _prefix(end: int) -> dict[str, Any]:
    """The locator of a page's text kept from its start up to ``end``."""
    return {"type": "offset", "character_range": {"start": 0, "end": end}}


def shortfall(run: Retrieval) -> Issue | None:
    """The one issue saying why fewer than ``wanted`` pages were read, or None when enough were."""
    if run.readable >= run.wanted:
        return None
    code, why = _WHY[run.stop or "results"]
    return Issue(code, f"only {run.readable} of {run.wanted} pages could be read: {why}")
