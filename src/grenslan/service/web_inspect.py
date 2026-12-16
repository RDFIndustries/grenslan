"""``web_read``, ``web_find`` and ``web_links``: bounded inspection of content already captured (TC-017, TC-051).

Each tool names an artifact the caller may access, an original or a
representation derived from it, and is answered from the original's stored
representations, derived on first use and reused after (``Derivations``).
Nothing is ever acquired again: an unknown, another caller's or a released
artifact is not found, and an expired or damaged one is answered as it ended.
A context that may not fetch artifacts could never resolve the URIs these tools
take, so it is refused before anything is read.

Every page carries the capture that observed the original. Output is bounded by
the lower of the caller's ``execution.max_output_bytes`` and the operator's
output limits. When only the caller's limit shortens a page, that is the
caller's bound, like ``max_chars``; when the operator's does, the page is
``partial`` and says so. A page that leaves material out returns a continuation
token, scoped to the caller, the tool, the request, the representation and the
position (``continuations``).
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.extraction.provider import MAX_QUERY_CHARS
from grenslan.extraction.replies import DocLink
from grenslan.extraction.representation import TRUNCATED, Scope, SelectionError
from grenslan.network.policy import DestinationDenied, normalize_host
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.page_reader import as_uri
from grenslan.search.cursors import owner_of
from grenslan.service.artifacts import ArtifactStore, artifact_id_from_uri
from grenslan.service.continuations import ContinuationState, ContinuationStore, fingerprint
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.representations import Derivations, Derived

__all__ = [
    "DEFAULT_CONTEXT_CHARS",
    "DEFAULT_MAX_MATCHES",
    "DEFAULT_READ_CHARS",
    "MAX_CONTEXT_CHARS",
    "Inspection",
    "Opened",
    "WebFindHandler",
    "WebLinksHandler",
    "WebReadHandler",
    "coverage_wire",
    "inspection_note",
    "locator_wire",
    "resolve_link",
]

DEFAULT_READ_CHARS = 20_000
"""Characters ``web_read`` returns when the caller names no ``max_chars``."""
DEFAULT_MAX_MATCHES = 20
"""Matches ``web_find`` returns when the caller names no ``max_matches``; never more than ``max_items``."""
DEFAULT_MAX_LINKS = 100
"""Links ``web_links`` returns when the caller names no ``max_results``; never more than ``max_items``."""
DEFAULT_CONTEXT_CHARS = 100
MAX_CONTEXT_CHARS = 1_000
"""The most surrounding text ``web_find`` returns on each side of a match."""

_NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no artifact with this URI is available to this context", retryable=False)
_NOT_RECEIVED = Issue(
    IssueCode.ACCESS_RESTRICTED,
    "this context may not fetch artifacts (artifact_get), so it cannot read captured content; nothing was read",
    retryable=False,
)
_TOKEN_REFUSED = Issue(
    IssueCode.INVALID_REQUEST, "the continuation is unknown, expired or does not match this request", retryable=False
)
_NOTHING_FITS = Issue(
    IssueCode.RESOURCE_LIMIT, "the output limit is too small for any of the content; raise it", retryable=False
)
_TRUNCATED = Issue(IssueCode.RESOURCE_LIMIT, TRUNCATED + " The original remains available.", retryable=False)
_TOKEN_SIZE = "cnt_" + "x" * 32
"""A stand-in as long as a real token, for sizing a page before its token is issued."""


def _failed(issue: Issue) -> ToolOutcome:
    return ToolOutcome(Status.FAILED, issues=(issue,))


def _size(result: Mapping[str, Any]) -> int:
    return len(json.dumps(result, ensure_ascii=False).encode("utf-8"))


def locator_wire(locator: pc.Locator) -> dict[str, Any]:
    """The public ``Locator`` for a provider-contract locator."""
    wire: dict[str, Any] = {}
    for item in dataclasses.fields(locator):
        value = getattr(locator, item.name)
        if value is None:
            continue
        if isinstance(value, pc.Range):
            value = {"start": value.start, "end": value.end}
        elif dataclasses.is_dataclass(value):
            value = dataclasses.asdict(value)  # type: ignore[arg-type]
        wire[item.name] = value
    return wire


def coverage_wire(coverage: pc.Coverage) -> dict[str, Any]:
    wire: dict[str, Any] = {
        "complete": coverage.complete,
        "inspected": [locator_wire(item) for item in coverage.inspected],
        "omitted": [locator_wire(item) for item in coverage.omitted],
    }
    if coverage.description is not None:
        wire["description"] = coverage.description
    return wire


def fitted(build: Callable[[int], dict[str, Any]], wanted: int, limit: int) -> tuple[dict[str, Any], int] | None:
    """The result ``build`` makes for the largest count up to ``wanted`` that fits ``limit`` bytes, and that count.

    The count shrinks in proportion to the overrun until a result fits, then a binary search between that count and
    the smallest one known not to fit finds the largest that does. None when not even a count of one fits.
    """
    count = wanted
    too_large: int | None = None
    while True:
        result = build(count)
        size = _size(result)
        if size <= limit:
            break
        too_large = count
        if count <= 1:
            return None
        count = max(1, min(count - 1, count * limit * 9 // (size * 10)))
    best = (result, count)
    low, high = count, too_large
    while high is not None and high - low > 1:
        middle = (low + high) // 2
        candidate = build(middle)
        if _size(candidate) <= limit:
            best, low = (candidate, middle), middle
        else:
            high = middle
    return best


@dataclass(frozen=True, slots=True)
class Opened:
    """What a call inspects: the original's representations, the token it continues and its bounds."""

    derived: Derived
    original_id: str
    state: ContinuationState | None
    limit: int
    """The call's output limit in bytes."""
    caller_bound: bool
    """Whether the caller's own ``execution.max_output_bytes`` is what sets ``limit``."""
    max_items: int
    """The content instance's item limit, which bounds matches and links."""

    def start(self, default: int) -> int:
        return default if self.state is None else self.state.position

    def chain_start(self, default: int) -> int:
        return default if self.state is None else self.state.chain_start


