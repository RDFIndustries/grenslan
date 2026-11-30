"""The ``arxiv`` search provider: scientific and technical preprints from the arXiv API.

- Endpoint: ``https://export.arxiv.org/api/query`` (``endpoint.url`` may name
  another base, such as a mirror the operator approves). The query is sent by
  POST, so it does not appear in URLs.
- Query: the terms of the query are combined with ``AND`` across all fields
  (``all:term``). arXiv field prefixes and operators in the query are treated
  as ordinary text. Results are in arXiv's relevance order.
- ``date_from`` and ``date_to`` are applied by arXiv to the submission date.
- Pacing: one request at a time, at least 3 seconds apart, as the arXiv API
  terms require (``adapter_settings.min_interval_ms`` may lengthen it).
- No credential is used.

The record carries arXiv's descriptive metadata (CC0): title, authors, the
first part of the abstract, the submission date, the arXiv identifier, and the
DOI and journal reference when the authors supplied them. The e-print itself
is not retrieved or stored; the record links to its abstract page.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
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
    next_offset,
    offset_of,
    refuse_credential,
    request_date,
    require_external_disclosure,
    require_scope_admits,
    text,
)
from grenslan.providers.contract import ConstraintDisposition, Discovery, Issue, Metadata, SearchRequest
from grenslan.providers.registry import Implementation, InstanceSettings

IMPLEMENTATION_ID = "arxiv"
MANIFEST = Path(__file__).with_name("arxiv.manifest.json")
DEFAULT_BASE = "https://export.arxiv.org"
MIN_INTERVAL_MS = 3000
ACKNOWLEDGEMENT = "Thank you to arXiv for use of its open access interoperability."

ATOM = "{http://www.w3.org/2005/Atom}"
OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
ARXIV = "{http://arxiv.org/schemas/atom}"
_TERM = re.compile(r"[^\W_]+(?:[.'-][^\W_]+)*")
_FORBIDDEN_XML = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)

SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"min_interval_ms": interval_schema(MIN_INTERVAL_MS)},
}


def parse_xml(body: bytes) -> ElementTree.Element:
    """Parse a provider's XML, refusing document types and entity declarations."""
    try:
        document = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ApiFailure("provider_unavailable", "the provider returned XML that is not UTF-8") from None
    if _FORBIDDEN_XML.search(document):
        raise ApiFailure("provider_unavailable", "the provider returned XML with a document type declaration")
    try:
        return ElementTree.fromstring(document)  # noqa: S314 - DTDs and entities are refused above
    except ElementTree.ParseError:
        raise ApiFailure("provider_unavailable", "the provider returned XML that cannot be parsed") from None


def search_query(request: SearchRequest) -> tuple[str, list[ConstraintDisposition]]:
    terms = _TERM.findall(request.query)
    if not terms:
        raise ApiFailure("invalid_request", "the query has no terms arXiv can search for")
    clauses = [f"all:{term}" for term in terms[:32]]
    dispositions: list[ConstraintDisposition] = []
    start, end = request_date(request.date_from), request_date(request.date_to)
    if start is not None or end is not None:
        low = f"{start:%Y%m%d}0000" if start is not None else "199101010000"
        high = f"{end:%Y%m%d}2359" if end is not None else "299912312359"
        clauses.append(f"submittedDate:[{low} TO {high}]")
        for name, bound in (("date_from", start), ("date_to", end)):
            if bound is not None:
                dispositions.append(ConstraintDisposition(name, "provider_applied", "on the submission date"))
    return " AND ".join(clauses), dispositions


def _entry(rank: int, entry: ElementTree.Element) -> Discovery | None:
    identifier = text(entry.findtext(f"{ATOM}id"))
    page = next(
        (
            http_url(link.get("href"))
            for link in entry.findall(f"{ATOM}link")
            if link.get("rel") == "alternate" and http_url(link.get("href"))
        ),
        None,
    ) or http_url(identifier)
    if page is None:
        return None
    authors = tuple(
        name for name in (text(author.findtext(f"{ATOM}name")) for author in entry.findall(f"{ATOM}author")) if name
    )
    category_metadata: list[tuple[str, str]] = []
    if identifier is not None and "/abs/" in identifier:
        category_metadata.append(("identifier", "arXiv:" + identifier.split("/abs/", 1)[1]))
    doi = text(entry.findtext(f"{ARXIV}doi"))
    if doi is not None:
        category_metadata.append(("doi", doi))
    journal = text(entry.findtext(f"{ARXIV}journal_ref"))
    if journal is not None:
        category_metadata.append(("journal", journal))
    return Discovery(
        original_rank=rank,
        url=page,
        title=text(entry.findtext(f"{ATOM}title")),
        snippet=text(entry.findtext(f"{ATOM}summary"), MAX_EXCERPT_CHARS),
        category_metadata=tuple(category_metadata),
        metadata=Metadata(authors=authors, published_at=text(entry.findtext(f"{ATOM}published"))),
    )


class ArxivProvider(ApiSearchProvider):
    implementation_id = IMPLEMENTATION_ID
    constraints = ("date_from", "date_to")
    limitations = (
        ACKNOWLEDGEMENT,
        "Query terms are combined with AND across all fields; arXiv query syntax is treated as text.",
        "Dates are applied to the submission date of the first version.",
        "Requests are paced to one every 3 seconds, so concurrent searches wait or time out.",
        "Records carry metadata and an abstract excerpt; e-prints are not retrieved.",
    )

    async def query(
        self, request: SearchRequest, scope: CallScope
    ) -> tuple[list[Discovery], list[ConstraintDisposition], str | None, tuple[Issue, ...]]:
        offset = offset_of(request.continuation)
        terms, dispositions = search_query(request)
        asked = min(request.max_results, MAX_PAGE)
        form = urlencode(
            {
                "search_query": terms,
                "start": offset,
                "max_results": asked,
                "sortBy": "relevance",
                "sortOrder": "descending",
            }
        ).encode("ascii")
        reply = await self.call(
            "POST",
            "/api/query",
            scope,
            headers=(("Content-Type", "application/x-www-form-urlencoded"), ("Accept", "application/atom+xml")),
            body=form,
        )
        feed = parse_xml(reply.body)
        if feed.tag != f"{ATOM}feed":
            raise ApiFailure("provider_unavailable", "arXiv returned an unexpected response")
        entries = feed.findall(f"{ATOM}entry")
        if any("/api/errors" in (entry.findtext(f"{ATOM}id") or "") for entry in entries):
            raise ApiFailure("invalid_request", "arXiv could not process the query")
        total_text = (feed.findtext(f"{OPENSEARCH}totalResults") or "").strip()
        total = int(total_text) if total_text.isdigit() else None
        items = [found for rank, entry in enumerate(entries, start=offset + 1) if (found := _entry(rank, entry))]
        return items, dispositions, next_offset(offset, len(entries), asked, total), ()


def create(instance: InstanceSettings) -> ArxivProvider:
    refuse_credential(instance)
    require_external_disclosure(instance)
    base = base_url(instance, DEFAULT_BASE)
    policy = require_scope_admits(instance, base)
    adapter = instance.settings.get("adapter_settings", {})
    return ArxivProvider(
        base=base,
        categories=("academic", "technical"),
        fetcher=OutboundFetcher(
            policy, max_bytes=int(instance.limits["max_download_bytes"]), resolver=instance.resolver
        ),
        pacer=Pacer(interval_seconds(adapter, MIN_INTERVAL_MS)),
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="search",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
