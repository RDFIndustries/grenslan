"""The ``pubmed`` search provider: biomedical literature from PubMed through NCBI E-utilities.

- Endpoint: ``https://eutils.ncbi.nlm.nih.gov/entrez/eutils/`` (``endpoint.url``
  may name another base). Each search is an ESearch request for PubMed IDs in
  Best Match order, then an ESummary request for their records. Both are sent
  by POST, so the query and any API key stay out of URLs.
- ``date_from`` and ``date_to`` are applied by PubMed to the publication date
  (``datetype=pdat``).
- ``credential_ref``: optional NCBI API key, read from the secrets directory.
- ``adapter_settings.tool`` and ``email``: optional, and NCBI asks that both
  be registered with it. They identify the operator's deployment, never a
  consumer.
- Pacing: at least 334 ms apart (three requests a second) without a key and
  100 ms with one, one at a time, per NCBI's published limits.

The record carries the ESummary metadata: title, authors, publication date,
journal, publication types, PMID and DOI. Abstracts are not requested.
Software using E-utilities must make NCBI's disclaimer and copyright notice
evident to its users; see ``NCBI_NOTICE``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from grenslan.discovery.api import (
    MAX_PAGE,
    ApiFailure,
    ApiSearchProvider,
    CallScope,
    OutboundFetcher,
    Pacer,
    Reply,
    base_url,
    interval_schema,
    interval_seconds,
    iso_date,
    json_object,
    next_offset,
    offset_of,
    require_external_disclosure,
    require_scope_admits,
    text,
)
from grenslan.providers.contract import ConstraintDisposition, Discovery, Issue, Metadata, SearchRequest
from grenslan.providers.registry import Implementation, InstanceSettings

IMPLEMENTATION_ID = "pubmed"
MANIFEST = Path(__file__).with_name("pubmed.manifest.json")
DEFAULT_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
KEYLESS_INTERVAL_MS = 334
KEYED_INTERVAL_MS = 100
NCBI_NOTICE = (
    "PubMed results come from the National Library of Medicine through NCBI E-utilities. "
    "See NCBI's disclaimer and copyright notice: https://www.ncbi.nlm.nih.gov/home/about/policies/"
)
PAGE_URL = "https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
FORM = (("Content-Type", "application/x-www-form-urlencoded"), ("Accept", "application/json"))
_PMID = re.compile(r"^[1-9][0-9]{0,11}$")
_SORT_DATE = re.compile(r"^([0-9]{4})/([0-9]{2})/([0-9]{2})")

SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "tool": {"type": "string", "pattern": "^[A-Za-z0-9_.-]{1,64}$"},
        "email": {"type": "string", "pattern": "^[^@\\s,&=?#]{1,64}@[^@\\s,&=?#]{1,190}$"},
        "min_interval_ms": interval_schema(KEYED_INTERVAL_MS),
    },
}


def _published(summary: dict[str, Any]) -> str | None:
    match = _SORT_DATE.match(summary.get("sortpubdate") or "") if isinstance(summary.get("sortpubdate"), str) else None
    if match is None:
        return None
    return iso_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _summary(rank: int, pmid: str, summary: Any) -> Discovery | None:
    if not isinstance(summary, dict) or "error" in summary:
        return None
    authors = tuple(
        name
        for name in (text(author.get("name")) for author in summary.get("authors", ()) if isinstance(author, dict))
        if name
    )
    category_metadata: list[tuple[str, str]] = [("identifier", f"PMID:{pmid}")]
    doi = next(
        (
            text(entry.get("value"))
            for entry in summary.get("articleids", ())
            if isinstance(entry, dict) and entry.get("idtype") == "doi" and text(entry.get("value"))
        ),
        None,
    )
    if doi is not None:
        category_metadata.append(("doi", doi))
    journal = text(summary.get("fulljournalname")) or text(summary.get("source"))
    if journal is not None:
        category_metadata.append(("journal", journal))
    types = [kind for kind in (text(value) for value in summary.get("pubtype", ())) if kind]
    if types:
        category_metadata.append(("publication_type", "; ".join(types)))
    return Discovery(
        original_rank=rank,
        url=PAGE_URL.format(pmid=pmid),
        title=text(summary.get("title")),
        category_metadata=tuple(category_metadata),
        metadata=Metadata(authors=authors, published_at=_published(summary)),
    )


class PubmedProvider(ApiSearchProvider):
    implementation_id = IMPLEMENTATION_ID
    constraints = ("date_from", "date_to")
    limitations = (
        NCBI_NOTICE,
        "Each search makes two requests (ESearch, then ESummary), paced to NCBI's per-second limit.",
        "Dates are applied to the publication date.",
        "Records carry summary metadata; abstracts are not requested.",
    )

    def __init__(self, *, tool: str | None, email: str | None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._identity = [(name, value) for name, value in (("tool", tool), ("email", email)) if value is not None]

    def _form(self, fields: list[tuple[str, str]]) -> bytes:
        fields = [*fields, *self._identity]
        if self.token is not None:
            fields.append(("api_key", self.token))
        return urlencode(fields).encode("ascii")

    def refusal(self, reply: Reply) -> ApiFailure | None:
        if reply.status == 429:
            return ApiFailure("rate_limited", "NCBI is rate limiting", retryable=True, retry_after_ms=1000)
        return None

    async def query(
        self, request: SearchRequest, scope: CallScope
    ) -> tuple[list[Discovery], list[ConstraintDisposition], str | None, tuple[Issue, ...]]:
        offset = offset_of(request.continuation)
        asked = min(request.max_results, MAX_PAGE)
        fields = [
            ("db", "pubmed"),
            ("term", request.query),
            ("retmode", "json"),
            ("retstart", str(offset)),
            ("retmax", str(asked)),
            ("sort", "relevance"),
        ]
        dispositions: list[ConstraintDisposition] = []
        if request.date_from is not None or request.date_to is not None:
            low = (request.date_from or "1800-01-01").replace("-", "/")
            high = (request.date_to or "3000-12-31").replace("-", "/")
            fields += [("datetype", "pdat"), ("mindate", low), ("maxdate", high)]
            for name, value in (("date_from", request.date_from), ("date_to", request.date_to)):
                if value is not None:
                    dispositions.append(ConstraintDisposition(name, "provider_applied", "on the publication date"))
        searched = json_object(await self.call("POST", "/esearch.fcgi", scope, headers=FORM, body=self._form(fields)))
        result = searched.get("esearchresult")
        if "error" in searched or not isinstance(result, dict):
            raise ApiFailure("provider_unavailable", "PubMed returned an unexpected search response")
        if "ERROR" in result:
            raise ApiFailure("invalid_request", "PubMed could not process the query")
        ids = [value for value in result.get("idlist", ()) if isinstance(value, str) and _PMID.fullmatch(value)]
        count = result.get("count")
        total = int(count) if isinstance(count, str) and count.isdigit() else None
        continuation = next_offset(offset, len(ids), asked, total)
        if not ids:
            return [], dispositions, None, ()
        summaries = json_object(
            await self.call(
                "POST",
                "/esummary.fcgi",
                scope,
                headers=FORM,
                body=self._form([("db", "pubmed"), ("id", ",".join(ids)), ("retmode", "json")]),
            )
        ).get("result")
        if not isinstance(summaries, dict):
            raise ApiFailure("provider_unavailable", "PubMed returned an unexpected summary response")
        items = [
            found
            for rank, pmid in enumerate(ids, start=offset + 1)
            if (found := _summary(rank, pmid, summaries.get(pmid)))
        ]
        issues: tuple[Issue, ...] = ()
        if len(items) < len(ids):
            missing = len(ids) - len(items)
            issues = (
                Issue(code="provider_unavailable", message=f"PubMed returned no summary for {missing} result(s)"),
            )
        return items, dispositions, continuation, issues


def create(instance: InstanceSettings) -> PubmedProvider:
    require_external_disclosure(instance)
    base = base_url(instance, DEFAULT_BASE)
    policy = require_scope_admits(instance, base)
    adapter = instance.settings.get("adapter_settings", {})
    keyed = instance.secret is not None
    return PubmedProvider(
        base=base,
        categories=("academic",),
        fetcher=OutboundFetcher(
            policy, max_bytes=int(instance.limits["max_download_bytes"]), resolver=instance.resolver
        ),
        pacer=Pacer(interval_seconds(adapter, KEYED_INTERVAL_MS if keyed else KEYLESS_INTERVAL_MS)),
        secret=instance.secret,
        tool=adapter.get("tool"),
        email=adapter.get("email"),
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="search",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
