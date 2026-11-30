"""The ``crossref`` search provider: publication and DOI metadata from the Crossref REST API.

- Endpoint: ``https://api.crossref.org/works`` (``endpoint.url`` may name
  another base). Crossref takes queries only by GET, so the query appears in
  the request URL sent to Crossref.
- Query: Crossref's free-text ``query``, in its relevance order.
- ``date_from`` and ``date_to`` are applied by Crossref to the publication
  date (``from-pub-date``, ``until-pub-date``).
- ``adapter_settings.mailto``: optional. An operator contact address that
  places requests in Crossref's "polite" pool. It is operator configuration,
  never derived from a consumer.
- Pacing: at least 1 second apart in the public pool and 334 ms with
  ``mailto``, one at a time, per Crossref's published limits for list
  queries.
- No credential is used.

The record carries Crossref metadata: title, authors, publication date, DOI,
container (journal) title, work type, publisher, licence URL and the first
part of the abstract when deposited. Abstracts may be copyrighted by their
publishers or authors.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from grenslan.discovery.api import (
    MAX_EXCERPT_CHARS,
    MAX_PAGE,
    ApiFailure,
    ApiSearchProvider,
    CallScope,
    OutboundFetcher,
    Pacer,
    base_url,
    http_url,
    interval_schema,
    interval_seconds,
    iso_date,
    json_object,
    next_offset,
    offset_of,
    refuse_credential,
    require_external_disclosure,
    require_scope_admits,
    text,
)
from grenslan.providers.contract import ConstraintDisposition, Discovery, Issue, Metadata, SearchRequest
from grenslan.providers.registry import Implementation, InstanceSettings

IMPLEMENTATION_ID = "crossref"
MANIFEST = Path(__file__).with_name("crossref.manifest.json")
DEFAULT_BASE = "https://api.crossref.org"
PUBLIC_INTERVAL_MS = 1000
POLITE_INTERVAL_MS = 334
SELECT = "DOI,URL,title,author,container-title,issued,type,publisher,abstract,license"
_MARKUP = re.compile(r"<[^>]*>")

SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "mailto": {"type": "string", "pattern": "^[^@\\s,&=?#]{1,64}@[^@\\s,&=?#]{1,190}$"},
        "min_interval_ms": interval_schema(POLITE_INTERVAL_MS),
    },
}


def _published(work: dict[str, Any]) -> str | None:
    issued = work.get("issued")
    parts = issued.get("date-parts") if isinstance(issued, dict) else None
    if not isinstance(parts, list) or not parts or not isinstance(parts[0], list):
        return None
    return iso_date(*parts[0][:3]) if parts[0] else None


def _first(value: Any) -> str | None:
    return text(value[0]) if isinstance(value, list) and value else None


def _work(rank: int, work: Any) -> Discovery | None:
    if not isinstance(work, dict):
        return None
    url = http_url(work.get("URL"))
    if url is None:
        return None
    authors = tuple(
        name
        for name in (
            text(" ".join(part for part in (person.get("given"), person.get("family")) if isinstance(part, str)))
            or text(person.get("name"))
            for person in work.get("author", ())
            if isinstance(person, dict)
        )
        if name
    )
    category_metadata: list[tuple[str, str]] = []
    for name, value in (
        ("doi", text(work.get("DOI"))),
        ("journal", _first(work.get("container-title"))),
        ("publication_type", text(work.get("type"))),
        (
            "license",
            next((http_url(entry.get("URL")) for entry in work.get("license", ()) if isinstance(entry, dict)), None),
        ),
    ):
        if value is not None:
            category_metadata.append((name, value))
    abstract = work.get("abstract")
    snippet = text(_MARKUP.sub(" ", abstract), MAX_EXCERPT_CHARS) if isinstance(abstract, str) else None
    return Discovery(
        original_rank=rank,
        url=url,
        title=_first(work.get("title")),
        snippet=snippet,
        organization=text(work.get("publisher")),
        category_metadata=tuple(category_metadata),
        metadata=Metadata(authors=authors, published_at=_published(work)),
    )


class CrossrefProvider(ApiSearchProvider):
    implementation_id = IMPLEMENTATION_ID
    constraints = ("date_from", "date_to")
    limitations = (
        "The query is sent to Crossref in the request URL.",
        "Dates are applied to the publication date Crossref holds, which may be a year or month only.",
        "Abstracts are present only when deposited, may be copyrighted, and are passed on as an excerpt.",
    )

    def __init__(self, *, mailto: str | None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._mailto = mailto

    async def query(
        self, request: SearchRequest, scope: CallScope
    ) -> tuple[list[Discovery], list[ConstraintDisposition], str | None, tuple[Issue, ...]]:
        offset = offset_of(request.continuation)
        asked = min(request.max_results, MAX_PAGE)
        parameters: list[tuple[str, str]] = [
            ("query", request.query),
            ("rows", str(asked)),
            ("offset", str(offset)),
            ("select", SELECT),
        ]
        filters: list[str] = []
        dispositions: list[ConstraintDisposition] = []
        for name, field, value in (
            ("date_from", "from-pub-date", request.date_from),
            ("date_to", "until-pub-date", request.date_to),
        ):
            if value is not None:
                filters.append(f"{field}:{value}")
                dispositions.append(ConstraintDisposition(name, "provider_applied", "on the publication date"))
        if filters:
            parameters.append(("filter", ",".join(filters)))
        if self._mailto is not None:
            parameters.append(("mailto", self._mailto))
        reply = await self.call(
            "GET", "/works?" + urlencode(parameters), scope, headers=(("Accept", "application/json"),)
        )
        data = json_object(reply)
        message = data.get("message")
        if data.get("status") != "ok" or not isinstance(message, dict) or not isinstance(message.get("items"), list):
            raise ApiFailure("provider_unavailable", "Crossref returned an unexpected response")
        works = message["items"]
        total = message.get("total-results")
        items = [found for rank, work in enumerate(works, start=offset + 1) if (found := _work(rank, work))]
        continuation = next_offset(offset, len(works), asked, total if isinstance(total, int) else None)
        return items, dispositions, continuation, ()


def create(instance: InstanceSettings) -> CrossrefProvider:
    refuse_credential(instance)
    require_external_disclosure(instance)
    base = base_url(instance, DEFAULT_BASE)
    policy = require_scope_admits(instance, base)
    adapter = instance.settings.get("adapter_settings", {})
    mailto = adapter.get("mailto")
    return CrossrefProvider(
        base=base,
        categories=("academic",),
        fetcher=OutboundFetcher(
            policy, max_bytes=int(instance.limits["max_download_bytes"]), resolver=instance.resolver
        ),
        pacer=Pacer(interval_seconds(adapter, POLITE_INTERVAL_MS if mailto else PUBLIC_INTERVAL_MS)),
        mailto=mailto,
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="search",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
