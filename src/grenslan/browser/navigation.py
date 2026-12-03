"""How a browser navigation is classified: final statuses, refused hops and the navigation deadline.

These helpers are kept apart from Playwright so they can be tested without a
browser. The egress proxy inside the worker answers every failed tunnel the
same way to Chromium, so a refusal cannot be told from a network failure by the
browser's error; ``refused_hop`` names the outcome from the instance's
``NetworkPolicy`` instead. The proxy remains the only enforcement.
"""

from __future__ import annotations

from collections.abc import Sequence

from grenslan.network.errors import DestinationDenied
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import Issue

# Final statuses meaning access is restricted; the restriction is reported, never evaded.
RESTRICTION_STATUSES = frozenset({401, 403, 407, 429})


def status_issue(status: int) -> Issue | None:
    """The issue a final HTTP status adds to a navigation, or None for a status below 400."""
    if status in RESTRICTION_STATUSES:
        return Issue("access_restricted", f"the page answered HTTP {status}, which restricts access")
    if status >= 400:
        return Issue("retrieval_failed", f"the page answered HTTP {status}")
    return None


def refused_hop(policy: NetworkPolicy, urls: Sequence[str]) -> bool:
    """True when ``policy`` refuses any of ``urls``."""
    for url in urls:
        try:
            policy.check_url(url)
        except DestinationDenied:
            return True
    return False


def remaining(deadline_monotonic: float, cap_s: float, now: float) -> float:
    """Seconds left until ``deadline_monotonic``, at most ``cap_s`` and never negative."""
    return max(0.0, min(deadline_monotonic - now, cap_s))
