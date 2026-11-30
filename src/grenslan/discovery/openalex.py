"""The ``openalex`` search provider: scholarly works from the OpenAlex API.

- Endpoint: ``https://api.openalex.org/works`` (``endpoint.url`` may name
  another base). OpenAlex takes searches by GET, so the query appears in the
  request URL sent to OpenAlex.
- Query: OpenAlex's ``search``, in its relevance order. OpenAlex's relevance
  score includes a capped boost for citation counts; Grenslan passes the order
  on as the provider's and adds nothing to it. Model-based reranking
  (``rerank``) is never requested.
- ``date_from`` and ``date_to`` are applied by OpenAlex to the publication
  date. ``language`` is applied when it is a two-letter language code.
- ``credential_ref``: optional OpenAlex API key, sent as a bearer token. Without
  one, OpenAlex allows a much smaller daily budget per address.
- Pacing: at least 100 ms apart (ten requests a second), one at a time.

Records are CC0 metadata: title, authors, publication date, DOI, OpenAlex ID,
source (journal) name, work type, licence and the first part of the abstract
rebuilt from OpenAlex's word index.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from grenslan.discovery.api import (
    MAX_EXCERPT_CHARS,
    ApiFailure,
    ApiSearchProvider,
    CallScope,
    OutboundFetcher,
    Pacer,
    Reply,
    base_url,
    http_url,
    interval_schema,
    interval_seconds,
    json_object,
    origin_of,
    page_of,
    require_external_disclosure,
    require_scope_admits,
    retry_seconds,
    take_page,
    text,
)
from grenslan.network.client import Credential
from grenslan.providers.contract import ConstraintDisposition, Discovery, Issue, Metadata, SearchRequest
from grenslan.providers.registry import Implementation, InstanceSettings

IMPLEMENTATION_ID = "openalex"
MANIFEST = Path(__file__).with_name("openalex.manifest.json")
DEFAULT_BASE = "https://api.openalex.org"
MIN_INTERVAL_MS = 100
SELECT = "id,doi,display_name,publication_date,authorships,primary_location,type,abstract_inverted_index"
MAX_ABSTRACT_WORDS = 200
_LANGUAGE = re.compile(r"^([a-z]{2})(-[A-Za-z0-9]{2,8})*$")

SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"min_interval_ms": interval_schema(MIN_INTERVAL_MS)},
}


def abstract_excerpt(index: Any) -> str | None:
    """The opening words of an abstract from OpenAlex's ``{word: [positions]}`` index."""
    if not isinstance(index, dict):
        return None
    words: dict[int, str] = {}
    for word, positions in index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for position in positions:
            if isinstance(position, int) and not isinstance(position, bool) and 0 <= position < MAX_ABSTRACT_WORDS:
                words[position] = word
    opening: list[str] = []
    for position in range(MAX_ABSTRACT_WORDS):
        if position not in words:
            break
        opening.append(words[position])
    return text(" ".join(opening), MAX_EXCERPT_CHARS)


def _work(rank: int, work: Any) -> Discovery | None:
    if not isinstance(work, dict):
        return None
    location: dict[str, Any] = work["primary_location"] if isinstance(work.get("primary_location"), dict) else {}
    url = http_url(work.get("doi")) or http_url(location.get("landing_page_url")) or http_url(work.get("id"))
    if url is None:
        return None
    authors = tuple(
        name
        for name in (
            text(entry["author"].get("display_name"))
            for entry in work.get("authorships", ())
            if isinstance(entry, dict) and isinstance(entry.get("author"), dict)
        )
        if name
    )
    source: dict[str, Any] = location["source"] if isinstance(location.get("source"), dict) else {}
    identifier = text(work.get("id"))
    doi = text(work.get("doi"))
    category_metadata: list[tuple[str, str]] = []
    for name, value in (
        ("identifier", identifier.rsplit("/", 1)[-1] if identifier else None),
        ("doi", doi.removeprefix("https://doi.org/") if doi else None),
        ("journal", text(source.get("display_name"))),
        ("publication_type", text(work.get("type"))),
        ("license", text(location.get("license"))),
    ):
        if value is not None:
            category_metadata.append((name, value))
    return Discovery(
        original_rank=rank,
        url=url,
        title=text(work.get("display_name")),
        snippet=abstract_excerpt(work.get("abstract_inverted_index")),
        category_metadata=tuple(category_metadata),
        metadata=Metadata(authors=authors, published_at=text(work.get("publication_date"))),
    )


