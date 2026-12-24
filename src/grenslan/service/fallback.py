"""Fallback between configured instances of one retrieval or browser route (TC-062 Provider fallback)."""

from __future__ import annotations

from collections.abc import Sequence

from grenslan.config.provider_config import ProviderConfig
from grenslan.contracts.envelope import Issue, IssueCode

# The capture condition of an item another instance answered: ``provider_fallback:<n>``, n instances having failed.
PROVIDER_FALLBACK = "provider_fallback"

_OWN_FAILURES = frozenset({IssueCode.PROVIDER_UNAVAILABLE, IssueCode.INTERNAL_ERROR})


def provider_failed(outcome: str, issues: Sequence[Issue]) -> bool:
    """Whether an answer is a failure of the provider itself, the only failure another instance may take over.

    An answer from the source, a refusal, a timeout and an exhausted budget are not: they carry other issues.
    """
    return outcome == "failed" and bool(issues) and all(issue.code in _OWN_FAILURES for issue in issues)


def fallback_order(config: ProviderConfig, eligible: Sequence[str]) -> tuple[str, ...]:
    """``eligible`` reduced to the first instance and those that share its network scope, in route order.

    A fallback runs under the same network scope as the instance it replaces, so it never reaches a destination
    the first instance would refuse.
    """
    if not eligible:
        return ()
    scopes = config.data["providers"]
    first = scopes[eligible[0]].get("network_scope")
    return tuple(provider_id for provider_id in eligible if scopes[provider_id].get("network_scope") == first)


def fallback_issues(failures: Sequence[Issue]) -> list[Issue]:
    """One ``informational`` issue for each instance that failed before another answered, naming it."""
    failed = {issue.provider: issue for issue in failures}
    return [
        Issue(
            IssueCode.INFORMATIONAL,
            f"another instance answered because this one failed: {issue.message}",
            retryable=False,
            provider=provider,
        )
        for provider, issue in failed.items()
    ]
