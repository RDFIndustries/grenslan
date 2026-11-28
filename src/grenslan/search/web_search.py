"""``web_search``: normalized discovery across the configured search providers (TC-010 to TC-013, TC-015).

Selection. The providers are the ``search`` route's ready or degraded
instances that declare the requested category, in route order. A ``providers``
argument narrows that list to the named instances and keeps their route
order; a named instance that cannot serve the search is reported, and nothing
is substituted for it.

Each selected provider is searched concurrently under the request deadline
(the lower of the requested timeout, the global limit and the instance's own
limit). The core enforces that deadline even if a provider overruns it.

Constraints. Every provider's own disposition is reported with its provider
name. A requested constraint that a provider did not report is reported as
unsupported for that provider. The core then applies, locally, the filters it
can apply reliably to the returned results:

- ``include_domains`` and ``exclude_domains``, on the result URL's host
  (a domain also matches its subdomains);
- ``date_from`` and ``date_to``, on the publication date. Results without a
  date are kept, and the disposition says so (``partially_applied``).

Local filtering covers only the results the providers returned; it does not
search further for more matches.

Ordering, merging and URL handling are in :mod:`grenslan.search.ranking`,
:mod:`grenslan.search.normalize` and :mod:`grenslan.search.urls`.

Outcome. ``completed`` when every selected provider completed, even with no
results; ``partial`` when results are returned but a provider failed or was
partial, or retrieval was requested; otherwise the failure itself
(``timed_out`` or ``cancelled`` when every provider ended that way). Every
provider issue is reported with its provider name.
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any

import anyio

from grenslan.contracts.envelope import Issue, IssueCode, Status
from grenslan.network.policy import DestinationDenied, normalize_host
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.search.normalize import candidate
from grenslan.search.ranking import Candidate, Ranking, merge, order
from grenslan.search.urls import NoCleaning, UrlCleaner, host_of, source_id
from grenslan.service.dispatch import Invocation, ToolOutcome

_LOGGER = logging.getLogger("grenslan.search")

DEFAULT_MAX_RESULTS = 10
"""Results returned when the request does not say, before the operator's ``max_items`` bound."""

REQUESTED_CONSTRAINTS = (
    "category", "language", "region", "date_from", "date_to",
    "include_domains", "exclude_domains", "file_types", "safe_search",
)  # fmt: skip

_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN = re.compile(rf"(?=.{{1,253}}$){_HOST_LABEL}(?:\.{_HOST_LABEL})*")
_UNSUCCESSFUL = frozenset({"failed", "cancelled", "timed_out", "interrupted"})
_NOT_REPORTED = "the provider did not report applying it"
_LOCAL_SCOPE = "applied to the results the providers returned"


def domain(value: str) -> str | None:
    """A domain constraint in comparison form, or ``None`` if it is not a host name or IP address."""
    try:
        return str(ipaddress.ip_address(value.strip("[]")))
    except ValueError:
        pass
    try:
        host = normalize_host(value)
    except DestinationDenied:
        return None
    return host if _DOMAIN.fullmatch(host) else None


def _matches(host: str, domain: str) -> bool:
    """Whether a result host is the domain or one of its subdomains; an IP address matches only itself."""
    if host == domain:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host.endswith("." + domain)
    return False


class _Cancellation:
    def __init__(self) -> None:
        self._event = anyio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


