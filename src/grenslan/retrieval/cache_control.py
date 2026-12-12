"""The ``no-store`` and ``private`` directives of a response's ``Cache-Control`` (TC-062 Freshness, PC-067).

``web_open`` reuses a kept answer by freshness ``default`` only when the
response it was made from did not carry ``no-store``, and shares it with
another context only when that response was not private to its visitor,
which ``private`` is one sign of. No other caching directive is consulted.
"""

from __future__ import annotations

from collections.abc import Iterable

from grenslan.retrieval.challenges import is_signal_header_value


def is_no_store(value: str | None) -> bool:
    """Whether a ``Cache-Control`` value holds the ``no-store`` directive, compared without regard to case.

    Directives are separated by commas; a directive's argument, after ``=``, is not a directive, so
    ``x="no-store"`` does not count.
    """
    if not value:
        return False
    return any(part.strip().lower() == "no-store" for part in value.split(","))


def _directives(value: str) -> list[str]:
    return [part.split("=", 1)[0].strip().lower() for part in value.split(",")]


def is_private(value: str | None) -> bool:
    """Whether a ``Cache-Control`` value holds the ``private`` directive, with or without field names, compared
    without regard to case.

    ``x="private"`` does not count: the text after ``=`` is an argument, not a directive.
    """
    if not value:
        return False
    return "private" in _directives(value)


def is_private_response(headers: Iterable[tuple[str, str]]) -> bool:
    """Whether a response is private to its visitor, given every header line as (name, value) pairs (PC-067).

    It is when its ``Cache-Control`` lines, joined with ", ", hold ``private`` or are too long or unprintable to
    report, so that what they say cannot be told, or when it carries a ``Set-Cookie`` header and its
    ``Cache-Control`` does not hold ``public``. A site that marks a response ``public`` declares it fit for a shared
    cache, as a CDN would serve it, even when it also sets a cookie (often one for bot management on every response).
    """
    lines = [(name.lower(), value) for name, value in headers]
    cache_control = ", ".join(value for name, value in lines if name == "cache-control")
    if cache_control and (not is_signal_header_value(cache_control) or is_private(cache_control)):
        return True
    sets_cookie = any(name == "set-cookie" for name, _ in lines)
    return sets_cookie and "public" not in _directives(cache_control)