class Inspection:
    """What the three tools share: access, derivation, continuation and output bounds."""

    def __init__(
        self,
        store: ArtifactStore,
        derivations: Derivations,
        continuations: ContinuationStore,
        providers: ProviderSet,
        limits: Mapping[str, Any],
    ) -> None:
        """``limits`` is the operator's global provider limits."""
        self.store = store
        self._derivations = derivations
        self._continuations = continuations
        self._providers = providers
        self._max_output_bytes = int(limits["max_output_bytes"])
        self._timeout_seconds = int(limits["timeout_ms"]) / 1000

    def _timeout(self, invocation: Invocation) -> float:
        if invocation.deadline is None:
            return self._timeout_seconds
        return max(0.0, invocation.deadline - time.monotonic())

    async def open(self, invocation: Invocation) -> Opened | ToolOutcome:
        context = invocation.context
        arguments = invocation.arguments
        if not self.store.fetchable(context):
            return _failed(_NOT_RECEIVED)
        artifact_id = artifact_id_from_uri(arguments["resource_uri"])
        if artifact_id is None:
            return _failed(_NOT_FOUND)
        state: ContinuationState | None = None
        token = arguments.get("continuation")
        if token is not None:
            state = self._continuations.resolve(token, owner_of(context), invocation.tool, fingerprint(arguments))
            # A token belongs to one original and to the structured record it paged through; once that record has
            # ended, the token is refused before a new one is derived.
            if (
                state is None
                or state.original_id != self.store.original_of(context, artifact_id)
                or state.original_id != self.store.original_of(context, state.structured_id)
            ):
                return _failed(_TOKEN_REFUSED)
        derived = await self._derivations.representation(invocation, artifact_id, timeout=self._timeout(invocation))
        if isinstance(derived, Issue):
            return _failed(derived)
        if state is not None and state.structured_id != derived.structured["artifact_id"]:
            return _failed(_TOKEN_REFUSED)
        original_id = str(derived.structured["parent_artifact_ids"][0])
        instance = self._providers.limits(str(derived.structured["processing"]["provider"]))
        operator = min(self._max_output_bytes, int(instance["max_output_bytes"]))
        requested = arguments.get("execution", {}).get("max_output_bytes")
        limit = operator if requested is None else min(int(requested), operator)
        return Opened(
            derived,
            original_id,
            state,
            limit,
            caller_bound=requested is not None and int(requested) < operator,
            max_items=int(instance["max_items"]),
        )

    def token(self, invocation: Invocation, opened: Opened, position: int, chain_start: int) -> str:
        return self._continuations.issue(
            ContinuationState(
                owner=owner_of(invocation.context),
                tool=invocation.tool,
                fingerprint=fingerprint(invocation.arguments),
                original_id=opened.original_id,
                structured_id=str(opened.derived.structured["artifact_id"]),
                position=position,
                chain_start=chain_start,
            )
        )


