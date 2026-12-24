"""A browser worker's egress allowance, renewed for each action.

The proxy's byte budget is an allowance: ``renew`` makes what is left exactly
the given number of bytes, whatever was spent before, so a session can make
several large downloads over its life while one action can still spend no
more than the allowance it was given. These tests open no connection; the
bytes spent are set as the relays record them.
"""

from __future__ import annotations

import pytest
from outbound_fixtures import StaticResolver

from grenslan.network.browser_proxy import BrowserEgressProxy
from grenslan.network.egress_proxy import _Refused
from grenslan.network.policy import NetworkPolicy

pytestmark = pytest.mark.gate("R-G14")

POLICY = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": False, "allow_outbound_http": False}, retrieval=True
)


def proxy(max_bytes: int = 1000) -> BrowserEgressProxy:
    return BrowserEgressProxy(
        POLICY,
        resolver=StaticResolver({}),
        connect_timeout=1,
        idle_timeout=1,
        max_tunnels=1,
        max_bytes=max_bytes,
        worker_id="worker-1",
    )


def spend(subject: BrowserEgressProxy, *, returned: int, sent: int) -> None:
    """Record bytes as spent the way the relays count them, in both directions."""
    subject._returned += returned
    subject._sent += sent


def test_renew_resets_the_remaining_allowance() -> None:
    subject = proxy(1000)
    spend(subject, returned=60, sent=40)
    assert subject.bytes_remaining == 900
    subject.renew(500)
    assert subject.bytes_remaining == 500
    with pytest.raises(ValueError, match="allowance"):
        subject.renew(-1)
    assert subject.bytes_remaining == 500


def test_bytes_spent_after_a_renewal_count_against_the_new_allowance() -> None:
    subject = proxy(1000)
    spend(subject, returned=1000, sent=0)
    assert subject.bytes_remaining == 0
    subject.renew(300)
    spend(subject, returned=200, sent=50)
    assert subject.bytes_remaining == 50
    # The totals keep counting across renewals; only what is left is reset.
    assert (subject.bytes_returned, subject.bytes_sent) == (1200, 50)


def test_a_renewal_can_also_shrink_what_is_left() -> None:
    subject = proxy(1000)
    subject.renew(0)
    assert subject.bytes_remaining == 0
    with pytest.raises(_Refused) as refused:
        subject._check_budget("http", "plain.test", 80)
    assert refused.value.status == 403
