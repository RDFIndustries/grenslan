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

Paging. A result carries a ``continuation`` cursor while any provider has
more (:mod:`grenslan.search.cursors`). A page first uses the results already
fetched but not returned, and fetches a provider's next page only when fewer
than ``max_results`` of its results are waiting. A URL already returned is
never returned again in the same search. A cursor request continues the
cursor's search: a search parameter it repeats must have the same value, and
it may not add one; ``max_results``, ``freshness`` and ``execution`` may
differ.

Freshness and retention are in :mod:`grenslan.search.cache`. Each provider
searched has a ``freshness`` constraint entry stating where its results came
from: a live observation at the provider's observation time
(``provider_applied``), retained results with their observation time and age
(``locally_applied``), or, for ``cache_only``, that nothing was retained and
no live search was made (``unsupported``).

Outcome. ``completed`` when every selected provider completed, even with no
results; ``partial`` when results are returned but a provider failed or was
partial, retrieval was requested, or results were omitted for size; otherwise the failure itself
(``timed_out`` or ``cancelled`` when every provider ended that way). Every
provider issue is reported with its provider name.
"""

from __future__ import annotations

import dataclasses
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
from grenslan.search.cache import SearchCache
from grenslan.search.cursors import MAX_RETURNED, CursorState, CursorStore, Owner, owner_of
from grenslan.search.normalize import candidate
from grenslan.search.ranking import Candidate, Ranking, merge, order
from grenslan.search.retrieval import (
    PageRetriever,
    Retrieval,
    fit,
    mark_relationships,
    retrieve_results,
    shortfall,
)
from grenslan.search.urls import NoCleaning, UrlCleaner, host_of, source_id
from grenslan.service.budget import ByteBudget
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import LEDGER, InvocationBudget, cancellation_outcome
from grenslan.service.web_open import PageSession, numbered_issues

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
_CURSOR_INVALID = "the cursor has expired or is not valid for this caller"
_CURSOR_MISMATCH = "the request's search parameters differ from those of the cursor's search"
_UNBOUND = frozenset({"cursor", "execution", "max_results", "freshness", "retrieve"})


def _bound(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters a cursor continues: everything except paging, execution and freshness choices."""
    return {name: value for name, value in arguments.items() if name not in _UNBOUND}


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


