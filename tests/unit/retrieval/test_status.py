from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from grenslan.retrieval import status

RESTRICTED = "the page answered HTTP {}, which restricts access"
LIMITING = "the source is limiting the rate of requests"
NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("code", "http_words", "browser_words", "retryable"),
    [
        (401, ("unauthorized", "the source requires authentication"), RESTRICTED.format(401), False),
        (403, ("access_restricted", "the source refused access"), RESTRICTED.format(403), False),
        (407, ("access_restricted", "the source requires proxy authentication"), RESTRICTED.format(407), False),
        (429, ("rate_limited", "the source is limiting the rate of requests"), LIMITING, True),
        (404, ("retrieval_failed", "the page answered HTTP 404"), "the page answered HTTP 404", False),
        (410, ("retrieval_failed", "the page answered HTTP 410"), "the page answered HTTP 410", False),
        (408, ("retrieval_failed", "the page answered HTTP 408"), "the page answered HTTP 408", True),
        (503, ("retrieval_failed", "the page answered HTTP 503"), "the page answered HTTP 503", True),
    ],
)  # fmt: skip
def test_status_mapping_table(code: int, http_words: tuple[str, str], browser_words: str, retryable: bool) -> None:
    http = status.http_status_issue(code)
    page = status.page_status_issue(code)
    assert http is not None
    assert page is not None
    assert (http.code, http.message) == http_words
    assert page.code == http.code
    assert page.message == browser_words
    assert http.retryable is retryable
    assert page.retryable is retryable
    assert http.retry_after_ms is None


@pytest.mark.parametrize("code", [100, 200, 204, 301, 304, 399])
def test_statuses_below_400_have_no_issue(code: int) -> None:
    assert status.http_status_issue(code) is None
    assert status.page_status_issue(code) is None


@pytest.mark.parametrize("code", [401, 403, 407, 429, 500, 503])
def test_status_issue_carries_retry_after_when_known(code: int) -> None:
    http = status.http_status_issue(code, retry_after_ms=1500)
    page = status.page_status_issue(code, retry_after_ms=1500)
    assert http is not None
    assert page is not None
    assert http.retry_after_ms == 1500
    assert page.retry_after_ms == 1500


def test_429_carries_retry_after() -> None:
    issue = status.http_status_issue(429, retry_after_ms=30000)
    assert issue is not None
    assert (issue.code, issue.retryable, issue.retry_after_ms) == ("rate_limited", True, 30000)


def test_constants() -> None:
    assert sorted(status.RETRYABLE_STATUSES) == [408, 425, 429, 500, 502, 503, 504]
    assert sorted(status.REFUSED_BODY_STATUSES) == [401, 403, 407, 429]
    assert status.DEFAULT_INSPECT_BYTES == 65536


def test_backoff_is_bounded_and_jittered() -> None:
    top = lambda: 1.0  # noqa: E731
    low = lambda: 0.0  # noqa: E731
    assert status.retry_delay_s(0, retry_after_ms=None, remaining_s=60, rng=top) == 0.25
    assert status.retry_delay_s(1, retry_after_ms=None, remaining_s=60, rng=top) == 0.5
    assert status.retry_delay_s(5, retry_after_ms=None, remaining_s=60, rng=top) == 4.0
    assert status.retry_delay_s(100, retry_after_ms=None, remaining_s=60, rng=top) == 4.0
    assert status.retry_delay_s(5, retry_after_ms=None, remaining_s=60, rng=low) == 0.0
    assert status.retry_delay_s(5, retry_after_ms=None, remaining_s=60, rng=lambda: 0.5) == 2.0


def _fixed(draw: float) -> Callable[[], float]:
    return lambda: draw


def test_backoff_never_exceeds_the_remaining_time_and_is_never_refused_by_the_draw() -> None:
    for draw in (0.0, 0.5, 0.999999):
        pause = status.retry_delay_s(5, retry_after_ms=None, remaining_s=1.0, rng=_fixed(draw))
        assert pause is not None
        assert 0.0 <= pause < 1.0
    assert status.retry_delay_s(5, retry_after_ms=None, remaining_s=0.0, rng=lambda: 0.0) is None


def test_retry_after_adds_a_spread_and_is_never_shorter() -> None:
    assert status.retry_delay_s(0, retry_after_ms=10000, remaining_s=60, rng=lambda: 0.0) == 10.0
    assert status.retry_delay_s(0, retry_after_ms=10000, remaining_s=60, rng=lambda: 1.0) == pytest.approx(11.0)
    assert status.retry_delay_s(0, retry_after_ms=10000, remaining_s=60, rng=lambda: 0.5) == pytest.approx(10.5)


def test_retry_after_equal_to_remaining_gives_none() -> None:
    assert status.retry_delay_s(0, retry_after_ms=10000, remaining_s=10.0, rng=lambda: 0.0) is None


