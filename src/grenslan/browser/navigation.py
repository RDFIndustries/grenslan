"""How a browser navigation is classified: final statuses, refused hops and the navigation deadline.

These helpers are kept apart from Playwright so they can be tested without a
browser. The egress proxy inside the worker answers every failed tunnel the
same way to Chromium, so a refusal cannot be told from a network failure by the
browser's error; ``refused_hop`` names the outcome from the instance's
``NetworkPolicy`` instead. The proxy remains the only enforcement.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence

from grenslan.network.errors import DestinationDenied
from grenslan.network.policy import NetworkPolicy, parse_origin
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


def refused(policy: NetworkPolicy, url: str) -> bool:
    """True when ``policy`` refuses ``url``, judging an IP-literal host by its address too.

    ``check_url`` admits any host on port 443 under the public web, so a
    literal such as ``https://127.0.0.1/`` passes it; the connection would
    still be refused for its address. A literal is held to the address rule a
    connection to it would get. Host names are not resolved, so a name that
    resolves to a prohibited address is not refused here; the egress proxy
    refuses its connection.
    """
    try:
        policy.check_url(url)
        _, host, port = parse_origin(url)
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return False
        return not NetworkPolicy.address_allowed(address, policy.connection_rule(host, port))
    except DestinationDenied:
        return True


def refused_hop(policy: NetworkPolicy, urls: Sequence[str]) -> bool:
    """True when ``policy`` refuses any of ``urls``."""
    return any(refused(policy, url) for url in urls)


def remaining(deadline_monotonic: float, cap_s: float, now: float) -> float:
    """Seconds left until ``deadline_monotonic``, at most ``cap_s`` and never negative."""
    return max(0.0, min(deadline_monotonic - now, cap_s))