def _limits(effective: Mapping[str, int], download_bytes: int) -> pc.Limits:
    """Per-response limits: the instance's own, with no single response above the invocation's allowance.

    The allowance itself is shared through the budget handle; these copies grant no capacity.
    """
    values = {item.name: int(effective[item.name]) for item in fields(pc.Limits)}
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
    tool = "web_search"
    requested_constraints: tuple[str, ...] = REQUESTED_CONSTRAINTS
    reports_ranking = True
    domain_scope = _LOCAL_SCOPE

    def __init__(
        self,
        *,
        providers: ProviderSet,
        limits: Mapping[str, int],
        cache: Mapping[str, Any],
        cleaner: UrlCleaner | None = None,
        clock: Callable[[], float] = time.monotonic,
        budget: ByteBudget | None = None,
        retriever: PageRetriever | None = None,
    ) -> None:
        """``limits`` are the global provider limits and ``cache`` the provider configuration's cache settings.
        ``retriever`` acquires the pages of a ``retrieve`` request (TC-013); without it, retrieval is reported as
        unavailable."""
        self._retriever = retriever
        self._providers = providers
        self._limits = dict(limits)
        self._cleaner = cleaner if cleaner is not None else NoCleaning()
        self._clock = clock
        self._cursors = CursorStore(lifetime_seconds=int(cache["cursor_lifetime_ms"]) / 1000, clock=clock)
        self._cache = SearchCache(
            max_bytes=int(cache["max_bytes"]),
            retention_seconds=int(cache["artifact_lifetime_ms"]) / 1000,
            reuse_seconds=int(cache["default_freshness_ms"]) / 1000,
            shared_within_application=bool(cache["share_eligible_public_content"]),
            clock=clock,
            budget=budget,
        )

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
        self,
        provider_id: str,
        request: pc.SearchRequest,
        invocation: Invocation,
        timeout: float,
        budget: tuple[str, InvocationBudget],
    ) -> _Answer:
        seconds = min(timeout, self._providers.timeout_seconds(provider_id))
        cancellation = _Cancellation()
        context = pc.ProviderExecutionContext(
            request_id=invocation.request_id,
            operation_id=None,
            provider_id=provider_id,
            deadline_monotonic=self._clock() + seconds,
            limits=_limits(self._providers.limits(provider_id), budget[1].download_bytes),
            budget_handle=budget[0],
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
            except anyio.get_cancelled_exc_class():
                # The invocation is being canceled: tell the provider before unwinding.
                cancellation.cancel()
                raise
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
        if (
            not isinstance(result, pc.ProviderResult)
            or (result.value is not None and not isinstance(result.value, pc.SearchResult))
            or pc.names_outputs_outside(result.issues)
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

    async def _obtain(
        self,
        provider_id: str,
        request: pc.SearchRequest,
        invocation: Invocation,
        owner: Owner,
        timeout: float,
        budget: tuple[str, InvocationBudget],
    ) -> tuple[_Answer, dict[str, Any]]:
        """One provider's page, from the cache or live as freshness allows, with its provenance."""
        key = self._cache.key(owner, provider_id, request)
        freshness = request.freshness
        retained = None
        if freshness == "cache_only":
            retained = self._cache.get(key)
        elif freshness == "default":
            retained = self._cache.get(key, max_age=self._cache.reuse_seconds)
        if retained is not None:
            age = int(self._cache.age(retained))
            detail = f"retained results observed at {retained.result.observed_at}, {age} s old"
            provenance = {"name": "freshness", "status": "locally_applied", "provider": provider_id, "detail": detail}
            return _Answer(provider_id, "completed", retained.result), provenance
        if freshness == "cache_only":
            answer = _Answer(
                provider_id,
                "failed",
                issues=[_issue("not_found", "no retained results are available for this search", provider_id)],
            )
            detail = "no retained results; no live search was made"
            return answer, {"name": "freshness", "status": "unsupported", "provider": provider_id, "detail": detail}
        answer = await self._search_one(provider_id, request, invocation, timeout, budget)
        if answer.result is not None and answer.outcome == "completed":
            self._cache.put(key, answer.result)
        observed = answer.result.observed_at if answer.result is not None else None
        detail = f"live observation at {observed}" if observed else "live search"
        return answer, {"name": "freshness", "status": "provider_applied", "provider": provider_id, "detail": detail}

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        arguments = invocation.arguments
        execution = arguments.get("execution", {})
        owner = owner_of(invocation.context)
        freshness = arguments.get("freshness", "default")
        issues: list[Issue] = []

        state: CursorState | None = None
        if "cursor" in arguments:
            state = self._cursors.resolve(arguments["cursor"], owner)
            if state is None:
                return ToolOutcome(Status.FAILED, issues=[Issue(IssueCode.CURSOR_EXPIRED, _CURSOR_INVALID)])
            if any(arguments.get(name, value) != value for name, value in state.parameters.items()) or any(
                name not in state.parameters for name in _bound(arguments)
            ):
                return ToolOutcome(Status.FAILED, issues=[Issue(IssueCode.INVALID_REQUEST, _CURSOR_MISMATCH)])
            parameters: Mapping[str, Any] = state.parameters
            selected = list(state.providers)
        else:
            parameters = _bound(arguments)
            category = self._category(parameters)
            named = parameters.get("providers")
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
            query=parameters["query"],
            category=self._category(parameters),
            max_results=max_results,
            freshness=freshness,
            language=parameters.get("language"),
            region=parameters.get("region"),
            date_from=parameters.get("date_from"),
            date_to=parameters.get("date_to"),
            include_domains=tuple(parameters.get("include_domains", ())),
            exclude_domains=tuple(parameters.get("exclude_domains", ())),
            file_types=tuple(parameters.get("file_types", ())),
            safe_search=parameters.get("safe_search"),
            min_width=parameters.get("min_width"),
            min_height=parameters.get("min_height"),
        )
        timeout = (
            min(int(execution.get("timeout_ms", self._limits["timeout_ms"])), int(self._limits["timeout_ms"])) / 1000
        )
        if invocation.deadline is not None:
            timeout = min(timeout, max(0.0, invocation.deadline - time.monotonic()))

        continuations: dict[str, str | None] = dict(state.continuations) if state else dict.fromkeys(selected)
        pending: dict[str, list[Candidate]] = {p: list(state.pending.get(p, ())) if state else [] for p in selected}
        seen = state.seen if state else frozenset()
        returned_before = state.returned if state else 0
        fetch = [
            p for p in selected if state is None or (continuations.get(p) is not None and len(pending[p]) < max_results)
        ]

        answers: dict[str, tuple[_Answer, dict[str, Any]]] = {}
        shared = InvocationBudget(
            deadline=self._clock() + timeout,
            download_bytes=self._requested("max_download_bytes", execution),
            output_bytes=self._requested("max_output_bytes", execution),
            retries=int(self._limits["max_retries"]),
        )
        handle = LEDGER.open(shared)

        report = invocation.progress

        def progressed() -> None:
            if report is not None:
                processed = sum(1 for provider_id in fetch if provider_id in answers)
                report({"unit": "providers", "processed": processed, "total": len(fetch)})

        async def run(provider_id: str) -> None:
            page = dataclasses.replace(request, continuation=continuations.get(provider_id))
            answers[provider_id] = await self._obtain(provider_id, page, invocation, owner, timeout, (handle, shared))
            progressed()

        progressed()

        stop = invocation.cancellation
        try:
            async with anyio.create_task_group() as group:

                async def watch() -> None:
                    await stop.wait()
                    group.cancel_scope.cancel()

                async def searches() -> None:
                    async with anyio.create_task_group() as providers:
                        for provider_id in fetch:
                            providers.start_soon(run, provider_id)
                    group.cancel_scope.cancel()

                group.start_soon(watch)
                group.start_soon(searches)
        finally:
            LEDGER.close(handle)
        stopped = [provider_id for provider_id in fetch if provider_id not in answers]
        for provider_id in stopped:
            gone = _Answer(
                provider_id, "cancelled", issues=[_issue("cancelled", "the search was stopped", provider_id)]
            )
            answers[provider_id] = (
                gone,
                {
                    "name": "freshness",
                    "status": "unsupported",
                    "provider": provider_id,
                    "detail": "the search was stopped before the provider answered",
                },
            )
        fetched = [answers[provider_id][0] for provider_id in fetch]
        for answer in fetched:
            issues.extend(answer.issues)

        answered = [answer for answer in fetched if answer.result is not None]
        if stopped and not answered:
            assert stop.reason is not None  # noqa: S101 - only cancellation leaves providers unanswered
            status, issue = cancellation_outcome(stop.reason)
            return ToolOutcome(status, issues=[*issues, issue])
        if fetch and not answered and not any(pending.values()):
            outcomes = {answer.outcome for answer in fetched}
            status = Status.FAILED
            if len(outcomes) == 1:
                status = {"timed_out": Status.TIMED_OUT, "cancelled": Status.CANCELED}.get(
                    outcomes.pop(), Status.FAILED
                )
            return ToolOutcome(status, issues=issues)

        constraints = self._provider_constraints(parameters, answered)
        constraints.extend(answers[provider_id][1] for provider_id in fetch)
        new = [(answer.provider, self._candidates(answer)) for answer in answered]
        new, local = self._filter(parameters, new)
        constraints.extend(local)
        for answer in answered:
            assert answer.result is not None  # noqa: S101 - answered providers have a result
            continuations[answer.provider] = answer.result.continuation
        for provider_id, items in new:
            known = {item.key for item in pending[provider_id]}
            for item in items:
                if item.key not in seen and item.key not in known:
                    pending[provider_id].append(item)
                    known.add(item.key)

        default: Ranking = "provider_order" if len(selected) == 1 else "relevance"
        ranking: Ranking = parameters.get("ranking", default) if self.reports_ranking else default
        entries = order(merge([(p, pending[p]) for p in selected]), ranking)[
            : min(max_results, MAX_RETURNED - len(seen))
        ]
        # The image result schema has neither a ranking field nor aggregated ranks.
        aggregated = self.reports_ranking and (len(selected) > 1 or ranking != "provider_order")
        results = []
        for position, entry in enumerate(entries, start=returned_before + 1):
            record = {"source_id": source_id(entry.key), **entry.record}
            record["attribution"] = [item.to_wire() for item in entry.attribution]
            if aggregated:
                record["aggregated_rank"] = position
            results.append(record)

        result: dict[str, Any] = {"results": results, "constraints": constraints, "freshness": freshness}
        if self.reports_ranking:
            result["ranking"] = ranking
        partial = any(answer.outcome != "completed" for answer in fetched)
        retrieval: tuple[Retrieval, PageSession] | None = None
        if "retrieve" in arguments and self._retriever is None:
            partial = True
            issues.append(
                Issue(
                    IssueCode.UNSUPPORTED_CAPABILITY,
                    "retrieval is not available in this deployment; only discovery results are returned",
                )
            )
        elif "retrieve" in arguments and results and not stopped:
            assert self._retriever is not None  # noqa: S101 - checked above
            if not self._retriever.permits(invocation):
                partial = True
                issues.append(
                    Issue(
                        IssueCode.ACCESS_RESTRICTED,
                        "retrieving the results requires web_open and artifact_get; "
                        "only discovery results are returned",
                    )
                )
            else:
                retrieval = await retrieve_results(
                    self._retriever,
                    invocation,
                    results,
                    arguments["retrieve"],
                    deadline=time.monotonic() + max(0.0, shared.deadline - self._clock()),
                    download_bytes=shared.remaining_download,
                    output_bytes=self._output_limit(execution.get("max_output_bytes")),
                )
        if retrieval is not None:
            walked, pages = retrieval
            try:
                issues.extend(walked.issues)
                # The shortfall is the walk's; a page read and then dropped to fit the output says so itself.
                short = shortfall(walked)
                read = walked.readable
                mark_relationships(result["results"], walked.items)
                issues.extend(fit(result, walked, pages, self._output_limit(execution.get("max_output_bytes"))))
                if walked.readable < read:
                    partial = True
                for index, attempt in enumerate(walked.items):
                    issues.extend(numbered_issues(attempt, index))
                if walked.stop == "cancelled" and stop.reason is not None:
                    status, issue = cancellation_outcome(stop.reason)
                    self._bound_output(result, execution.get("max_output_bytes"), issues)
                    pages.settle(walked.items)
                    return ToolOutcome(status, result=result, issues=[*issues, issue])
                if short is not None:
                    partial = True
                    issues.append(short)
            except BaseException:
                pages.release(walked.items)
                pages.settle(None)
                raise
            pages.settle(walked.items)
        self._bound_output(result, execution.get("max_output_bytes"), issues)
        if result.get("omitted"):
            partial = True

        chosen = {entry.key for entry in entries[: len(result["results"])]}
        seen = seen | chosen
        remaining = {p: tuple(item for item in pending[p] if item.key not in chosen)[:cap] for p in selected}
        more = any(remaining.values()) or any(continuations.get(p) is not None for p in selected)
        if more and len(seen) >= MAX_RETURNED:
            issues.append(
                Issue(IssueCode.RESOURCE_LIMIT, f"pagination stops after {MAX_RETURNED} results for one search")
            )
        elif more:
            result["continuation"] = self._cursors.issue(
                CursorState(
                    owner=owner,
                    parameters=parameters,
                    providers=tuple(selected),
                    continuations=dict(continuations),
                    pending=remaining,
                    seen=seen,
                    returned=returned_before + len(result["results"]),
                )
            )
        if stopped:
            assert stop.reason is not None  # noqa: S101 - only cancellation leaves providers unanswered
            status, issue = cancellation_outcome(stop.reason)
            return ToolOutcome(status, result=result, issues=[*issues, issue])
        return ToolOutcome(Status.PARTIAL if partial else Status.COMPLETED, result=result, issues=issues)

    def _requested(self, name: str, execution: Mapping[str, Any]) -> int:
        """The lower of the operator's limit and the request's own, for one shared allowance."""
        limit = int(self._limits[name])
        return min(limit, int(execution[name])) if name in execution else limit

    def _candidates(self, answer: _Answer) -> list[Candidate]:
        assert answer.result is not None  # noqa: S101 - only answered providers reach here
        found = [self._normalize(answer.provider, item) for item in answer.result.items]
        return [item for item in found if item is not None]

    def _category(self, parameters: Mapping[str, Any]) -> pc.Category:
        category: pc.Category = parameters.get("category", "general")
        return category

    def _normalize(self, provider: str, discovery: pc.Discovery) -> Candidate | None:
        return candidate(provider, discovery, self._cleaner)

    def _provider_constraints(self, arguments: Mapping[str, Any], answered: Sequence[_Answer]) -> list[dict[str, Any]]:
        requested = [name for name in self.requested_constraints if arguments.get(name) not in (None, (), [])]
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

    def _filter(
        self, arguments: Mapping[str, Any], candidates: list[tuple[str, list[Candidate]]]
    ) -> tuple[list[tuple[str, list[Candidate]]], list[dict[str, Any]]]:
        include = [d for d in (domain(value) for value in arguments.get("include_domains", ())) if d is not None]
        exclude = [d for d in (domain(value) for value in arguments.get("exclude_domains", ())) if d is not None]
        start = datetime.date.fromisoformat(arguments["date_from"]) if "date_from" in arguments else None
        end = datetime.date.fromisoformat(arguments["date_to"]) if "date_to" in arguments else None
        sizes = {name: arguments[name] for name in ("min_width", "min_height") if name in arguments}
        undated = 0
        unsized = 0

        def keep(item: Candidate) -> bool:
            nonlocal undated, unsized
            hosts = item.hosts or (host_of(item.key),)
            if include and not any(_matches(host, d) for host in hosts for d in include):
                return False
            if any(_matches(host, d) for host in hosts for d in exclude):
                return False
            if sizes:
                known = {name: item.record.get(name.removeprefix("min_")) for name in sizes}
                if any(value is not None and value < sizes[name] for name, value in known.items()):
                    return False
                if any(value is None for value in known.values()):
                    unsized += 1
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
                local.append({"name": name, "status": "locally_applied", "detail": self.domain_scope})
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
        for name in sizes:
            if unsized:
                detail = f"{_LOCAL_SCOPE}; {unsized} result(s) without known dimensions were kept"
                local.append({"name": name, "status": "partially_applied", "detail": detail})
            else:
                local.append({"name": name, "status": "locally_applied", "detail": _LOCAL_SCOPE})
        return filtered, local

    def _output_limit(self, requested: int | None) -> int:
        limit = int(self._limits["max_output_bytes"])
        return limit if requested is None else min(limit, int(requested))

    def _bound_output(self, result: dict[str, Any], requested: int | None, issues: list[Issue]) -> None:
        """Drop trailing results until the result fits the output limit, marking it ``omitted``."""
        limit = self._output_limit(requested)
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
