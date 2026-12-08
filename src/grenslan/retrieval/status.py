"""The shared mapping from a final HTTP status to an issue, the retry timing for retrieval, and the words the
core uses for a structural page fact.

Direct HTTP retrieval, browser renders in ``web_open`` and ``browser_navigate`` all turn a
final status into an issue through this module (TC-062, PC-067).
"""

from __future__ import annotations

import email.utils
import random
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from grenslan.providers.contract import Issue, IssueCode

RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
REFUSED_BODY_STATUSES = frozenset({401, 403, 407, 429})
DEFAULT_INSPECT_BYTES = 65536

BACKOFF_BASE_S = 0.25
BACKOFF_CAP_S = 4.0
RETRY_AFTER_SPREAD = 0.10

_HTTP_REFUSALS: dict[int, tuple[IssueCode, str]] = {
    401: ("unauthorized", "the source requires authentication"),
    403: ("access_restricted", "the source refused access"),
    407: ("access_restricted", "the source requires proxy authentication"),
}
_MAX_DELTA_DIGITS = 10
_RATE_LIMITED = "the source is limiting the rate of requests"

# The message of the issue the core builds when a browser provider reports that it could not determine whether a
# page has content in closed shadow roots (``Observation.shadow_roots_undetermined``, PC-067).
UNDETERMINED_MESSAGE = "whether the page has content in shadow roots could not be determined"


def http_status_issue(status: int, *, retry_after_ms: int | None = None) -> Issue | None:
    """The issue for a final status on the HTTP route, or None for a status below 400."""
    return _status_issue(status, retry_after_ms, browser=False)


def page_status_issue(status: int, *, retry_after_ms: int | None = None) -> Issue | None:
    """The issue for the final status of a browser-loaded page, or None for a status below 400."""
    return _status_issue(status, retry_after_ms, browser=True)


def _status_issue(status: int, retry_after_ms: int | None, *, browser: bool) -> Issue | None:
    if status < 400:
        return None
    if status == 429:
        return Issue("rate_limited", _RATE_LIMITED, retryable=True, retry_after_ms=retry_after_ms)
    if status in _HTTP_REFUSALS:
        code, message = _HTTP_REFUSALS[status]
        if browser:
            message = f"the page answered HTTP {status}, which restricts access"
        return Issue(code, message, retry_after_ms=retry_after_ms)
    return Issue(
        "retrieval_failed",
        f"the page answered HTTP {status}",
        retryable=status in RETRYABLE_STATUSES,
        retry_after_ms=retry_after_ms,
    )


def retry_delay_s(
    attempt: int,
    *,
    retry_after_ms: int | None,
    remaining_s: float,
    rng: Callable[[], float] = random.random,
) -> float | None:
    """The pause before retry ``attempt`` (0 for the first), or None when no retry fits the deadline.

    A Retry-After is honoured: the pause is that time plus a random spread of 0 to 10% of it, so it is
    never shorter than the source asked, and it is clipped to the remaining time. When the Retry-After
    is not shorter than the remaining time there is no retry. Without one, the pause is drawn uniformly
    from [0, min(4 s, 250 ms * 2^attempt, remaining time)). Whether to retry never depends on the random
    draw: only a Retry-After that does not fit, or no time left, gives None. Callers still re-check the
    deadline before starting an attempt.
    """
    if remaining_s <= 0:
        return None
    if retry_after_ms is not None and retry_after_ms >= 0:
        asked = retry_after_ms / 1000
        if asked >= remaining_s:
            return None
        return min(max(asked, asked * (1 + RETRY_AFTER_SPREAD * rng())), remaining_s)
    ceiling = min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** min(max(attempt, 0), 16), remaining_s)
    return float(rng() * ceiling)


def parse_retry_after_ms(headers: Mapping[str, str], *, now: datetime) -> int | None:
    """A Retry-After header in milliseconds, from delta-seconds or an HTTP date.

    A value that is absent, unparseable, negative or already past counts as absent. ``now`` must be
    timezone-aware.
    """
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return int(value) * 1000 if len(value) <= _MAX_DELTA_DIGITS else None
    try:
        moment = email.utils.parsedate_to_datetime(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        milliseconds = int((moment - now).total_seconds() * 1000)
    except TypeError, ValueError, OverflowError:
        return None
    return milliseconds if milliseconds >= 0 else None


def retried_condition(n: int) -> str:
    """The retrieval condition recording that the answer came after ``n`` retries."""
    return f"retried:{n}"
