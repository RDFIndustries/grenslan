"""``web_traverse``: bounded, deterministic traversal of a site's next-page and content links (TC-018).

Each page is acquired through a ``web_open`` page session, so it is answered exactly as a ``web_open`` item:
route choice, challenge handling, retries, origin holds, the retrieval cache and network enforcement all apply,
under one call budget. Links are read from the page's markup without running it (``page_reader``); only ``next``
and ``content`` links are followed, documents are listed, and everything else is counted.

Pages are visited by depth, then in order of discovery. A ``next`` link keeps its page's depth, so a chain of
pages is one level; ``max_depth: 0`` visits only the start page. Pages are acquired one at a time.
"""

from __future__ import annotations

import copy
import dataclasses
import heapq
import json
import re
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import anyio

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.network.policy import DestinationDenied, normalize_host
from grenslan.retrieval.page_reader import PageReading
from grenslan.retrieval.robots import RobotsRules
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import cancellation_outcome
from grenslan.service.page_text import read_static, share_bytes, shares, static_content
from grenslan.service.traversal_scope import TraversalScope, visit_key
from grenslan.service.web_open import (
    PageSession,
    WebOpenHandler,
    bound_output,
    explained,
    numbered_issues,
)

# The most unvisited links a result lists; the rest are counted as unvisited_omitted.
UNVISITED_BOUND = 200
# Room kept in the output limit for everything but the pages' text when the text budget is derived from it.
_OUTPUT_MARGIN = 512

Via = Literal["start", "next", "content"]
Reason = Literal["page_limit", "depth_limit", "outside_scope", "robots", "deadline", "budget", "cancelled"]

# Reasons for unvisited links that are the caller's own bounds, not a shortfall (TC-018 Status).
_CALLER_BOUNDS: frozenset[str] = frozenset({"page_limit", "depth_limit", "outside_scope"})
_ANSWERED = frozenset({"completed", "partial"})


@dataclass(order=True, slots=True)
class _Entry:
    depth: int
    sequence: int
    url: str = field(compare=False)
    via: Via = field(compare=False)
    from_item: int | None = field(compare=False)


_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")


def _is_domain(entry: str) -> bool:
    """Whether an ``include_domains`` entry is a host name, in any script: no scheme, path, port or wildcard."""
    try:
        host = normalize_host(entry.strip())
    except DestinationDenied:
        return False
    return _DOMAIN.fullmatch(host) is not None


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _issue(code: IssueCode, message: str, *, retryable: bool = False) -> dict[str, Any]:
    return Issue(code, message, retryable=retryable).to_wire()


class WebTraverseHandler:
    """``web_traverse`` over ``web_open``'s page sessions (TC-018)."""

    tool = "web_traverse"

    def __init__(self, web_open: WebOpenHandler) -> None:
        self._web_open = web_open

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        settings = self._web_open.settings
        issues: list[Issue] = []
        if int(arguments.get("max_pages", 1)) > settings.max_traverse_pages:
            issues.append(
                Issue(
                    IssueCode.INVALID_REQUEST,
                    f"/max_pages: at most {settings.max_traverse_pages} pages may be visited in one call "
                    "(retrieval.max_traverse_pages)",
                )
            )
        for index, entry in enumerate(arguments.get("include_domains", ())):
            if not _is_domain(str(entry)):
                issues.append(
                    Issue(
                        IssueCode.INVALID_REQUEST,
                        f"/include_domains/{index}: {entry!r} is not a host name (no scheme, path, port or wildcard)",
                    )
                )
        if int(arguments.get("max_depth", 0)) > settings.max_traverse_depth:
            issues.append(
                Issue(
                    IssueCode.INVALID_REQUEST,
                    f"/max_depth: at most {settings.max_traverse_depth} levels may be followed in one call "
                    "(retrieval.max_traverse_depth)",
                )
            )
        return issues

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        if not self._web_open.receives(invocation):
            return ToolOutcome(Status.FAILED, issues=[self._web_open.refusal])
        arguments = dict(invocation.arguments)
        representation = arguments.setdefault("representation", "text")
        reads_text = representation == "text"
        call = dataclasses.replace(invocation, arguments=arguments)
        settings = self._web_open.settings
        run = _Traversal(call, settings.traverse_text_chars if reads_text else None)
        async with self._web_open.open_pages(
            call, text_chars=settings.traverse_text_chars if reads_text else None, text_by_caller=reads_text
        ) as pages:
            try:
                await run.walk(pages, self._web_open)
            except BaseException:
                # No answer is built, so nothing the walk acquired could ever be fetched.
                pages.release(run.items)
                raise
        outcome: ToolOutcome | None = None
        try:
            outcome = run.outcome(pages)
        except BaseException:
            pages.release(run.items)
            raise
        finally:
            pages.settle(run.raw if outcome is not None and outcome.result is not None else None)
        return outcome


