"""Classification helpers for browser navigation: final statuses, refused hops and the navigation deadline."""

from __future__ import annotations

import time

import pytest

from grenslan.browser.navigation import RESTRICTION_STATUSES, refused_hop, remaining, status_issue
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