def _selection(arguments: Mapping[str, Any]) -> pc.Selection | None:
    selected = {name: arguments[name] for name in ("section", "heading") if name in arguments}
    if "character_range" in arguments:
        found = arguments["character_range"]
        selected["character_range"] = pc.Range(int(found["start"]), int(found["end"]))
    return pc.Selection(**selected) if selected else None


def _lowered(name: str, count: int, limit: int) -> Issue:
    return Issue(
        IssueCode.RESOURCE_LIMIT,
        f"{name} was lowered to {count} to fit the output limit of {limit} bytes",
        retryable=False,
    )


def _capped(name: str, value: int, bound: str) -> Issue:
    return Issue(IssueCode.RESOURCE_LIMIT, f"{name} was lowered to {value}, {bound}", retryable=False)


def _offset(start: int, end: int) -> dict[str, Any]:
    return {"type": "offset", "character_range": {"start": start, "end": end}}


class WebReadHandler:
    """``web_read``: the text of a selection of a capture, in bounded pages."""

    def __init__(self, inspection: Inspection) -> None:
        self.inspection = inspection

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        opened = await self.inspection.open(invocation)
        if isinstance(opened, ToolOutcome):
            return opened
        arguments = invocation.arguments
        derived = opened.derived
        representation = derived.representation
        try:
            selected = representation.select(_selection(arguments))
        except SelectionError as error:
            return _failed(Issue(IssueCode.INVALID_REQUEST, str(error), retryable=False))
        scope: Scope = dataclasses.replace(selected, start=max(selected.start, opened.start(selected.start)))
        processing = derived.text["processing"]

        def build(count: int) -> dict[str, Any]:
            pieces, following = representation.read(scope, count)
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
            result: dict[str, Any] = {"capture": derived.capture, "content": content}
            if following is not None:
                result["omitted"] = True
                result["continuation"] = _TOKEN_SIZE
                result["_following"] = following
            return result

        wanted = int(arguments.get("max_chars", DEFAULT_READ_CHARS))
        # More than the scope holds reads the same as all of it, and keeps the fitting below small.
        wanted = max(1, min(wanted, scope.end - scope.start))
        answer = fitted(build, wanted, opened.limit)
        if answer is None:
            return _failed(_NOTHING_FITS)
        result, count = answer
        issues: list[Issue] = []
        following = result.pop("_following", None)
        if following is not None:
            result["continuation"] = self.inspection.token(
                invocation, opened, following, opened.chain_start(selected.start)
            )
        if count < wanted and not opened.caller_bound:
            issues.append(_lowered("max_chars", count, opened.limit))
        if derived.document.truncated:
            issues.append(_TRUNCATED)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


