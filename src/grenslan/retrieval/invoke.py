"""The core's call to one retrieval provider, and its verification of what came back.

The core builds the provider's execution context: the request's identity,
the instance's limits with no single download above the invocation's
remaining allowance, the shared budget handle, a deadline no later than the
instance's own timeout, and the request's staging as its resources. A
provider's exception is contained and reported without its text. An overrun
is reported as timed out, and the provider is told to stop.

A result is accepted only if it is a retrieval result for the requested URL;
a completed result is complete; an unsuccessful result carries no complete
body and no original; and an original, when present, is one this request's
staging holds, still matching the size and digest the provider reported.
Anything else is refused, and a refused result is never passed on.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields, replace

import anyio

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.staging import RequestStaging, StagingIntegrityError
from grenslan.retrieval.status import REFUSED_BODY_STATUSES
from grenslan.service.dispatch import Invocation
from grenslan.service.execution import InvocationBudget

__all__ = ["RetrievalAnswer", "retrieve"]

_LOGGER = logging.getLogger(__name__)
_UNSUCCESSFUL = frozenset({"failed", "cancelled", "timed_out", "interrupted"})


@dataclass(slots=True)
class RetrievalAnswer:
    """One provider's accepted answer: its outcome, its result if any, and public issues."""

    provider: str
    outcome: str
    result: pc.RetrievalResult | None = None
    issues: list[Issue] = field(default_factory=list)


class _Cancellation:
    def __init__(self) -> None:
        self._event = anyio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


def _limits(effective: Mapping[str, int], download_bytes: int) -> pc.Limits:
    """The instance's own limits, with no single download above the invocation's allowance.

    The allowance itself is shared through the budget handle; this copy grants no capacity.
    """
    values = {item.name: int(effective[item.name]) for item in fields(pc.Limits)}
    values["max_download_bytes"] = min(values["max_download_bytes"], download_bytes)
    return pc.Limits(**values)


def _issue(code: str, message: str, provider: str, retryable: bool = False) -> Issue:
    return Issue(IssueCode(code), message, retryable=retryable, provider=provider)


def _public(issue: pc.Issue, provider: str) -> Issue:
    return Issue(
        IssueCode(issue.code),
        issue.message,
        retryable=issue.retryable,
        provider=provider,
        retry_after_ms=issue.retry_after_ms,
    )


def _refused(provider: str, code: str, message: str) -> RetrievalAnswer:
    return RetrievalAnswer(provider, "failed", issues=[_issue(code, message, provider)])


async def retrieve(
    providers: ProviderSet,
    provider_id: str,
    request: pc.RetrievalRequest,
    invocation: Invocation,
    *,
    timeout: float,
    budget: tuple[str, InvocationBudget],
    staging: RequestStaging,
    clock: Callable[[], float] = time.monotonic,
    origin_gate: pc.OriginGate | None = None,
) -> RetrievalAnswer:
    """Run ``provider_id`` for ``request`` within ``timeout`` seconds and verify its answer.

    ``origin_gate`` is passed to the provider in its context: the origin holds a ``web_open`` retrieval obeys.
    """
    try:
        provider = providers.provider(provider_id)
    except LookupError:
        return _refused(provider_id, "provider_unavailable", "the provider is not available")
    if budget[1].remaining_download < 1:
        return _refused(provider_id, "resource_limit", "the request's download allowance is exhausted")
    seconds = min(timeout, providers.timeout_seconds(provider_id))
    cancellation = _Cancellation()
    context = pc.ProviderExecutionContext(
        request_id=invocation.request_id,
        operation_id=None,
        provider_id=provider_id,
        deadline_monotonic=clock() + seconds,
        limits=_limits(providers.limits(provider_id), budget[1].remaining_download),
        budget_handle=budget[0],
        resource_scope=(),
        resources=staging,
        cancellation=cancellation,
        network_scope_id=provider_id,
        disclosure_scope_id=provider_id,
        origin_gate=origin_gate,
    )
    answer: RetrievalAnswer | None = None
    with anyio.move_on_after(seconds):
        try:
            # At most the instance's max_concurrency requests run at once; waiting for a slot counts against the
            # request's time.
            async with providers.limiter(provider_id):
                result = await provider.retrieve(request, context)
            answer = _accept(provider_id, request, result, staging)
        except anyio.get_cancelled_exc_class():
            # The invocation is being canceled: tell the provider before unwinding.
            cancellation.cancel()
            raise
        except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
            _LOGGER.warning("provider %s: retrieval failed (%s)", provider_id, type(error).__name__)
            answer = _refused(provider_id, "internal_error", "the provider failed")
    if answer is None:
        cancellation.cancel()
        return RetrievalAnswer(
            provider_id,
            "timed_out",
            issues=[_issue("timeout", "the provider did not answer in time", provider_id, True)],
        )
    return answer


def _accept(provider_id: str, request: pc.RetrievalRequest, result: object, staging: RequestStaging) -> RetrievalAnswer:
    problem = _problem(request, result) if isinstance(result, pc.ProviderResult) else "not a provider result"
    if problem is not None or not isinstance(result, pc.ProviderResult):
        _LOGGER.warning("provider %s: retrieval returned an invalid result (%s)", provider_id, problem)
        _release(result, staging)
        return _refused(provider_id, "internal_error", "the provider returned an invalid result")
    value = result.value
    if value is not None and value.original is not None:
        try:
            staging.verify(value.original)
        except StagingIntegrityError:
            _LOGGER.warning("provider %s: the staged original does not match what was reported", provider_id)
            staging.discard(value.original)
            return _refused(provider_id, "integrity_error", "the retrieved original failed verification")
    if value is not None and value.inspection_prefix is not None and not _prefix_allowed(request, value):
        # A prefix the contract does not allow is ignored rather than trusted (PC-067): it would otherwise stand in for
        # the inspection of the original and hold bytes the request did not bound.
        _LOGGER.warning("provider %s: an inspection prefix the request did not allow was ignored", provider_id)
        value = replace(value, inspection_prefix=None)
    issues = [_public(issue, provider_id) for issue in result.issues]
    return RetrievalAnswer(provider_id, result.outcome, value, issues)


def _prefix_allowed(request: pc.RetrievalRequest, value: pc.RetrievalResult) -> bool:
    """Whether ``value`` may carry its inspection prefix: a refused status, within the size the request asked for."""
    asked = request.inspect_refused_bytes
    prefix = value.inspection_prefix
    return (
        asked is not None and prefix is not None and value.http_status in REFUSED_BODY_STATUSES and len(prefix) <= asked
    )


def _release(result: object, staging: RequestStaging) -> None:
    """Delete what a refused result staged, so it no longer counts against the request's temporary storage."""
    original = getattr(getattr(result, "value", None), "original", None)
    if isinstance(original, pc.StagedResource):
        staging.discard(original)


def _problem(request: pc.RetrievalRequest, result: pc.ProviderResult[object]) -> str | None:
    """Why ``result`` is not an acceptable answer to ``request``, or ``None``."""
    if pc.names_outputs_outside(result.issues):
        return "an issue names an output"
    value = result.value
    if value is None:
        return None if result.outcome in _UNSUCCESSFUL else "no value"
    if not isinstance(value, pc.RetrievalResult):
        return "not a retrieval result"
    if value.requested_url != request.url:
        return "a different requested URL"
    if result.outcome == "completed" and not value.complete:
        return "completed but incomplete"
    if result.outcome in _UNSUCCESSFUL and (value.complete or value.original is not None):
        return "unsuccessful but carrying a complete original"
    return None
