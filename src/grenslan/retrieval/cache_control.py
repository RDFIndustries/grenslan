"""The ``no-store`` directive of a response's ``Cache-Control`` (TC-062 Freshness, PC-067).

``web_open`` reuses a kept answer by freshness ``default`` only when the
response it was made from did not carry ``no-store``. No other caching
directive is consulted.
"""

from __future__ import annotations


def is_no_store(value: str | None) -> bool:
    """Whether a ``Cache-Control`` value holds the ``no-store`` directive, compared without regard to case.

    Directives are separated by commas; a directive's argument, after ``=``, is not a directive, so
    ``x="no-store"`` does not count.
    """
    if not value:
        return False
    return any(part.strip().lower() == "no-store" for part in value.split(","))
