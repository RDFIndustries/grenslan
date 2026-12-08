"""Classification helpers for browser navigation: final statuses, refused hops and the navigation deadline."""

from __future__ import annotations

import time

import pytest

from grenslan.browser.navigation import (
    RESTRICTION_STATUSES,
    describes_status,
    refused,
    refused_hop,
    remaining,
    status_issue,
)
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


@pytest.mark.parametrize("status", [401, 403, 407, 429])
def test_restriction_statuses_are_access_restricted(status: int) -> None:
    assert status in RESTRICTION_STATUSES
    issue = status_issue(status)
    assert issue is not None
    assert issue.code == "access_restricted"


@pytest.mark.parametrize("status", [400, 404, 410, 500, 503])
def test_other_error_statuses_name_the_status(status: int) -> None:
    issue = status_issue(status)
    assert issue is not None
    assert issue.code == "retrieval_failed"
    assert str(status) in issue.message


@pytest.mark.parametrize("status", [200, 204, 304, 399])
def test_success_and_redirect_statuses_have_no_issue(status: int) -> None:
    assert status_issue(status) is None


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


@pytest.mark.parametrize("status", [401, 403, 404, 407, 429, 500, 503])
def test_describes_status_recognizes_each_status_issue(status: int) -> None:
    issue = status_issue(status)
    assert issue is not None
    assert describes_status(issue.code, issue.message)


def test_describes_status_recognizes_no_other_issue() -> None:
    assert not describes_status("access_restricted", "the source refused access")
    assert not describes_status("timeout", "the page did not become ready before the deadline")
    assert not describes_status("retrieval_failed", "the page answered HTTP 503, which restricts access")