class _Traversal:
    """One call's traversal state: the frontier, what was seen, and what each page answered."""

    def __init__(self, invocation: Invocation, text_chars: int | None) -> None:
        arguments = invocation.arguments
        self.invocation = invocation
        self.start_url = str(arguments["url"])
        self.max_depth = int(arguments["max_depth"])
        self.max_pages = int(arguments["max_pages"])
        self.text_chars = text_chars
        self.scope = TraversalScope(self.start_url, list(arguments.get("include_domains", ())))
        self.frontier: list[_Entry] = []
        self.sequence = 0
        # Keys of every followable link already queued or reported, and of every page already acquired.
        self.seen: set[str] = set()
        self.fetched: set[str] = set()
        self.document_keys: set[str] = set()
        self.items: list[dict[str, Any]] = []
        # Each item as the page session answered it, before traversal shaped it, for the retrieval cache.
        self.raw: list[dict[str, Any]] = []
        self.documents: list[dict[str, Any]] = []
        self.unvisited: list[dict[str, Any]] = []
        self.skipped: Counter[str] = Counter()
        self.stopped_for: Reason | None = None
        # Every unvisited link by reason, listed or not: status, issues and coverage are decided from these.
        self.reasons: Counter[str] = Counter()
        self.start_left_scope = False
        self.current: _Entry | None = None

    # Walking

    def _push(self, url: str, depth: int, via: Via, from_item: int | None) -> None:
        heapq.heappush(self.frontier, _Entry(depth, self.sequence, url, via, from_item))
        self.sequence += 1

    def _unvisit(self, entry: _Entry | tuple[str, int, Via, int | None], reason: Reason) -> None:
        if isinstance(entry, _Entry):
            url, depth, via, from_item = entry.url, entry.depth, entry.via, entry.from_item
        else:
            url, depth, via, from_item = entry
        if via == "start":
            # A start page that was never answered has no item; the call's status and issues say why.
            return
        self.reasons[reason] += 1
        if reason in ("page_limit", "depth_limit", "outside_scope", "robots"):
            self.skipped[reason] += 1
        if len(self.unvisited) >= UNVISITED_BOUND:
            self.skipped["unvisited_omitted"] += 1
            return
        self.unvisited.append({"url": url, "depth": depth, "via": via, "from_item": from_item or 0, "reason": reason})

    async def walk(self, pages: PageSession, web_open: WebOpenHandler) -> None:
        settings = web_open.settings
        robots = RobotsRules(pages.fetch_plain) if settings.robots == "respect" else None
        start_key = visit_key(self.start_url)
        if start_key is not None:
            self.seen.add(start_key)
        self._push(self.start_url, 0, "start", None)
        stop = self.invocation.cancellation

        async with anyio.create_task_group() as group:

            async def watch() -> None:
                await stop.wait()
                group.cancel_scope.cancel()

            async def run() -> None:
                try:
                    await self._loop(
                        pages,
                        robots,
                        settings.traverse_read_bytes,
                        settings.max_traverse_links_per_page,
                        settings.max_traverse_documents,
                    )
                finally:
                    group.cancel_scope.cancel()

            group.start_soon(watch)
            group.start_soon(run)
        if stop.requested():
            self.stopped_for = "cancelled"
            if self.current is not None:
                self._unvisit(self.current, "cancelled")
                self.current = None
            self._drain("cancelled")

    def _drain(self, reason: Reason) -> None:
        while self.frontier:
            self._unvisit(heapq.heappop(self.frontier), reason)

    async def _loop(
        self, pages: PageSession, robots: RobotsRules | None, read_bytes: int, max_links: int, max_documents: int
    ) -> None:
        budget = pages.budget
        while self.frontier:
            if time.monotonic() >= budget.deadline:
                self.stopped_for = "deadline"
                self._drain("deadline")
                return
            if budget.remaining_download < 1:
                self.stopped_for = "budget"
                self._drain("budget")
                return
            entry = heapq.heappop(self.frontier)
            key = visit_key(entry.url)
            if key is None or key in self.fetched:
                self.skipped["duplicate"] += 1
                continue
            if len(self.items) >= self.max_pages:
                self._unvisit(entry, "page_limit")
                continue
            if robots is not None and entry.via != "start":
                self.current = entry
                allowed = await robots.allows(entry.url)
                self.current = None
                if not allowed:
                    self._unvisit(entry, "robots")
                    continue
            index = len(self.items)
            self.current = entry
            answer = await pages.open(index, entry.url)
            self.current = None
            self.fetched.add(key)
            self.raw.append(copy.deepcopy(answer))
            item = answer
            item["depth"] = entry.depth
            item["via"] = entry.via
            if entry.from_item is not None:
                item["from_item"] = entry.from_item
            self.items.append(item)
            await self._read(pages, entry, index, item, read_bytes, max_links, max_documents)
            if item["status"] not in _ANSWERED and any(
                issue["code"] == IssueCode.RESOURCE_LIMIT.value and not issue.get("retryable")
                for issue in item["issues"]
            ):
                # The call's allowance or storage is spent, so later pages would fail the same way. A transient
                # limit, such as every browser session being in use, is retryable and ends nothing.
                self.stopped_for = "budget"
                self._drain("budget")
                return

    async def _read(
        self,
        pages: PageSession,
        entry: _Entry,
        index: int,
        item: dict[str, Any],
        read_bytes: int,
        max_links: int,
        max_documents: int,
    ) -> None:
        retrieval = item.get("retrieval")
        if item["status"] not in _ANSWERED or retrieval is None:
            return
        capture = retrieval.get("capture", {})
        final_url = str(capture.get("final_url") or entry.url)
        final_key = visit_key(final_url)
        if final_key is not None:
            self.fetched.add(final_key)
            self.seen.add(final_key)
        follow = True
        if entry.via == "start":
            if not self.scope.admit_start_redirect(final_url):
                self.start_left_scope = True
                follow = False
        elif not self.scope.contains(final_url):
            item["issues"].append(
                _issue(
                    IssueCode.UNSUPPORTED_CAPABILITY,
                    "the page was redirected outside the traversal's hosts; its links were not followed",
                )
            )
            follow = False
        reading = await read_static(pages, item, read_bytes=read_bytes, max_links=max_links)
        if reading is None:
            return
        if reading.canonical is not None and self.scope.contains(reading.canonical):
            canonical = visit_key(reading.canonical)
            if canonical is not None:
                self.fetched.add(canonical)
                self.seen.add(canonical)
        if self.text_chars is not None and capture.get("method") == "http" and reading.text:
            retrieval["content"] = static_content(reading.text)
        self.skipped["unsupported_scheme"] += reading.unsupported
        if reading.links_omitted:
            self.skipped["links_omitted"] += reading.links_omitted
            item["issues"].append(
                _issue(
                    IssueCode.RESOURCE_LIMIT,
                    f"{reading.links_omitted} of the page's links were not read "
                    "(retrieval.max_traverse_links_per_page)",
                )
            )
        if reading.cut:
            item["issues"].append(
                _issue(
                    IssueCode.RESOURCE_LIMIT,
                    f"only the first {read_bytes} bytes of the page were read for its text and links "
                    "(retrieval.traverse_read_bytes)",
                )
            )
        if follow:
            self._discover(reading, entry, index, max_documents)

    def _discover(self, reading: PageReading, entry: _Entry, index: int, max_documents: int) -> None:
        # The page's next link is taken first: a pager often points at a page the body also links to, and that
        # page is still the next in the chain, at this page's depth.
        ordered = sorted(reading.links, key=lambda link: link.label != "next")
        for link in ordered:
            key = visit_key(link.url)
            if key is None:
                self.skipped["unsupported_scheme"] += 1
                continue
            if link.label == "document":
                if key in self.document_keys:
                    continue
                self.document_keys.add(key)
                if len(self.documents) >= max_documents:
                    self.skipped["documents_omitted"] += 1
                    continue
                document: dict[str, Any] = {"url": link.url, "from_item": index}
                if link.anchor_text:
                    document["anchor_text"] = link.anchor_text
                self.documents.append(document)
                continue
            if link.label in ("sponsored", "clutter"):
                self.skipped[link.label] += 1
                continue
            if key in self.seen or key in self.fetched:
                self.skipped["duplicate"] += 1
                continue
            self.seen.add(key)
            via: Via = "next" if link.label == "next" else "content"
            depth = entry.depth if via == "next" else entry.depth + 1
            if not self.scope.contains(link.url):
                self._unvisit((link.url, depth, via, index), "outside_scope")
            elif self.max_depth == 0 or depth > self.max_depth:
                self._unvisit((link.url, depth, via, index), "depth_limit")
            else:
                self._push(link.url, depth, via, index)

    # Answering

    def _share_text(self, output_bytes: int) -> None:
        if self.text_chars is None:
            return
        entries = [
            entry
            for item in self.items
            for entry in item.get("retrieval", {}).get("content", ())
            if isinstance(entry.get("text"), str)
        ]
        texts = [entry["text"] for entry in entries]
        for entry in entries:
            entry["text"] = ""
        self._trim_lists(output_bytes - _OUTPUT_MARGIN)
        room = max(0, output_bytes - _size(self._result()) - _OUTPUT_MARGIN)
        # The traversal's text budget is in characters; the room the output leaves is in bytes. Each is shared in
        # its own unit, the characters first.
        by_chars = [
            text[:share] for text, share in zip(texts, shares([len(t) for t in texts], self.text_chars), strict=True)
        ]
        for entry, text, shown in zip(entries, texts, share_bytes(by_chars, room), strict=True):
            entry["text"] = shown
            if len(shown) < len(text):
                entry["locator"] = {"type": "offset", "character_range": {"start": 0, "end": len(shown)}}
                entry["cut"] = True
        for item in self.items:
            retrieval = item.get("retrieval", {})
            content = retrieval.get("content")
            if not content:
                continue
            if any(entry.pop("cut", False) for entry in content):
                item["issues"].append(
                    _issue(
                        IssueCode.RESOURCE_LIMIT,
                        "the page's text was cut to its share of the traversal's text budget "
                        "(retrieval.traverse_text_chars)",
                    )
                )
            kept = [entry for entry in content if entry.get("text")]
            if kept:
                retrieval["content"] = kept
            else:
                del retrieval["content"]

    def _trim_lists(self, limit: int) -> None:
        """Drop listed links from the end, unvisited first and then documents, until the result without its
        text fits ``limit`` bytes; each dropped entry is counted as omitted."""
        over = _size(self._result()) - limit
        while over > 0 and (self.unvisited or self.documents):
            if self.unvisited:
                over -= _size(self.unvisited.pop()) + 1
                self.skipped["unvisited_omitted"] += 1
            else:
                over -= _size(self.documents.pop()) + 1
                self.skipped["documents_omitted"] += 1
            if over <= 0:
                # The omitted counts add a few bytes of their own.
                over = _size(self._result()) - limit

    def _result(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "visited_count": len(self.items),
            "coverage": self._coverage(),
            "documents": self.documents,
            "unvisited": self.unvisited,
            "skipped": {name: count for name, count in sorted(self.skipped.items()) if count},
        }

    def _coverage(self) -> dict[str, Any]:
        reasons = {reason for reason, count in self.reasons.items() if count}
        if self.skipped.get("unvisited_omitted") or self.skipped.get("links_omitted"):
            reasons.add("omitted")
        start_unread = bool(self.items) and self.items[0]["status"] not in _ANSWERED
        complete = not reasons and not self.start_left_scope and not start_unread and bool(self.items)
        if self.start_left_scope:
            description = (
                "The starting page was redirected outside the traversal's hosts, so none of its links were followed."
            )
        elif start_unread:
            description = "The starting page could not be acquired, so none of its links were read."
        elif "cancelled" in reasons:
            description = "The traversal was cancelled before it visited every link."
        elif "deadline" in reasons:
            description = "The traversal reached its deadline before it visited every link."
        elif "budget" in reasons:
            description = (
                "The traversal's download allowance or another resource limit ran out before it visited every link."
            )
        elif "robots" in reasons:
            description = "Some links were not visited because robots.txt disallows them."
        elif "page_limit" in reasons:
            description = "The traversal stopped at max_pages; the links it did not visit are listed."
        elif "depth_limit" in reasons:
            description = "Links deeper than max_depth were not followed; they are listed."
        elif "outside_scope" in reasons:
            description = "Every link within the traversal's hosts was visited; links to other hosts are listed."
        elif reasons:
            description = "Some links could not be read because of the traversal's read limits."
        else:
            description = "Every followable link within the traversal's hosts was visited."
        return {"complete": complete, "description": description}

    def _shortfall_issues(self) -> list[Issue]:
        counts = self.reasons
        issues: list[Issue] = []
        if counts["deadline"]:
            issues.append(
                Issue(
                    IssueCode.TIMEOUT,
                    f"the traversal's deadline passed before {counts['deadline']} links were visited",
                    retryable=True,
                )
            )
        if counts["budget"]:
            issues.append(
                Issue(
                    IssueCode.RESOURCE_LIMIT,
                    f"the download allowance or another resource limit ran out before {counts['budget']} links were "
                    "visited",
                    retryable=False,
                )
            )
        if counts["robots"]:
            issues.append(
                Issue(
                    IssueCode.ACCESS_RESTRICTED,
                    f"{counts['robots']} links were not visited because robots.txt disallows them",
                    retryable=False,
                )
            )
        return issues

    def outcome(self, pages: PageSession) -> ToolOutcome:
        output_bytes = pages.budget.output_bytes
        for item in self.items:
            explained(item)
        self._share_text(output_bytes)
        result = self._result()
        stopped: Status | None = None
        stop_issue: Issue | None = None
        reason = self.invocation.cancellation.reason
        if self.stopped_for == "cancelled" and reason is not None:
            stopped, stop_issue = cancellation_outcome(reason)
        if not bound_output(result, output_bytes):
            return pages.unfit(result, output_bytes, stopped, stop_issue)
        result["coverage"] = self._coverage()
        issues = [issue for index, item in enumerate(self.items) for issue in numbered_issues(item, index)]
        issues.extend(self._shortfall_issues())
        if stopped is not None and stop_issue is not None:
            return ToolOutcome(stopped, result=result, issues=[*issues, stop_issue])
        if not self.items or self.items[0]["status"] not in _ANSWERED:
            if not issues:
                issues.append(Issue(IssueCode.RETRIEVAL_FAILED, "the starting page could not be acquired"))
            return ToolOutcome(Status.FAILED, result=result, issues=issues)
        shortfall = any(count and reason not in _CALLER_BOUNDS for reason, count in self.reasons.items())
        if shortfall or any(item["status"] != "completed" for item in self.items):
            return ToolOutcome(Status.PARTIAL, result=result, issues=issues)
        return ToolOutcome(Status.COMPLETED, result=result, issues=issues)