class _NoResources:
    """Search providers receive no input resources and may not stage any."""

    def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("search providers have no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        raise PermissionError("search providers may not stage resources")


def _limits(effective: Mapping[str, int], download_bytes: int | None) -> pc.Limits:
    values = {item.name: int(effective[item.name]) for item in fields(pc.Limits)}
    if download_bytes is not None:
        values["max_download_bytes"] = min(values["max_download_bytes"], download_bytes)
    return pc.Limits(**values)


def _public_issue(issue: pc.Issue, provider: str) -> Issue:
    return Issue(
        IssueCode(issue.code),
        issue.message,
        retryable=issue.retryable,
        provider=provider,
        retry_after_ms=issue.retry_after_ms,
    )


@dataclass(slots=True)
class _Answer:
    provider: str
    outcome: str
    result: pc.SearchResult | None = None
    issues: list[Issue] = field(default_factory=list)


class WebSearchHandler:
    def __init__(
        self,
        *,
        providers: ProviderSet,
        limits: Mapping[str, int],
        cleaner: UrlCleaner | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``limits`` are the global provider limits, such as ``max_items``, ``timeout_ms`` and ``max_output_bytes``."""
        self._providers = providers
        self._limits = dict(limits)
        self._cleaner = cleaner if cleaner is not None else NoCleaning()
        self._clock = clock

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        issues: list[Issue] = []
        for name in ("include_domains", "exclude_domains"):
            for index, value in enumerate(arguments.get(name, ())):
                if domain(value) is None:
                    issues.append(Issue(IssueCode.INVALID_REQUEST, f"/{name}/{index}: not a host name or IP address"))
        start, end = arguments.get("date_from"), arguments.get("date_to")
        if start is not None and end is not None and start > end:
            issues.append(Issue(IssueCode.INVALID_REQUEST, "/date_from: must not be later than date_to"))
        return issues

    # Selection

    def _declares(self, provider_id: str, category: str) -> bool:
        description = self._providers.description(provider_id)
        return description is not None and any(
            declaration.capability == "search.query" and category in declaration.categories
            for declaration in description.capabilities
        )

    def _select(self, category: str, named: Sequence[str] | None) -> tuple[list[str], list[Issue]]:
        eligible = [
            provider_id
            for provider_id in self._providers.eligible("search", "search.query")
            if self._declares(provider_id, category)
        ]
        if named is None:
            return eligible, []
        wanted = list(dict.fromkeys(named))
        issues = [
            Issue(IssueCode.PROVIDER_UNAVAILABLE, "the provider is not available for this search", provider=name)
            for name in wanted
            if name not in eligible
        ]
        return [provider_id for provider_id in eligible if provider_id in wanted], issues

    def _no_provider(self, category: str, named: bool) -> Issue:
        if named:
            return Issue(IssueCode.PROVIDER_UNAVAILABLE, "none of the requested providers is available for this search")
        if any(
            self._declares(provider_id, category) for provider_id in self._providers.declaring("search", "search.query")
        ):
            return Issue(
                IssueCode.PROVIDER_UNAVAILABLE, f"no provider for the category {category!r} is currently available"
            )
        return Issue(IssueCode.UNSUPPORTED_CAPABILITY, f"no configured provider serves the category {category!r}")

    # Execution

    async def _search_one(
        self, provider_id: str, request: pc.SearchRequest, invocation: Invocation, timeout: float, download: int | None
    ) -> _Answer:
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        context = pc.ProviderExecutionContext(
            request_id=invocation.request_id,
            operation_id=None,
            provider_id=provider_id,
            deadline_monotonic=self._clock() + seconds,
            limits=_limits(self._providers.limits(provider_id), download),
            budget_handle=f"{invocation.request_id}:{provider_id}",
            resource_scope=(),
            resources=_NoResources(),
            cancellation=cancellation,
            network_scope_id=provider_id,
            disclosure_scope_id=provider_id,
        )
        try:
            provider = self._providers.provider(provider_id)
        except LookupError:
            return _Answer(
                provider_id,
                "failed",
                issues=[_issue("provider_unavailable", "the provider is not available", provider_id)],
            )
        answer: _Answer | None = None
        with anyio.move_on_after(seconds):
            try:
                answer = self._accept(provider_id, await provider.search(request, context))
            except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                _LOGGER.warning("provider %s: search failed (%s)", provider_id, type(error).__name__)
                answer = _Answer(
                    provider_id, "failed", issues=[_issue("internal_error", "the provider failed", provider_id)]
                )
        if answer is None:
            cancellation.cancel()
            return _Answer(
                provider_id,
                "timed_out",
                issues=[_issue("timeout", "the provider did not answer in time", provider_id, True)],
            )
        return answer

    @staticmethod
    def _accept(provider_id: str, result: Any) -> _Answer:
        if not isinstance(result, pc.ProviderResult) or (
            result.value is not None and not isinstance(result.value, pc.SearchResult)
        ):
            _LOGGER.warning("provider %s: search returned an invalid result", provider_id)
            return _Answer(provider_id, "failed", issues=[_issue("internal_error", "the provider failed", provider_id)])
        issues = [_public_issue(issue, provider_id) for issue in result.issues]
        if result.outcome in _UNSUCCESSFUL or result.value is None:
            outcome = result.outcome if result.outcome in _UNSUCCESSFUL else "failed"
            if not issues:
                issues = [_issue("internal_error", "the provider returned no result", provider_id)]
            return _Answer(provider_id, outcome, issues=issues)
        return _Answer(provider_id, result.outcome, result.value, issues)

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        execution = arguments.get("execution", {})
        if execution.get("mode", "sync") == "async":
            return _refused("asynchronous execution of web_search is not yet available")
        if "cursor" in arguments:
            return _refused("continuation cursors for web_search are not yet available")
        freshness = arguments.get("freshness", "default")
        if freshness == "cache_only":
            return _refused("no retained search results are available; cache_only performs no live search")

        category = arguments.get("category", "general")
        named = arguments.get("providers")
        selected, issues = self._select(category, named)
        if not selected:
            return ToolOutcome(Status.FAILED, issues=[*issues, self._no_provider(category, named is not None)])

        cap = int(self._limits["max_items"])
        max_results = int(arguments.get("max_results", DEFAULT_MAX_RESULTS))
        if max_results > cap:
            issues.append(
                Issue(IssueCode.RESOURCE_LIMIT, f"max_results was reduced to the configured maximum of {cap}")
            )
            max_results = cap
        request = pc.SearchRequest(
            query=arguments["query"],
            category=category,
            max_results=max_results,
            freshness=freshness,
            language=arguments.get("language"),
            region=arguments.get("region"),
            date_from=arguments.get("date_from"),
            date_to=arguments.get("date_to"),
            include_domains=tuple(arguments.get("include_domains", ())),
            exclude_domains=tuple(arguments.get("exclude_domains", ())),
            file_types=tuple(arguments.get("file_types", ())),
            safe_search=arguments.get("safe_search"),
        )
        timeout = (
            min(int(execution.get("timeout_ms", self._limits["timeout_ms"])), int(self._limits["timeout_ms"])) / 1000
        )
        answers: dict[str, _Answer] = {}

        async def run(provider_id: str) -> None:
            answers[provider_id] = await self._search_one(
                provider_id, request, invocation, timeout, execution.get("max_download_bytes")
            )

        async with anyio.create_task_group() as group:
            for provider_id in selected:
                group.start_soon(run, provider_id)
        ordered = [answers[provider_id] for provider_id in selected]
        for answer in ordered:
            issues.extend(answer.issues)

        answered = [answer for answer in ordered if answer.result is not None]
        if not answered:
            outcomes = {answer.outcome for answer in ordered}
            status = Status.FAILED
            if len(outcomes) == 1:
                status = {"timed_out": Status.TIMED_OUT, "cancelled": Status.CANCELLED}.get(
                    outcomes.pop(), Status.FAILED
                )
            return ToolOutcome(status, issues=issues)

        constraints = self._provider_constraints(arguments, answered)
        candidates = [(answer.provider, self._candidates(answer)) for answer in answered]
        candidates, local = self._filter(arguments, candidates)
        constraints.extend(local)

        default: Ranking = "provider_order" if len(selected) == 1 else "relevance"
        ranking: Ranking = arguments.get("ranking", default)
        entries = order(merge(candidates), ranking)[:max_results]
        aggregated = len(selected) > 1 or ranking != "provider_order"
        results = []
        for position, entry in enumerate(entries, start=1):
            record = {"source_id": source_id(entry.key), **entry.record}
            record["attribution"] = [item.to_wire() for item in entry.attribution]
            if aggregated:
                record["aggregated_rank"] = position
            results.append(record)

        result: dict[str, Any] = {
            "results": results,
            "constraints": constraints,
            "ranking": ranking,
            "freshness": freshness,
        }
        partial = any(answer.outcome != "completed" for answer in ordered)
        if "retrieve" in arguments:
            partial = True
            issues.append(
                Issue(
                    IssueCode.UNSUPPORTED_CAPABILITY,
                    "retrieval is not available in this deployment; only discovery results are returned",
                )
            )
        self._bound_output(result, execution.get("max_output_bytes"), issues)
        if result.get("omitted"):
            partial = True
        return ToolOutcome(Status.PARTIAL if partial else Status.COMPLETED, result=result, issues=issues)

    def _candidates(self, answer: _Answer) -> list[Candidate]:
        assert answer.result is not None  # noqa: S101 - only answered providers reach here
        found = [candidate(answer.provider, item, self._cleaner) for item in answer.result.items]
        return [item for item in found if item is not None]

    @staticmethod
    def _provider_constraints(arguments: Mapping[str, Any], answered: Sequence[_Answer]) -> list[dict[str, Any]]:
        requested = [name for name in REQUESTED_CONSTRAINTS if arguments.get(name) not in (None, (), [])]
        constraints: list[dict[str, Any]] = []
        for answer in answered:
            assert answer.result is not None  # noqa: S101 - only answered providers reach here
            reported = set()
            for disposition in answer.result.constraints:
                reported.add(disposition.name)
                entry: dict[str, Any] = {
                    "name": disposition.name,
                    "status": disposition.status,
                    "provider": answer.provider,
                }
                if disposition.detail is not None:
                    entry["detail"] = disposition.detail
                constraints.append(entry)
            for name in requested:
                if name not in reported:
                    constraints.append(
                        {"name": name, "status": "unsupported", "provider": answer.provider, "detail": _NOT_REPORTED}
                    )
        return constraints

    @staticmethod
    def _filter(
        arguments: Mapping[str, Any], candidates: list[tuple[str, list[Candidate]]]
    ) -> tuple[list[tuple[str, list[Candidate]]], list[dict[str, Any]]]:
        include = [d for d in (domain(value) for value in arguments.get("include_domains", ())) if d is not None]
        exclude = [d for d in (domain(value) for value in arguments.get("exclude_domains", ())) if d is not None]
        start = datetime.date.fromisoformat(arguments["date_from"]) if "date_from" in arguments else None
        end = datetime.date.fromisoformat(arguments["date_to"]) if "date_to" in arguments else None
        undated = 0

        def keep(item: Candidate) -> bool:
            nonlocal undated
            host = host_of(item.key)
            if include and not any(_matches(host, d) for d in include):
                return False
            if any(_matches(host, d) for d in exclude):
                return False
            if start is None and end is None:
                return True
            if item.published is None:
                undated += 1
                return True
            return (start is None or item.published >= start) and (end is None or item.published <= end)

        filtered = [(provider, [item for item in items if keep(item)]) for provider, items in candidates]
        local: list[dict[str, Any]] = []
        for name, domains in (("include_domains", include), ("exclude_domains", exclude)):
            if domains:
                local.append({"name": name, "status": "locally_applied", "detail": _LOCAL_SCOPE})
        for name, bound in (("date_from", start), ("date_to", end)):
            if bound is None:
                continue
            if undated:
                local.append(
                    {
                        "name": name,
                        "status": "partially_applied",
                        "detail": f"{_LOCAL_SCOPE}; {undated} result(s) without a publication date were kept",
                    }
                )
            else:
                local.append({"name": name, "status": "locally_applied", "detail": _LOCAL_SCOPE})
        return filtered, local

    def _bound_output(self, result: dict[str, Any], requested: int | None, issues: list[Issue]) -> None:
        """Drop trailing results until the result fits the output limit, marking it ``omitted``."""
        limit = int(self._limits["max_output_bytes"])
        if requested is not None:
            limit = min(limit, int(requested))
        results = result["results"]
        dropped = 0
        while results and len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > limit:
            results.pop()
            dropped += 1
        if dropped:
            result["omitted"] = True
            issues.append(
                Issue(IssueCode.RESOURCE_LIMIT, f"{dropped} result(s) were omitted to stay within the output limit")
            )


def _issue(code: str, message: str, provider: str, retryable: bool = False) -> Issue:
    return Issue(IssueCode(code), message, retryable=retryable, provider=provider)


def _refused(message: str) -> ToolOutcome:
    return ToolOutcome(Status.FAILED, issues=[Issue(IssueCode.UNSUPPORTED_CAPABILITY, message)])