class WebFindHandler:
    """``web_find``: literal matches in a capture's text, with the coverage of the whole search."""

    def __init__(self, inspection: Inspection) -> None:
        self.inspection = inspection

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        if len(arguments.get("query", "")) > MAX_QUERY_CHARS:
            message = f"the query must be at most {MAX_QUERY_CHARS} characters"
            return (Issue(IssueCode.INVALID_REQUEST, message, retryable=False),)
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        if arguments.get("match_mode", "literal") != "literal":
            message = "regular expressions are not supported; find matches literal text only"
            return _failed(Issue(IssueCode.UNSUPPORTED_CAPABILITY, message, retryable=False))
        opened = await self.inspection.open(invocation)
        if isinstance(opened, ToolOutcome):
            return opened
        derived = opened.derived
        representation = derived.representation
        whole = representation.select(None)
        scope: Scope = dataclasses.replace(whole, start=opened.start(whole.start))
        chain_start = opened.chain_start(whole.start)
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
        truncated = derived.document.truncated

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
                matches.append(match)
            end = whole.end if following is None else following
            whole_chain = chain_start == whole.start and following is None
            coverage: dict[str, Any] = {
                "complete": following is None and not truncated,
                "inspected": [locator_wire(whole.locator) if whole_chain else _offset(chain_start, end)],
                "omitted": [] if following is None else [_offset(following, whole.end)],
            }
            if truncated:
                coverage["description"] = TRUNCATED
            result: dict[str, Any] = {"capture": derived.capture, "matches": matches, "coverage": coverage}
            if following is not None:
                result["omitted"] = True
                result["continuation"] = _TOKEN_SIZE
                result["_following"] = following
            return result

        answer = fitted(build, wanted, opened.limit)
        if answer is None:
            return _failed(_NOTHING_FITS)
        result, count = answer
        following = result.pop("_following", None)
        if following is not None:
            result["continuation"] = self.inspection.token(invocation, opened, following, chain_start)
        if count < wanted and not opened.caller_bound:
            issues.append(_lowered("max_matches", count, opened.limit))
        if truncated:
            issues.append(_TRUNCATED)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


Relation = Literal["internal", "external", "unknown"]
_UNSAFE = re.compile(r"[\x00-\x20\x7f]")
_HOST = re.compile(r"[a-z0-9._-]+|[0-9a-f:.]+")
_LISTING = Issue(
    IssueCode.RESOURCE_LIMIT,
    "the content has more links than the processing item limit; the rest are not listed",
    retryable=False,
)


def _host(url: str) -> str | None:
    """The normalized host of an absolute HTTP(S) URL; None when it has none or it is not a valid host."""
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        parts.port  # noqa: B018 - a port that does not parse makes the URL unusable
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not hostname:
        return None
    try:
        host = normalize_host(hostname)
    except DestinationDenied:
        return None
    return host if _HOST.fullmatch(host) else None


def resolve_link(final_url: str, written: str) -> tuple[str | None, Relation]:
    """A link as written, resolved against the URL the page was served from, and whether it stays on that host.

    The resolved URL is given only for an absolute ``http`` or ``https`` URL with a valid host, which is put in its
    ASCII form. A page's ``<base>`` element and its declared canonical URL are not used.
    """
    try:
        joined = urljoin(final_url, written.strip())
    except ValueError:
        return None, "unknown"
    if _UNSAFE.search(joined):
        return None, "unknown"
    host = _host(joined)
    if host is None:
        return None, "unknown"
    parts = urlsplit(joined)
    hostname = parts.hostname or ""
    if not hostname.isascii():
        userinfo, _, _ = parts.netloc.rpartition("@")
        port = f":{parts.port}" if parts.port is not None else ""
        netloc = (userinfo + "@" if userinfo else "") + host + port
        joined = urlunsplit(parts._replace(netloc=netloc))
    # Characters a URI cannot hold are percent-encoded as a browser sends them; what still is not a URI is not given.
    encoded = as_uri(joined)
    if encoded is None:
        return None, "unknown"
    page = _host(final_url)
    return encoded, "internal" if page is not None and page == host else "external"


def _extension(url: str) -> str:
    return PurePosixPath(urlsplit(url).path).suffix.lower().lstrip(".")