def test_retry_after_longer_than_remaining_gives_none() -> None:
    assert status.retry_delay_s(0, retry_after_ms=10001, remaining_s=10.0, rng=lambda: 0.0) is None


def test_spread_is_clipped_to_the_remaining_time_but_not_below_retry_after() -> None:
    assert status.retry_delay_s(0, retry_after_ms=10000, remaining_s=10.5, rng=lambda: 1.0) == 10.5
    assert status.retry_delay_s(0, retry_after_ms=10000, remaining_s=10.001, rng=lambda: 1.0) == 10.001


def test_negative_retry_after_counts_as_absent() -> None:
    assert status.retry_delay_s(0, retry_after_ms=-5, remaining_s=60, rng=lambda: 1.0) == 0.25


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0", 0), ("120", 120000), (" 7 ", 7000), ("Tue, 08 Dec 2026 12:00:30 GMT", 30000)],
)
def test_retry_after_forms(value: str, expected: int) -> None:
    assert status.parse_retry_after_ms({"Retry-After": value}, now=NOW) == expected


@pytest.mark.parametrize("value", ["Mon, 07 Dec 2026 12:00:00 GMT", "soon", "-5", "", "1.5", "12abc"])
def test_retry_after_http_date_and_garbage(value: str) -> None:
    assert status.parse_retry_after_ms({"retry-after": value}, now=NOW) is None


def test_retry_after_header_absent_or_name_case_differs() -> None:
    assert status.parse_retry_after_ms({}, now=NOW) is None
    assert status.parse_retry_after_ms({"RETRY-AFTER": "3"}, now=NOW) == 3000


def test_retried_condition() -> None:
    assert status.retried_condition(2) == "retried:2"


@pytest.mark.parametrize("value", ["9" * 5000, "12345678901", "99999999999999999999"])
def test_retry_after_oversized_digits_count_as_absent(value: str) -> None:
    assert status.parse_retry_after_ms({"Retry-After": value}, now=NOW) is None


def test_retry_after_ten_digits_is_accepted() -> None:
    assert status.parse_retry_after_ms({"Retry-After": "1234567890"}, now=NOW) == 1234567890000


def test_retry_after_date_without_a_zone_is_read_as_utc() -> None:
    assert status.parse_retry_after_ms({"Retry-After": "08 Dec 2026 12:00:10"}, now=NOW) == 10000


def test_retry_after_date_equal_to_now_is_zero() -> None:
    assert status.parse_retry_after_ms({"Retry-After": "Tue, 08 Dec 2026 12:00:00 GMT"}, now=NOW) == 0


def test_retry_after_out_of_range_date_counts_as_absent() -> None:
    assert status.parse_retry_after_ms({"Retry-After": "Tue, 08 Dec 99999 12:00:00 GMT"}, now=NOW) is None


def test_a_reserve_keeps_room_for_the_attempt_after_the_pause() -> None:
    # Without a Retry-After the draw stays below the room left once the reserve is set aside.
    for draw in (0.0, 0.5, 0.999999):
        pause = status.retry_delay_s(5, retry_after_ms=None, remaining_s=1.0, reserve_s=0.25, rng=_fixed(draw))
        assert pause is not None
        assert 0.0 <= pause < 0.75
    assert status.retry_delay_s(5, retry_after_ms=None, remaining_s=0.25, reserve_s=0.25, rng=lambda: 0.0) is None
    assert status.retry_delay_s(5, retry_after_ms=None, remaining_s=0.2, reserve_s=0.25, rng=lambda: 0.0) is None


def test_a_retry_after_needs_the_reserve_after_it() -> None:
    # One second asked, 1.2 s left: it fits the deadline but leaves no 0.25 s for the attempt, so no retry.
    assert status.retry_delay_s(0, retry_after_ms=1000, remaining_s=1.2, reserve_s=0.25, rng=lambda: 0.0) is None
    # 1.5 s left: the pause is the time asked plus its spread, clipped to the room but never below the time asked.
    assert status.retry_delay_s(0, retry_after_ms=1000, remaining_s=1.5, reserve_s=0.25, rng=lambda: 0.0) == 1.0
    assert status.retry_delay_s(0, retry_after_ms=1000, remaining_s=1.5, reserve_s=0.25, rng=lambda: 1.0) == (
        pytest.approx(1.1)
    )
    assert status.retry_delay_s(0, retry_after_ms=1000, remaining_s=1.3, reserve_s=0.25, rng=lambda: 1.0) == (
        pytest.approx(1.05)
    )


def test_a_negative_reserve_counts_as_none() -> None:
    assert status.retry_delay_s(0, retry_after_ms=None, remaining_s=60, reserve_s=-1.0, rng=lambda: 1.0) == 0.25