class OpenalexProvider(ApiSearchProvider):
    implementation_id = IMPLEMENTATION_ID
    constraints = ("date_from", "date_to", "language")
    limitations = (
        "The query is sent to OpenAlex in the request URL.",
        "OpenAlex's relevance order includes a capped boost for citation counts.",
        "Without an API key OpenAlex allows a small daily budget; when it is spent, searches are rate limited.",
        "Language is applied only for two-letter language codes.",
    )

    def credential(self) -> Credential | None:
        if self.token is None:
            return None
        return Credential(origin_of(self.base), (("Authorization", f"Bearer {self.token}"),))

    def refusal(self, reply: Reply) -> ApiFailure | None:
        if reply.status != 429:
            return None
        wait = retry_seconds(reply)
        try:
            reason = json_object(reply).get("reason")
        except ApiFailure:
            reason = None
        if reason in ("daily_budget", "not_enough_credits"):
            reset = reply.header("X-RateLimit-Reset")
            wait = float(reset) if reset is not None and reset.isdigit() else wait
            return ApiFailure(
                "rate_limited",
                "the OpenAlex daily budget is spent",
                retryable=True,
                retry_after_ms=None if wait is None else int(wait * 1000),
            )
        return None

    async def query(
        self, request: SearchRequest, scope: CallScope
    ) -> tuple[list[Discovery], list[ConstraintDisposition], str | None, tuple[Issue, ...]]:
        position = page_of(request.continuation, request.max_results)
        filters: list[str] = []
        dispositions: list[ConstraintDisposition] = []
        for name, field, value in (
            ("date_from", "from_publication_date", request.date_from),
            ("date_to", "to_publication_date", request.date_to),
        ):
            if value is not None:
                filters.append(f"{field}:{value}")
                dispositions.append(ConstraintDisposition(name, "provider_applied", "on the publication date"))
        if request.language is not None:
            match = _LANGUAGE.fullmatch(request.language)
            if match is not None:
                filters.append(f"language:{match.group(1)}")
                dispositions.append(ConstraintDisposition("language", "provider_applied"))
            else:
                dispositions.append(ConstraintDisposition("language", "unsupported", "not a two-letter language code"))
        parameters = [
            ("search", request.query),
            ("per_page", str(position.size)),
            ("page", str(position.page)),
            ("select", SELECT),
        ]
        if filters:
            parameters.append(("filter", ",".join(filters)))
        reply = await self.call(
            "GET", "/works?" + urlencode(parameters), scope, headers=(("Accept", "application/json"),)
        )
        data = json_object(reply)
        works, meta = data.get("results"), data.get("meta")
        if not isinstance(works, list):
            raise ApiFailure("provider_unavailable", "OpenAlex returned an unexpected response")
        count = meta.get("count") if isinstance(meta, dict) else None
        chosen, continuation = take_page(
            position, works, request.max_results, count if isinstance(count, int) else None
        )
        items = [found for rank, work in chosen if (found := _work(rank, work))]
        return items, dispositions, continuation, ()


def create(instance: InstanceSettings) -> OpenalexProvider:
    require_external_disclosure(instance)
    base = base_url(instance, DEFAULT_BASE)
    policy = require_scope_admits(instance, base)
    adapter = instance.settings.get("adapter_settings", {})
    return OpenalexProvider(
        base=base,
        categories=("academic",),
        fetcher=OutboundFetcher(
            policy, max_bytes=int(instance.limits["max_download_bytes"]), resolver=instance.resolver
        ),
        pacer=Pacer(interval_seconds(adapter, MIN_INTERVAL_MS)),
        secret=instance.secret,
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="search",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
