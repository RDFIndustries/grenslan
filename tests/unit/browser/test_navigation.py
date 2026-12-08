"""Classification helpers for browser navigation: refused hops and the navigation deadline."""

from __future__ import annotations

import time

import pytest

from grenslan.browser import navigation
from grenslan.browser.navigation import refused, refused_hop, remaining
from grenslan.network.policy import NetworkPolicy

ALLOWED = "https://allowed.test:8443/page"
POLICY = NetworkPolicy.from_scope(
    {
        "destinations": [{"scheme": "https", "host": "allowed.test", "port": 8443}],
        "public_web": False,
        "allow_outbound_http": False,
    },
    retrieval=True,
)
PUBLIC_WEB = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": True, "allow_outbound_http": False}, retrieval=True
)
PRIVATE_LISTED = NetworkPolicy.from_scope(
    {
        "destinations": [{"scheme": "https", "host": "10.0.0.5", "port": 443, "allow_private_address": True}],
        "public_web": True,
        "allow_outbound_http": False,
    },
    retrieval=True,
)


def test_navigation_maps_no_status_to_an_issue() -> None:
    """A browser provider reports a page's status only as a fact; the core's shared mapping turns it into an issue
    (PC-067), so this module offers none of its own."""
    assert not hasattr(navigation, "status_issue")
    assert not hasattr(navigation, "describes_status")
    assert not hasattr(navigation, "RESTRICTION_STATUSES")


def test_a_refused_hop_anywhere_in_the_chain_is_found() -> None:
    assert refused_hop(POLICY, [ALLOWED, "https://127.0.0.1/"]) is True
    assert refused_hop(POLICY, ["https://127.0.0.1/", ALLOWED]) is True
    assert refused_hop(POLICY, [ALLOWED]) is False
    assert refused_hop(POLICY, []) is False


def test_remaining_is_capped_by_the_navigation_timeout() -> None:
    now = time.monotonic()
    assert remaining(now + 100, 30, now) == 30
    assert remaining(now + 5, 30, now) == 5
    assert remaining(now - 1, 30, now) == 0


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/",
        "https://10.0.0.5/",
        "https://169.254.169.254/",
        "https://[::1]/",
        "https://[::ffff:127.0.0.1]/",
    ],
)
def test_a_non_public_address_literal_is_refused_under_the_public_web(url: str) -> None:
    assert refused(PUBLIC_WEB, url) is True
    assert refused_hop(PUBLIC_WEB, [url]) is True


@pytest.mark.parametrize("url", ["https://93.184.215.14/", "https://example.com/"])
def test_a_public_address_literal_or_host_name_is_admitted_under_the_public_web(url: str) -> None:
    assert refused(PUBLIC_WEB, url) is False
    assert refused_hop(PUBLIC_WEB, [url]) is False


def test_a_listed_private_destination_literal_is_admitted() -> None:
    assert refused(PRIVATE_LISTED, "https://10.0.0.5/") is False
    assert refused(PRIVATE_LISTED, "https://10.0.0.6/") is True


def test_a_url_outside_the_scope_is_refused() -> None:
    assert refused(POLICY, "https://example.com/") is True
    assert refused(PUBLIC_WEB, "https://example.com:8443/") is True