class WebLinksHandler:
    """``web_links``: the links in a capture, as written and resolved, filtered and in bounded pages."""

    def __init__(self, inspection: Inspection) -> None:
        self.inspection = inspection

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    def _matching(self, links: Sequence[DocLink], final_url: str, arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
        relation = arguments.get("relation", "all")
        domains: list[str] = []
        for name in arguments.get("domains", ()):
            try:
                domains.append(normalize_host(name))
            except DestinationDenied:
                continue
        wants_domains = "domains" in arguments
        file_types = {name.lower().lstrip(".") for name in arguments.get("file_types", ())}
        anchor = arguments.get("anchor_text")
        kept: list[dict[str, Any]] = []
        for link in links:
            resolved, found = resolve_link(final_url, link.url)
            if relation != "all" and found != relation:
                continue
            if wants_domains:
                host = _host(resolved) if resolved is not None else None
                if host is None or not any(host == domain or host.endswith("." + domain) for domain in domains):
                    continue
            if file_types and (resolved is None or _extension(resolved) not in file_types):
                continue
            if anchor is not None and anchor.casefold() not in link.text.casefold():
                continue
            entry: dict[str, Any] = {"original_url": link.url}
            if resolved is not None:
                entry["resolved_url"] = resolved
            if link.text:
                entry["anchor_text"] = link.text
            entry["relation"] = found
            entry["block"] = link.block - 1
            kept.append(entry)
        return kept

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        opened = await self.inspection.open(invocation)
        if isinstance(opened, ToolOutcome):
            return opened
        arguments = invocation.arguments
        derived = opened.derived
        representation = derived.representation
        final_url = str(derived.capture.get("final_url") or derived.capture.get("requested_url") or "")
        matching = self._matching(derived.document.links, final_url, arguments)
        for entry in matching:
            entry["locator"] = locator_wire(representation.locator(entry.pop("block")))
        start = opened.start(0)
        issues: list[Issue] = []
        wanted = int(arguments.get("max_results", DEFAULT_MAX_LINKS))
        if wanted > opened.max_items:
            wanted = opened.max_items
            issues.append(_capped("max_results", wanted, "the processing item limit"))

        def build(count: int) -> dict[str, Any]:
            page = matching[start : start + count]
            result: dict[str, Any] = {"capture": derived.capture, "links": page}
            if start + count < len(matching):
                result["omitted"] = True
                result["continuation"] = _TOKEN_SIZE
            return result

        answer = fitted(build, wanted, opened.limit)
        if answer is None:
            return _failed(_NOTHING_FITS)
        result, count = answer
        if "continuation" in result:
            result["continuation"] = self.inspection.token(invocation, opened, start + count, 0)
        if count < wanted and not opened.caller_bound and start + count < len(matching):
            issues.append(_lowered("max_results", count, opened.limit))
        if derived.document.listing_truncated:
            issues.append(_LISTING)
        return ToolOutcome(Status.PARTIAL if issues else Status.COMPLETED, result=result, issues=issues)


_NOTES = {
    "web_read": (
        f"reads captures in the native text formats only; returns {DEFAULT_READ_CHARS} characters unless max_chars is"
        " given"
    ),
    "web_find": (
        f"matches literal text only (regular expressions are not supported), case-insensitive unless case_sensitive"
        f" is true; returns {DEFAULT_MAX_MATCHES} matches unless max_matches is given, never more than the processing"
        f" item limit; at most {MAX_CONTEXT_CHARS} characters of context on each side"
    ),
    "web_links": (
        "for HTML, lists the links in the main content only; navigation and boilerplate links are left out;"
        f" returns {DEFAULT_MAX_LINKS} links unless max_results is given, never more than the processing item limit;"
        " a listed link grants no retrieval authority"
    ),
}
_COMMON_NOTE = (
    "; reads only content already captured, never acquiring it again; needs artifact_get, since it takes artifact"
    " URIs; continuation tokens expire with the cursor lifetime or the representation they page through"
)


def inspection_note(tool: str) -> Callable[[], str]:
    """A capabilities note for ``web_read``, ``web_find`` or ``web_links``."""
    text = _NOTES[tool] + _COMMON_NOTE

    def note() -> str:
        return text

    return note
