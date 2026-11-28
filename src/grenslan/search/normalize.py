"""Provider discoveries to public discovery records (TC-010, PC-012, PC-058).

Only facts the provider supplied are carried over; anything missing stays
absent. Category metadata is limited to the names the public schema accepts,
with their schema types; other provider fields are dropped, never passed
through. A thumbnail is not an artifact until it has been acquired, so none
is reported at discovery.

One internal convention: a provider may list every upstream engine that
returned a result as the category metadata field ``upstream_engines``
(comma-separated). It becomes one attribution per engine and is not
published as metadata.
"""

from __future__ import annotations

import datetime
from typing import Any

from grenslan.providers.contract import Discovery
from grenslan.search.ranking import Candidate
from grenslan.search.urls import UrlCleaner, comparison_key

UPSTREAM_ENGINES = "upstream_engines"

_CATEGORY_METADATA: dict[str, type | tuple[type, ...]] = {
    "doi": str,
    "identifier": str,
    "repository": str,
    "journal": str,
    "publication_type": str,
    "license": str,
    "location": str,
    "price": (int, float),
    "currency": str,
}


def publication_date(value: str | None) -> datetime.date | None:
    """The calendar date of an ISO 8601 date or date-time; ``None`` if there is none."""
    if value is None or len(value) < 10:
        return None
    rest = value[10:]
    if rest and rest[0] not in "T ":
        return None
    try:
        return datetime.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _text(value: str | None) -> str | None:
    return value if value is not None and value.strip() else None


def _category_metadata(discovery: Discovery) -> tuple[dict[str, Any], tuple[str, ...]]:
    published: dict[str, Any] = {}
    engines: tuple[str, ...] = ()
    for name, value in discovery.category_metadata:
        if name == UPSTREAM_ENGINES and isinstance(value, str):
            engines = tuple(engine for engine in (part.strip() for part in value.split(",")) if engine)
            continue
        kind = _CATEGORY_METADATA.get(name)
        if kind is None or isinstance(value, bool) or not isinstance(value, kind):
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if name == "price" and value < 0:  # type: ignore[operator]
            continue
        published[name] = value
    if discovery.license is not None and _text(discovery.license) and "license" not in published:
        published["license"] = discovery.license
    return published, engines


def candidate(provider: str, discovery: Discovery, cleaner: UrlCleaner) -> Candidate | None:
    """The public form of one discovery, or ``None`` when it has no usable web URL."""
    url = discovery.url or discovery.source_page_url
    if url is None:
        return None
    cleaned = cleaner.clean(url)
    key = comparison_key(cleaned)
    if key is None:
        return None
    record: dict[str, Any] = {"url": cleaned}
    metadata = discovery.metadata
    title = _text(discovery.title) or (_text(metadata.title) if metadata is not None else None)
    if title is not None:
        record["title"] = title
    if discovery.snippet is not None:
        record["snippet"] = discovery.snippet
    published = publication_date(metadata.published_at) if metadata is not None else None
    if published is not None:
        record["published_at"] = published.isoformat()
    if metadata is not None:
        authors = [author for author in metadata.authors if _text(author)]
        if authors:
            record["author"] = authors
    if _text(discovery.organization):
        record["organization"] = discovery.organization
    if _text(discovery.media_type):
        record["media_type"] = discovery.media_type
    category_metadata, extra_engines = _category_metadata(discovery)
    if category_metadata:
        record["category_metadata"] = category_metadata
    primary = _text(discovery.upstream_engine)
    engines = tuple(dict.fromkeys([*([primary] if primary else []), *sorted(extra_engines)]))
    return Candidate(key, provider, discovery.original_rank, engines, record, published)
