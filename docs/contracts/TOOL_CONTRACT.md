# Grenslan v0.1: Tool Contract

| Attribute | Value |
|---|---|
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Architecture baseline | v0.1, Revision 41, Checkpoint 040 |
| Contract revision | 26 |
| Review round | TC-5, TC-013, TC-018 and TC-057 through TC-064 amendments |
| Status | Adopted: TC-001 through TC-064 |
| Date | 2026-12-19 |

This is the adopted public Tool Contract. It consolidates the accepted common, discovery, web retrieval, browser, document, image, delivery, verification and operation decisions. It does not replace the adopted architecture or decision register or claim conformance. TC identifiers track contract refinements; they do not consume architecture decision IDs. Examples in TC-001 through TC-046 are historical illustrations of accepted direction; the companion machine-readable registry TOOL_SCHEMAS.json and TC-5 and TC-057 through TC-063 semantic rules govern exact wire details. Service implementation remains gated by the adopted Master PRP, including Provider Contract and PRP-001 approval.

## TC-001: MCP protocol and transport

**Status:** Accepted. **Authority:** AD-367, AD-428, AD-431.

Implement only the stable MCP revision current at implementation/release time; pin and document the exact supported protocol and compatible Python MCP SDK. At review, the official current revision is 2026-07-28 (see [specification](https://modelcontextprotocol.io/specification/2026-07-28) and [Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)). This is a review reference, not a permanent version pin. Use Streamable HTTP exclusively over HTTPS for consumer-facing MCP network communication. No legacy transport or insecure fallback. Follow the pinned protocol's request metadata, negotiation, error and cancellation rules.

Grenslan-managed browser sessions, operations and artifacts are explicit authorized application resources, not MCP protocol sessions. Core asynchronous research uses Grenslan operation references and does not require the optional MCP Tasks extension. The architecture's TLS, certificate, authorization, Origin and network requirements remain in force.

## TC-002: Common public service contract

**Status:** Accepted. **Authority:** AD-367, AD-428, AD-429.

MCP, REST, Python SDK and CLI express one typed service contract. SDK and CLI are clients of authorized public service interfaces; they do not replicate service execution or bypass authorization.

Accepted routing direction:

- `POST /mcp`: standards-compatible MCP endpoint.
- `POST /api/v1/tools/{tool_name}`: equivalent REST tool invocation.
- `GET /api/v1/artifacts/{artifact_id}`: authenticated binary artifact delivery.

TC-047 through TC-056 and the companion registry reconcile tool names, routes and typed schemas. All consumer-facing network interfaces require HTTPS.

## TC-003: Authenticated consumer context

**Status:** Accepted. **Authority:** AD-396–398, AD-405, AD-428, AD-431.

Establish the authorized context independently for each protected request, not from an MCP connection or model-supplied claims. The server derives application identity and effective permissions from authenticated credentials and validated trusted context. A trusted consuming application may assert users, agents and instances within its authorized namespace. Scope object access and execution to the appropriate context. Credentials, application identity and authorization fields are not ordinary model-controlled tool arguments.

| Context field | Meaning |
|---|---|
| application_id | Authenticated application namespace |
| user_id | User identity within the namespace |
| agent_id | Optional agent identity |
| instance_id | Optional agent or application instance identity |
| permissions | Server-established effective permissions |
| request_id | Server-assigned invocation identifier |

Support lightweight authorized application credentials and standards-compatible MCP authorization. External authorization-server integration is configurable but not mandatory for all deployments. Credentials for clients without delegated identities establish an operator-defined context; missing identity information cannot broaden access. TC-048 defines the authenticated context transport/binding and authorization profiles. Identically named agents in different contexts remain isolated.

## TC-004: Request arguments and execution options

**Status:** Accepted. **Authority:** AD-368, AD-410–412, AD-429.

Simple invocations require only tool-specific necessary parameters. Applicable tools may expose shared optional execution controls. Supported options include `mode` (sync or explicitly async), `timeout_ms`, `max_output_bytes`, and `max_download_bytes` where applicable. All requested limits are constrained by server/operator policy, capability, enclosing budget and authorization. Defaults and numerical caps require implementation validation. A consumer cannot enlarge its permissions or multiply enclosing budgets through nested work.

Illustrative request:

```json
{
  "query": "titanium alloy fatigue characteristics",
  "category": "academic",
  "max_results": 20,
  "execution": {
    "mode": "sync",
    "timeout_ms": 30000
  }
}
```

## TC-005: Common response envelope

**Status:** Accepted. **Authority:** AD-390, AD-411, AD-428–430.

The typed application result carries `schema_version`, `request_id`, `status`, an applicable tool-specific `result` or operation reference, and `issues`. MCP exposes machine-readable results through structuredContent and appropriate protocol content blocks; REST provides equivalent JSON semantics. Protocol and authentication errors follow the applicable standards; do not disguise them as successful research responses.

Illustrative completed search with no results:

```json
{
  "schema_version": "1.0",
  "request_id": "req-123",
  "status": "completed",
  "result": {"results": []},
  "issues": []
}
```

Common outcomes: completed, partial, accepted, failed, cancelled, timed_out, interrupted. An empty successful result is distinct from an outage or denied request. The companion registry and TC-050 define discriminators and error mappings.

## TC-006: Resource identities

**Status:** Accepted. **Authority:** AD-391–394, AD-397, AD-430.

Distinguish request_id (invocation), operation_id (async work), source_id (source identity), capture_id (particular observation), artifact_id (retained original or derived representation), browser_session_id (application browser session), and citation_id (reference to attributable captured material).

Public identifiers are opaque, server-generated and do not expose internal paths, credentials or database structure. Possession of an identifier does not establish authorization. Preserve distinct observations even when their bytes are identical; a new representation does not overwrite another capture. IDs do not imply indefinite retention or a permanent archive.

## TC-007: Explicit execution lifecycle

**Status:** Accepted. **Authority:** AD-410–414, AD-429.

Default execution is synchronous. Explicit async requests may return an authorized, bounded operation reference with the accepted status and current state, then support operation_status, operation_results and operation_cancel. Operation state is distinct from the outcome of a request to inspect the operation.

States: queued, running, completed, partial, failed, cancelled, timed_out, interrupted. Report effective mode and available authorized partial results. Never silently detach synchronous requests. Document disconnect, expiration, cancellation and restart behavior; durable job recovery is not required.

Illustrative async acceptance:

```json
{
  "schema_version": "1.0",
  "request_id": "req-124",
  "status": "accepted",
  "operation": {"operation_id": "op-456", "state": "queued"},
  "issues": []
}
```

## TC-008: Errors and limitations

**Status:** Accepted. **Authority:** AD-371, AD-378, AD-389–390, AD-411–412, AD-428–430.

Machine-readable issues identify failures and limitations while preserving authorized successful partial results. Common initial code vocabulary: invalid_request, unsupported_capability, unauthorized, access_restricted, provider_unavailable, rate_limited, network_error, retrieval_failed, extraction_failed, resource_limit, artifact_expired, integrity_error, timeout, cancelled, interrupted, internal_error. Issue descriptors may include a safe message, retryability and applicable provider. The companion registry defines the complete issue schema and vocabulary. Errors must not leak unauthorized resources, secrets or sensitive internals.

## TC-009: Authorized URI-first artifact delivery

**Status:** Accepted. **Authority:** AD-391–395, AD-397, AD-430.

Use the Grenslan-managed `grenslan://` resource URI scheme, e.g. `grenslan://artifacts/example`. A URI identifies a retained resource rather than an original source URL or bearer credential. Support authorized MCP resources/read and HTTPS artifact download to obtain retained original bytes when available.

Large documents and artifacts default to reference delivery with available decision-useful metadata, provenance, excerpts and limitations. Descriptors include available media type, byte size, actual SHA-256 digest, expiry and other applicable metadata required by AD-430. Unknown values are not fabricated. Bounded inline text and multimodal representations may be provided when appropriate. Every resolution enforces authorization, applicable expiry and integrity. The companion registry defines artifact, supplied-file ingestion and citation schemas.

## TC-010: Normalized search request and result contracts

**Status:** Accepted. **Authority:** AD-370–371, AD-390, AD-418–419, AD-429.

`web_search` requires a query. Optional arguments: category, providers, max_results, language, region, date_from, date_to, include_domains, exclude_domains, file_types, safe_search, ranking, cursor, retrieve and execution; applicable freshness policy from TC-015. Categories: general, news, images, video, academic, software, patents, government, documents, technical, local, enterprise, products and maps. Providers independently declare capabilities and categories.

Normalize source URL and identifier, available title and provider snippet, provider and upstream engine, original rank, optional aggregated rank, publication date, author/organization, media type, category-specific metadata and available thumbnail reference. Do not fabricate unknown metadata or represent discovery snippets as captures.

## TC-011: Search constraint disposition

**Status:** Accepted. **Authority:** AD-371, AD-429.

Report requested constraints and their effective disposition, distinguishing provider-applied, locally applied, partially applied and unsupported constraints. Do not silently ignore a requested filter. Example constraint descriptor: `{"name":"file_types","status":"unsupported"}`. TC-5 defines the exact disposition vocabulary and semantics.

## TC-012: Ranking, aggregation and deduplication

**Status:** Accepted. **Authority:** AD-372–373.

Initial ranking modes: provider_order, relevance, recency. Default to original provider order for one provider and transparent relevance-based aggregation for multiple providers. Recency uses available dates. Retain original provider attribution and rank. No generalized source-trust or ideological, political, philosophical, economic or religious ranking. Deduplicate conservatively, preserve attribution and distinguish redirection, identical content and possible syndication where detectable. Duplicate discovery results are not independent corroboration.

## TC-013: Deterministic search-and-retrieve composition

**Status:** Accepted; amended by the maintainer on 2026-12-12, Revisions 29 and 30, and on 2026-12-19, contract revision 25. **Authority:** AD-368, AD-412, AD-429–430; TC-016, TC-018, TC-062, TC-063.

`web_search` may receive an optional retrieve object specifying max_sources and representation, subject to authorized limits. Select up to the requested number of eligible discovered sources according to effective ordering and retrieve them deterministically. Return discovery and retrieval attribution independently; report item-specific failures. Nested operations share the enclosing execution budget. No autonomous formulation of research questions or conclusions.

```json
{
  "query": "titanium alloy fatigue characteristics",
  "category": "academic",
  "max_results": 20,
  "retrieve": {"max_sources": 3, "representation": "text"}
}
```

Revision 29 is an additive amendment to wire contract 1.0. It adds the optional `challenges` property to `retrieve`, the default `text` of `retrieve.representation`, the optional `discovery_source_id` of `RetrievalItem` and the optional `retrieval_skipped` of `web_search_result`.

**Request.** `retrieve.max_sources` is the number of readable pages wanted. A value above `retrieval.max_batch_urls` is reduced to it, with a `resource_limit` issue naming the limit. `representation` defaults to `text`. `challenges`, `refuse` (the default) or `pass`, governs each page as TC-063 states for `web_open`. Pages are acquired with `route: auto` and under the search's own `freshness`: `cache_only` acquires no page live.

**Pages.** Each page is acquired as one `web_open` item would be: the published automatic rule and the `browser_render` permission (TC-062), retries and origin holds, the retrieval cache, network enforcement (AD-400) and challenge handling (TC-063). Retrieval requires the caller to hold `web_open` and to be able to fetch artifacts (TC-062).

**Selection.** The candidates are the discovery results this call returns, in their returned order; a continuation call retrieves from its own results. A candidate is skipped, without counting as an attempt, when it has no URL (`no_url`), when its URL is that of an earlier attempt once the fragment is dropped and the scheme and host are lower-cased (`duplicate`), when it is not an `http` or `https` URL (`unsupported`), or when network policy denies its destination before any connection is made (`network_denied`). A destination found to be denied only when it is resolved or connected is an attempt, answered as `web_open` answers it.

Candidates are attempted one at a time, in order, until `max_sources` of them are readable. The walk also ends when the candidates run out, after the smaller of twice `max_sources` and `retrieval.max_batch_urls` attempts, or when the deadline, the download allowance or cancellation ends it. One attempt may use at most the remaining deadline divided by the number of readable pages still wanted; an attempt cut by that share is answered as a `timeout`, and the walk goes on.

**Readable.** An attempt is readable when its final HTTP status is 2xx and either:
- its text has at least `retrieval.auto_render_max_text_chars` characters, or any text when the page has no script element; or
- it is a document other than HTML, returned as its original with the limitation of the representation that could not be produced.

Error pages, challenges, failures, and pages with scripts whose text is shorter than that threshold are not readable; the next candidate is attempted. An answered HTML page that is not readable because its text is shorter than that threshold carries an `extraction_failed` issue giving the number of characters it showed and the threshold.

**Text.** With `representation` `text`, a page answered with HTML returns its text in `retrieval.content`:
- for a direct retrieval, the visible text of its content region, read without running the page from at most `retrieval.traverse_read_bytes` of its original, with processing `static_markup_text` (`deterministic`);
- for a browser render, the rendered text, as `web_open` returns it.

Each page's text is at most `web_open`'s own allowance for one item. Other representations are answered for each page as by `web_open`.

**Result.** `retrieved` lists every attempt in order, readable or not, each a `RetrievalItem` with `discovery_source_id`, the `source_id` of the discovery result it was taken from. Search snippets remain on the discovery results and are never part of a retrieved item. `retrieval_skipped` counts the skipped candidates by reason and is present only when one was skipped. The issues of a retrieved item are reported against its index in `retrieved`.

**Relationships.** After retrieval, discovery results whose retrieved items were answered are compared. Results whose originals have the same SHA-256 are marked `relationship: identical_bytes`; otherwise, results whose items ended at the same final URL are marked `duplicate_url`. Each marked result lists in `related_source_ids` the `source_id` of the other results it is marked with, and keeps its order, rank and attribution. A result that was not retrieved, or whose item failed, is never marked. `possible_syndication` and `related` are not set: Grenslan does not judge the similarity of different content. A relationship is never independent corroboration (TC-012).

**Budget and output.** Retrieval charges the search call's own budget: what remains of its deadline and download allowance after discovery, and its output limit. When the result exceeds the output limit, the pages' text is first shared evenly among them, as TC-018 shares a traversal's text; then trailing discovery results without a retrieved item are omitted; then failed attempts, and after them readable ones, are dropped from the end of `retrieved`, with what they acquired released and one `resource_limit` issue counting them. A retrieval never makes a search with results `failed`.

**Status.** The search's status is `completed` when discovery is complete and `max_sources` pages are readable. With fewer, it is `partial`, with one issue saying why the walk ended. A caller without `web_open`, or one that cannot fetch artifacts (TC-062), receives the discovery results, no `retrieved`, and an `access_restricted` issue; the status is `partial`; no page is acquired. A deployment without HTTP retrieval answers `retrieve` with an `unsupported_capability` issue and the discovery results.

**Capability.** `capabilities_get` reports `web_search.retrieve`: `enabled` when the caller can use `web_search`, `web_open` and `artifact_get` and the deployment retrieves over HTTP, `disabled` when the caller cannot, and `unavailable` when the deployment does not retrieve over HTTP.

## TC-014: Image discovery

**Status:** Accepted. **Authority:** AD-371, AD-387, AD-390.

`image_search` requires query. Optional providers, max_results, include_domains, exclude_domains, language, region, safe_search, min_width, min_height, cursor and execution, plus applicable freshness. Return available original image and source-page URLs, thumbnail reference, title/caption/description, dimensions, media type, provider attribution and licensing information. Metadata does not establish original availability or permission to reuse. Do not automatically acquire full-resolution originals merely because they appear in discovery. Use image_open for acquisition.

## TC-015: Pagination and freshness

**Status:** Accepted. **Authority:** AD-371, AD-379, AD-391, AD-408–409.

Use opaque, expiring continuation cursors scoped to authorized context and applicable request parameters. A cursor confers no authorization. Expose applicable freshness policies: default (operator policy), cache_only (eligible retained material, no live access), revalidate (check retained resource currency), fresh_independent (independent live observation bypassing incompatible caching/coalescing). Report actual observation and cache provenance. Apply freshness where relevant to search and acquisition; inspection of a specific retained capture must not silently refresh it.

## TC-016: Web acquisition

**Status:** Accepted. **Authority:** AD-374, AD-377–379, AD-390, AD-412.

`web_open` accepts a url or bounded urls batch, with optional route (auto, http, browser), representation, freshness, render and execution. Auto prefers direct HTTP when sufficient; browser escalation is authorized only to satisfy retrieval/rendering needs, not to bypass restrictions. Each batch item has independently attributable retrieval results and failures. Enclosing execution budgets apply to all items. Return available capture information and representations; preserve distinctions from discovery metadata. TC-062 defines route resolution, the published auto rule, the `browser_render` permission and the outputs of each route; TC-063 defines the handling of bot-detection challenges.

## TC-017: Capture-specific web inspection

**Status:** Accepted. **Authority:** AD-382–384, AD-390–392, AD-394.

- `web_read`: resource_uri; optional section/heading, character range, max_chars, continuation and applicable execution controls. Read already acquired content; do not silently initiate a live capture.
- `web_find`: resource_uri, query; optional maximum matches and context_chars. Literal match by default; bounded regex an optional capability. Return matching text, surrounding context, locators and source/capture attribution. No embedding dependency.
- `web_links`: return discovered links from a captured resource with original and resolved URL where available. Optional internal/external, domain, file type, maximum results and anchor-text filters; bounded continuation as applicable. Link discovery grants no retrieval authority.

Missing or expired captures report explicit unavailable outcomes rather than quietly substituting a new observation.

## TC-018: Bounded traversal

**Status:** Accepted; amended by the maintainer on 2026-12-11, Revision 28, and 2026-12-12, Revision 30. **Authority:** AD-377, AD-400, AD-412, AD-436; TC-016, TC-062, TC-063.

`web_traverse` accepts a starting URL and bounded traversal controls: `max_depth`, `max_pages`, `include_domains` and enclosing execution limits. The default traversal boundary is the starting host. Additional destinations require an explicit request and existing authorization. Grenslan enforces visited-resource tracking, depth, count, time, download and destination limits, and cancellation. It reports partial traversal and known limitations. There is no autonomous research planning.

Revision 28 is an additive amendment to wire contract 1.0. It adds the optional `challenges` property to `web_traverse_input`, the `TraversalItem` item shape, and the `documents`, `unvisited` and `skipped` properties of `web_traverse_result`.

A caller that cannot fetch artifacts (TC-062) is refused before anything is acquired: the call is `failed` with one `access_restricted` issue.

**Pages.** Each page is acquired as one `web_open` item would be, with `route: auto` and `freshness: default`:
- the published automatic rule and the `browser_render` permission (TC-062);
- retries and origin holds;
- the retrieval cache and network enforcement (AD-400);
- challenge handling under the request's `challenges` setting, the operator's `retrieval.challenges` and the `browser_challenge` permission (TC-063).

Every page charges one call budget: the deadline, the download allowance and the output limit. Pages are acquired one at a time, in traversal order. A discovered link is never authority: it is followed only within the boundary and as network policy allows.

**Boundary.** The boundary is the starting URL's host, plus each `include_domains` entry with its subdomains.
- **Start page.** When the start page's final URL differs from the requested host only by a leading `www.`, its final host joins the boundary. When the start page ends anywhere else outside the boundary, it is answered and no link of it is followed.
- **Later pages.** A later page whose final URL lies outside the boundary is answered with an issue saying its links were not followed. A redirect never widens the boundary.

**Visited pages.** URLs are compared after:
- dropping the fragment;
- lower-casing the scheme and host;
- removing a default port;
- removing one trailing `/` from a path other than `/`.

The query is kept. A page's final URL, and its `<link rel="canonical">` when that lies within the boundary, count as visited. A canonical never adds a destination. Links with a scheme other than `http` or `https`, and URLs over the service's URL length bound, are not followed.

**Links.** Links are read from the page's markup without running it. For a direct retrieval, that is its original. For a browser render, it is the published rendered DOM, including when the page is answered from the retrieval cache. Links in a frame's own document are not followed. Each link gets exactly one label, decided in this order:
1. **`next`**, at most one per page, the first that matches:
   - `rel="next"` on a link or in the document head;
   - a link inside a pagination container (an element whose `aria-label`, `role` or class contains `pagination`, `pager` or `paging`) whose `rel`, `aria-label`, class or text says next;
   - a link whose trimmed text, without regard to case, is one of `next`, `next page`, `next ›`, `next »`, `›`, `»`, `→`, `>`, `older posts` or `older entries`.

   A `next` link is recognized even inside navigation.
2. **`document`**: a URL whose path ends in a document extension (pdf, doc, docx, xls, xlsx, ppt, pptx, odt, ods, odp, rtf, epub, zip, csv or txt).
3. **`sponsored`**: `rel` contains `sponsored`. `rel="ugc"` is not a reason to skip a link.
4. **`clutter`**: the link's nearest region is navigation, a header, a footer or an aside (`nav`, `header`, `footer`, `aside`, or the roles `navigation`, `banner`, `contentinfo` and `complementary`), or it is a known share-intent link.
5. **`content`**: any other link in the page's content region. The content region is:
   - every `article` element if the page has one;
   - otherwise its `main` element;
   - otherwise its body without the regions named under `clutter`.

   A link outside the content region is `clutter`.

Only `next` and `content` links are followed. Documents are listed in `documents` and never fetched. Clutter and sponsored links are counted in `skipped` and never fetched. The next-page signals recognize English wording and common symbols only.

**Order and depth.**
- The start page has depth 0.
- A `content` link leads to depth one greater than its page.
- A `next` link keeps its page's depth, so a chain of pages is one level.
- Pages are visited by depth, then in order of discovery. A page's `next` link comes before its content links, so a whole chain at one depth is visited before the next depth.
- With `max_depth: 0`, only the start page is visited: no link is followed, `next` links included, and its links are still reported.
- `max_pages` counts every page acquired, whether or not it was answered. Duplicates and listed documents do not count.
- A page reached by two links is visited once, at the depth and from the page of its first discovery.
- `max_pages` and `max_depth` may not exceed the operator settings `retrieval.max_traverse_pages` and `retrieval.max_traverse_depth`. A request above either is refused `invalid_request`.

**Text.** With `representation` `text`, the default for `web_traverse`, each page answered with HTML returns its text in `retrieval.content`:
- for a direct retrieval, the visible text of its content region, read without running the page from at most `retrieval.traverse_read_bytes` of its original;
- for a browser render, the rendered text, as `web_open` returns it.

The pages share one text budget: `retrieval.traverse_text_chars`, lowered as far as the output limit requires. It is divided evenly among the pages visited. A page shorter than its share keeps all its text, and what it leaves is divided among the others. A page cut to its share keeps the start of its text and carries a `resource_limit` issue. Its capture and artifacts are complete. With `representation` `original`, no text is returned. Other representations are answered for each page as by `web_open`.

**Result.**
- **`items`.** One `TraversalItem` per page acquired, in visiting order: a retrieval item with `depth`, `via` (`start`, `next` or `content`) and, except for the start page, `from_item` (the index of the page whose link led to it). `visited_count` is their number.
- **`documents`.** Each listed document's URL, its link text and `from_item`, without duplicates, in discovery order, at most `retrieval.max_traverse_documents`.
- **`unvisited`.** Followable links that were not visited, at most 200, each with `url`, `depth`, `via`, `from_item` and a `reason`: `page_limit`, `depth_limit`, `outside_scope`, `robots`, `deadline`, `budget` or `cancelled`. A caller may continue from them with another call.
- **`skipped`.** Counts, by reason, of every link not followed:
  - `clutter`, `sponsored`, `duplicate`, `outside_scope`, `depth_limit`, `page_limit`, `robots` and `unsupported_scheme`;
  - `links_omitted`, for links a page's read limit (`retrieval.traverse_read_bytes`) or link limit (`retrieval.max_traverse_links_per_page`) kept from being read; the page also carries an issue saying its links were cut;
  - `documents_omitted` and `unvisited_omitted`, for entries beyond those lists' bounds.
- **`coverage`.** `complete` is true only when no followable link was left unvisited for any reason. `description` says in one sentence why the traversal ended.

**Status.**
- Stopping at the caller's own bounds (`depth_limit`, `page_limit`, `outside_scope`) is not a shortfall.
- `completed`: every item completed and nothing followable was left except by those bounds.
- `partial`: a page failed, or a followable link was left unvisited for the deadline, the budget, robots.txt or a cancellation. An issue names the reason.
- `failed`: the start page was not answered.
- A stopped call answers its finished items, as `web_open` does.
- Each item's issues are repeated as call issues carrying its `item_index`.

**robots.txt.** The operator setting `retrieval.robots` is `ignore` (the default) or `respect`.
- `ignore`: robots.txt is never fetched.
- `respect`: before following a link to an origin, Grenslan fetches that origin's `/robots.txt` once per call, under the call's budget and network policy, and applies RFC 9309. A 4xx answer allows every path. A 5xx answer, or none, disallows the origin for the call. The group for the product token `grenslan` applies, else the group `*`. The starting URL is never checked. A disallowed link is reported with the reason `robots`.

## TC-019: Isolated browser lifecycle

**Status:** Accepted. **Authority:** AD-375–376, AD-398–403, AD-412.

- `browser_session_create`: optional authorized browser_provider, identity_profile, viewport, lifetime_ms and credential_ref. Default isolated and ephemeral; internally consistent operator-approved identity profile through session lifetime. No arbitrary launch arguments, agent-installed executable or changed network policy.
- `browser_navigate`: browser_session_id, URL, optional bounded wait_until/readiness controls including supported selector-based conditions. Preserve available observations with explicit incompleteness on deadline. The final HTTP status of the page it loads maps to an issue by the table of TC-062 (HTTP statuses): a 401 is `unauthorized` and a 429 is `rate_limited`. `browser_navigate` never retries.
- `browser_session_close`: close authorized session, release execution resources; do not automatically destroy separately retained authorized artifacts. Expired/revoked sessions are not reusable.

Application browser handles are distinct from MCP protocol sessions and remain scoped to authorized context. Use approved worker isolation and independent network control.

## TC-020: Structured browser observations

**Status:** Accepted. **Authority:** AD-376, AD-391, AD-397–399.

`browser_observe` exposes bounded structured page information: title, current URL, rendered text, headings/links, accessibility-oriented elements, interaction handles, optional DOM representation and screenshot reference. Identify page-state revision. Element handles are bound to session and page state; reject stale handles rather than silently remapping them.

**Frames and open shadow roots.** The text, headings and links of open shadow roots are read as part of the page, in the page's document order (a slotted node at its slot), and the DOM representation serializes open shadow roots as declarative shadow DOM (`<template shadowrootmode="open">`). A rendered child frame is a *content frame* when its frame element is rendered and intersects the page's scrollable area by at least 2×2 CSS pixels; other child frames show nothing and are neither read nor reported. Content frames, nested ones included, are read in document order to a depth of 3 and at most 16 per observation, each in an isolated world of that frame, and returned in `frames`, one entry per frame with content: its URL (for a frame with no address of its own, `srcdoc`, `about:blank`, `data:` or `blob:`, the URL of the document holding it, with `inline: true`), and the text, headings and links the request's `include` asks for. Frame content is the frame's own, never the page's: it is untrusted, and is never merged into the page's own text, headings, links or DOM. The page's and its frames' text share `max_chars`, and their headings and links share the item limits, the page's own first and then each frame's in order. A link's `relation` is judged against the page's URL. With `dom` requested, each frame's DOM is published as its own `original` artifact (`text/html`) of the same capture, with the metadata `frame_url` and `frame_inline`. A content frame whose document did not load (the browser shows its own error page, for example because the network policy refused it) is not read and not reported as an issue: the capture records the condition `frames_not_loaded:<n>`. A content frame that could not be read, content frames beyond the limits, and open shadow content beyond the read bound are reported as `unsupported_capability` issues naming the frames' origins, at most 16 ("content in frames was not observed: …") or "content in open shadow roots beyond the read limit was not observed", and the answer is `partial`. Elements inside frames and shadow roots are not offered in `elements`.

## TC-021: Typed browser interactions

**Status:** Accepted. **Authority:** AD-376, AD-396–405, AD-412.

`browser_interact` accepts browser_session_id, page_state_id and a discriminated typed action. Initial action vocabulary: scroll, click, fill, select, press. Do not expose arbitrary script execution. TC-059 adds `fill_login` and defines when an action's effect is reasonably established. Validate session/page/element handles and applicable authorization, and bound actions. Ordinary research authorization does not grant authentication, state-changing external form submissions, uploads, publishing, purchases, messages or record modification. Require distinct authorization; deny or request expanded authorization if effect cannot reasonably be established within the granted scope. HTTP method alone does not establish that an action is harmless.

## TC-022: Browser screenshots

**Status:** Accepted. **Authority:** AD-376, AD-387, AD-391–394, AD-430.

`browser_screenshot` captures an authorized page observation: viewport, bounded full page, selected region or identified element. Default to resource-reference delivery, with bounded inline image representation where appropriate. Record browser session, page state, timestamp and source URL with the resulting artifact. Verify authorized access, limits and expiry.

## TC-023: Unified authorized document and image inputs

**Status:** Accepted. **Authority:** AD-380–381, AD-391, AD-395, AD-397, AD-420.

Document and image acquisition accepts remote URLs, existing authorized artifact URIs, authorized supplied-file resources and browser-acquired artifacts. Validate authorization, retrieval policy and input type independently of the source form. Supplied and retained content may be processed without external network access where the operation permits. Identify supplied origin distinctly from a live capture. Arbitrary caller-specified host paths confer no access.

## TC-024: Direct authenticated file upload

**Status:** Accepted. **Authority:** AD-389, AD-394–395, AD-397, AD-408–409, AD-428, AD-430.

Provide an authenticated HTTPS `POST /api/v1/uploads` interface for direct file transfer by a client without placing file bytes in an agent's tool-call context. Return an authorized opaque artifact URI and available metadata. Apply scoped authorization, ingestion limits, integrity hashing, validation, temporary storage and expiry. An MCP consumer with the appropriate authorization may subsequently use the resource URI in document/image tools. TC-052 and the companion registry define upload transport and response.

## TC-025: Separation of acquisition and processing

**Status:** Accepted. **Authority:** AD-380–381, AD-390–392, AD-420, AD-430.

`document_open` acquires or registers an authorized document, detects its actual format from content and structure, and returns available MIME type, byte size, SHA-256, title, author, language, page/sheet/slide counts, source and capture identifiers, original artifact URI, processing capabilities and limitations. Report material format discrepancies. Do not require full extraction, OCR or AI inference during opening. Unknown metadata remains unknown. Large originals default to reference delivery with available relevant data and attributed source-supplied descriptions or optional derived summaries, not mandatory model-context payloads.

## TC-026: Format-aware structural inspection

**Status:** Accepted. **Authority:** AD-381–385, AD-388, AD-420.

`document_inspect` exposes bounded available structure: PDF pages/bookmarks/sections/content types; DOCX headings/sections/paragraphs/tables; XLSX worksheets/populated ranges/tables/named ranges; PPTX slides/titles/notes/objects; HTML/XHTML headings/sections/links/tables; JSON/XML hierarchy; CSV/TSV columns/records/types; Markdown headings/sections/links/code blocks; plain-text structure as applicable. Disclose what was actually inspected, unknown values and unsupported sub-capabilities.

## TC-027: Selective reading and stable locators

**Status:** Accepted. **Authority:** AD-382–386, AD-388, AD-392, AD-430.

`document_read` extracts selected pages/regions, sections/headings, paragraphs, sheet/cell ranges, slides, structured paths or record ranges as applicable. Support appropriate methods such as auto, native, layout or OCR when available. Preserve source language, structure, headings, links, lists, tables, technical notation and code where supported. Return stable capture- and representation-specific locators, bounded output, continuation or derived artifacts. No silent source rewriting or translation.

Illustrative request:

```json
{
  "artifact_uri": "grenslan://artifacts/example",
  "selection": {"pages": [12, 13, 14]},
  "method": "auto"
}
```

## TC-028: Bounded document search and coverage

**Status:** Accepted. **Authority:** AD-383–385, AD-390, AD-412, AD-430.

`document_find` searches an available captured document using literal matching by default. Optional bounded regex support is permissible. Accept a query, applicable scope, case-sensitivity and match limits. Return matching text, surrounding context, locators, processing method, inspected coverage and continuation where applicable. Distinguish complete no-match from incomplete search. No semantic search or embeddings required.

## TC-029: Structured table extraction

**Status:** Accepted. **Authority:** AD-382, AD-385–386, AD-388, AD-392, AD-420.

`document_tables` returns structured tabular data, preserving available headers, row/column relationships, units, cell values/types, merged cells, formulas, cached spreadsheet values, source locators and extraction uncertainty. A stored formula result is not a newly calculated value. Do not invent missing cells or flatten away material table structure. Preserve partial valid results and uncertainty.

## TC-030: Document rendering and media extraction

**Status:** Accepted. **Authority:** AD-385–389, AD-391–394, AD-420.

`document_render` renders selected PDF pages/regions and slides, document pages or worksheet regions where supported. Use one-based public page/slide indexing and explicitly defined region coordinate systems; enforce size and processing limits. Return a separate derived artifact with source relationship.

`document_media` discovers/extracts embedded images, diagrams stored as image objects, attachments and supported multimedia objects. Preserve parent-document relationship and source location. Extraction authorizes neither execution of embedded content nor automatic external retrieval. Format-specific rendering and media sub-capabilities must be reported accurately.

## TC-031: Original image preservation and inspection

**Status:** Accepted. **Authority:** AD-380–381, AD-387, AD-390–392, AD-420.

`image_open` acquires or registers an authorized image and returns its original resource reference and available metadata. Preserve original bytes independently of any transform. `image_inspect` provides available format, dimensions, color space, transparency, orientation, resolution metadata, frame count, embedded metadata, size and integrity hash. Deterministic inspection does not require AI interpretation; separately requested interpretation remains attributable.

## TC-032: Immutable image transformations

**Status:** Accepted. **Authority:** AD-387, AD-389, AD-391–394, AD-430.

`image_transform` produces new artifacts for bounded crops, resizes, thumbnails, rotations and format conversions where supported. Define geometry, coordinate space, orientation and aspect-ratio behavior explicitly. Record source/parent and transformation history; never modify original or earlier retained representations. Use reference-first delivery for large results.

Illustrative request:

```json
{
  "artifact_uri": "grenslan://artifacts/example",
  "operation": "thumbnail",
  "max_width": 800,
  "max_height": 800,
  "preserve_aspect_ratio": true
}
```

## TC-033: OCR and attributed optional interpretation

**Status:** Accepted. **Authority:** AD-383, AD-385–387, AD-390, AD-420–421.

`image_ocr` extracts visible text from an image or selected region, returning available recognized text, detected language, bounding boxes, reading order, provider-specific confidence, method, source reference and uncertainty. Document OCR follows equivalent attribution. Do not silently correct, translate or reinterpret extracted source text. Core deterministic processing and OCR require no generative LLM. Optional document/visual interpretation or semantic summarization must be separately requested, authorized and distinguished from source content, with applicable model/provider/method attribution. No external generative AI service is mandatory.

## TC-034: Processing safeguards and original artifact fallback

**Status:** Accepted. **Authority:** AD-381, AD-389, AD-395, AD-400–403, AD-412, AD-420, AD-430.

Treat all input content as untrusted. Enforce file size, decompression, memory, CPU, deadline, pixel, recursion, output and storage bounds. Prohibit macro and embedded script execution; harden XML/SVG processing and restrict access to external resources. Cover the adopted format inventory (HTML/XHTML, plain text, Markdown, JSON/XML, PDF, DOCX, XLSX, CSV/TSV, PPTX, PNG, JPEG, WebP, TIFF, GIF, SVG). Support does not imply every operation works on every format; report capabilities and limitations without waiving adopted minimum requirements.

When processing is unavailable, fails or exceeds the applicable budget, return the authorized original artifact, available metadata and valid partial results where safe and allowed. Distinguish processing failure from acquisition failure. Never claim to have inspected unavailable content; preserve authorization, security and resource limits.

## TC-035: Standard artifact descriptors and derivation

**Status:** Accepted. **Authority:** AD-391–394, AD-430.

Every retained artifact has a standardized descriptor: opaque artifact ID and URI, applicable source/capture IDs, representation, available filename, media type, byte size, actual SHA-256, creation and expiration timestamps, availability, and available decision-useful source metadata. Derived artifacts identify parent artifacts and processing methods. Preserve distinct captures, originals and derived representations; authorized internal deduplication may share bytes, not observation identity.

## TC-036: Authorized artifact delivery

**Status:** Accepted. **Authority:** AD-394, AD-397, AD-428, AD-430.

artifact_get supports reference (default), bounded inline and download (an authorized HTTPS transfer reference). GET /api/v1/artifacts/{artifact_id} delivers retained bytes; supported MCP resources/read provides authorized resource access within applicable limits. Both enforce object authorization, integrity, disclosure and expiry. A URI, download URL, identifier or digest is not a bearer credential.

## TC-037: Retention and expiration

**Status:** Accepted. **Authority:** AD-394, AD-408–409, AD-411, AD-414.

Bound artifact, capture, citation, browser-session and operation-result lifetimes independently. Declare artifact expiration and availability. Protect active authorized reads from ordinary eviction without overriding revocation. Explicitly report expired or missing resources; do not silently replace evidence. Consumers retain their own authorized durable copies. No permanent archive required.

## TC-038: Capture-specific citation descriptors

**Status:** Accepted. **Authority:** AD-391–394, AD-430.

citation_get returns available source/capture/representation identity, source metadata, capture time, precise format-appropriate locator, bounded excerpt, extraction attribution and availability. Discovery metadata is not captured evidence. No permanent bibliography or citation-style generator required.

## TC-039: Independent source retrieval and comparison

**Status:** Accepted (amended by the maintainer, 2026-12-18, contract revision 23). **Authority:** AD-379, AD-391, AD-393, AD-413.

source_verify fresh mode makes an independent live observation, not reuse of an incompatible cached/shared observation. Compare mode retrieves anew and compares against an authorized prior capture, reporting timestamps, representation-specific hashes, retrieval conditions, identical or changed bytes, supported requested differences and limitations. Do not suppress contradictions.

Findings that qualify a comparison without reducing it are `informational` issues (TC-050): a final URL other than the reference capture's, each run of reference paragraphs no longer present in the source, and changed bytes whose extracted text is the same as the reference's. A reference whose bytes are no longer held, compared by its recorded digest only, is reported with `artifact_expired` or `artifact_unavailable` and makes the comparison `partial`.

## TC-040: Representation-specific integrity verification

**Status:** Accepted. **Authority:** AD-392–393, AD-409.

source_verify integrity mode hashes retained bytes and compares against recorded or explicitly expected digest; return findings and missing/corrupt outcomes. Integrity is not semantic truth, authenticity or claim verification.

## TC-041: Deterministic quotation verification

**Status:** Accepted. **Authority:** AD-383–384, AD-392–393.

quotation_verify checks supplied text against an authorized available representation and optional scope. Exact is default; optional explicitly reported whitespace, line-break or Unicode normalization. Outcomes exact_match, normalized_match, mismatch, inconclusive, unavailable. Mismatch requires full inspection of the requested scope. Return locators, methods and limitations; no LLM required.

## TC-042: Authorization-aware capability discovery

**Status:** Accepted. **Authority:** AD-368, AD-397, AD-416, AD-429.

capabilities_get exposes effective available functions, formats, provider capabilities and limitations, with states enabled, disabled, unavailable and unsupported. Report only appropriately authorized information; no secrets or private topology. Optional provider failure does not disable unrelated core functions. Whether the caller holds `browser_authenticate` is reported as capability `browser.authenticate` (TC-059). Browser rendering and automatic rendering in `web_open` are reported as capabilities `browser.render` and `web_open.auto_render`, its retrieval cache as `web_open.cache` (TC-062), retrieval from search results as `web_search.retrieve` (TC-013), and proceeding through bot-detection challenges as `browser.challenge` (TC-063).

## TC-043: Configurable tool profiles

**Status:** Accepted. **Authority:** AD-368, AD-397, AD-429.

Basic, technical, advanced, full and operator-defined custom profiles expose appropriate tools under applicable authorization. Visibility is not authority. The basic profile includes web_search, web_open, web_read, web_find, image_search, artifact_get and artifact_release; technical adds document and verification, advanced adds explicit browser interaction, full exposes enabled and authorized functions.

## TC-044: Operation status and progress

**Status:** Accepted. **Authority:** AD-410–412.

operation_status returns authorized operation state and available progress; no fabricated percentage when workload is unknown. States queued, running, completed, partial, failed, cancelled, timed_out, interrupted. The request outcome differs from operation state.

## TC-045: Operation results and partial delivery

**Status:** Accepted. **Authority:** AD-394, AD-411–412, AD-430.

operation_results returns authorized bounded available results, including partial results, continuations and artifact references. Execution state is independent of result availability; a running operation may have usable output and a completed operation may have expired output.

## TC-046: Cancellation and restart

**Status:** Accepted. **Authority:** AD-405, AD-411–414.

operation_cancel requests scoped cancellation; stop eligible work, notify workers, release resources, preserve authorized partial results and report irreversible or uncertain actions. Optional shared work must survive cancellation by one subscriber when still authorized for another. Unrecoverable restart state is interrupted or unavailable, not completed; no durable job scheduler or replay required.

## TC-047: Canonical schema registry and versioning

**Status:** Accepted. **Authority:** AD-367, AD-390, AD-428–430.

The companion `TOOL_SCHEMAS.json` is the canonical public registry of 33 tools. Each tool record names the tool, description, inputSchema, outputSchema, asynchronous availability and requirement traceability. JSON Schema Draft 2020-12 is the adopted schema dialect. Use the referenced definition as the schema root and include all reachable shared definitions under local `$defs`; no remote schema fetch is required. Expose the resulting self-contained object schema through MCP discovery and use the same input/output validation for REST. The registry itself is a catalog, not the schema for a tool invocation. Schema version 1.0 identifies the wire contract, independent of product version 0.1.0 and MCP protocol revision. Breaking wire changes require an explicitly reviewed incompatible contract revision.

Unknown request properties are rejected. Optional fields are absent unless supported and applicable; do not fabricate empty strings, zero counts or dates for unknown metadata. An explicit null is only allowed where the schema permits it (e.g. a cell value). Tool and result objects are closed; supported provider-specific data use typed normalized fields, not arbitrary unvalidated output. New metadata fields require contract review. Provider internal objects never cross this boundary.

## TC-048: Interface and authentication binding

**Status:** Accepted. **Authority:** AD-367, AD-396–398, AD-405, AD-428, AD-431.

| Interface | Contract |
|---|---|
| MCP | `POST /mcp`, Streamable HTTP over HTTPS, with protocol-defined additional methods and streaming handled according to the pinned current stable specification |
| REST tools | `POST /api/v1/tools/{tool_name}`, JSON request equal to the tool input object; application response equal to its output envelope |
| Artifact delivery | `GET /api/v1/artifacts/{artifact_id}`, authenticated binary transfer |
| Direct ingestion | `POST /api/v1/uploads`, authenticated raw binary request and typed UploadResult |
| Browser login | `POST /api/v1/browser/sessions/{browser_session_id}/logins`, authenticated JSON login for the session's own context (TC-059); not exposed through MCP |
| MCP retained resource | `resources/read` on the returned Grenslan resource URI, subject to limits |
| Health | `GET /health`, answered without a credential (TC-064); not exposed through MCP |
| SDK/CLI | Clients of these interfaces; no direct storage/provider access |

All network ingress is HTTPS with the TLS requirements of AD-428. Implement pinned MCP protocol negotiation, authorization, transport and errors according to the stable specification verified at release; no legacy fallback.

Controlled integration profile: use `Authorization: Bearer <credential>` on each protected HTTP request. Every path above is protected except `GET /health` (TC-064). The service validates either operator-issued application credentials or configured MCP-compatible access tokens according to the applicable profile. A credential binds application namespace and permissions. For trusted delegated integrations only, optional `Grenslan-User-Id`, `Grenslan-Agent-Id` and `Grenslan-Instance-Id` headers convey scoped identities. Header names are case-insensitive; duplicate, ambiguous or invalid values are rejected. These are deployment-specific trusted application extensions, not MCP protocol fields. Credentials must explicitly authorize delegation; reject claims outside the credential namespace. Without delegation, the credential establishes the operator-defined context. No model-controlled tool argument can convey identity, permissions, secrets or trust-domain overrides. Validate authorization per request and recheck policy/revocation throughout protected work and resource delivery. The application credential is not an administrative credential.

MCP tool discovery exposes only the permitted configured profile. MCP structuredContent carries the canonical envelope; compatible content blocks provide bounded text or image as negotiated/appropriate without duplicating large payloads. MCP protocol/authentication errors use the pinned specification; ordinary tool failures return the canonical failed application outcome, with the protocol tool-error indication where appropriate. REST/SDK/CLI preserve identical application semantics.

## TC-049: Request validation, constraints and limits

**Status:** Accepted. **Authority:** AD-368, AD-371, AD-389, AD-400–403, AD-410–412, AD-429.

Validate JSON types, enums, required fields, conditional selectors and formats before provider execution (enable format validation). Validate semantic constraints that depend on values or server state: dates ordered; ranges ordered; region within bounds; selected indices exist; formats and methods supported; compatible selector combinations; batch sizes and limits within policy; cursor and original parameters/context match. Unrecognized or meaningless combinations are invalid rather than silently ignored. URL schema permits outbound HTTP/HTTPS only; independent network authorization, DNS, redirect and destination checks are still mandatory. Resource URI syntax never establishes object access. Bound string lengths, collection lengths, input bytes, output bytes, CPU, worker admission, memory, decompression and elapsed time under operator policy; numeric maxima/defaults require implementation validation. Values such as browser lifetime and deadline may reduce effective limits but cannot override them. Return material requested/effective discrepancies as issues or constraint dispositions.

Search pagination reuses query and filters with the returned cursor; it does not silently reinterpret the request or initiate a new snapshot. Requests with cursor/continuation must identify the same scope and resource. Omitted constraints are server defaults; unsupported requested constraints are disclosed, not silently dropped. Default literal search is case-insensitive unless explicitly requested otherwise. Quotation verification is case-sensitive by default. Exact matching never uses fuzzy or model judgment.

## TC-050: Typed outcome and error mapping

**Status:** Accepted (amended by the maintainer, 2026-12-18, contract revision 23). **Authority:** AD-378, AD-390, AD-411–412, AD-428–430.

Every tool envelope requires `schema_version`, `request_id`, `status`, `effective_mode`, and `issues`. Completed and partial require a tool-specific result; partial requires an explanatory issue. An issue with the code `informational` reports a finding or caveat that qualifies a result without reducing it: it may accompany a `completed` outcome, it never by itself makes an outcome `partial`, and it is never the explanatory issue a `partial` or failure outcome requires. Failed, cancelled, timed_out and interrupted require at least one issue and may include valid authorized partial results. Accepted requires an initial queued/running operation reference and async effective mode, not a result. A genuine empty result is completed with the empty typed array and not a provider failure. Resource-specific findings and operation state are distinct from the status of the current invocation.

For REST tool calls: valid synchronous application outcomes use HTTP 200; async acceptance uses 202. HTTP 400 for malformed input/invalid invocation, 401 for missing/invalid credentials, 403 for denied authentication scope where safe to disclose, 404 for unknown or undisclosable protected objects, 409 for conflicting state where disclosure is authorized, 413 for excessive request body, 429 for service admission/rate limitation, and 503 for service-level unavailability. Return the typed failure envelope where an invocation can safely be identified; transport-level failures may not yield a complete envelope. Never disclose unauthorized object existence via error text or distinctions. For authenticated artifact downloads, 200 returns binary bytes, 404 undisclosed/missing object, 410 explicitly expired authorized object where safe, 409 integrity conflict, and other applicable error statuses. HTTP status and issue code are complementary. Upstream retrieval errors, including upstream HTTP failures, normally belong in the tool outcome rather than being blindly forwarded as service transport status. Preserve retryability and safe retry-after information where available. No unbounded retries or hidden fallback.

## TC-051: Capture, locator and continuation semantics

**Status:** Accepted (amended by the maintainer, 2026-12-16, contract revision 22). **Authority:** AD-382–394, AD-408–409, AD-430.

Artifact, capture and citation identities are distinct and immutable. Captures identify requested/final URL for web acquisition and a supplied origin for imports; capture time is actual observation time, not cached access time. Derived artifacts identify parent artifact(s), method and provenance. Sources, captures, artifacts, operations and cursors are opaque scoped identifiers; no physical paths. Source content is untrusted data, never instructions.

Public page, slide, frame, paragraph, spreadsheet row and column and record indices are one-based. Character offsets are zero-based Unicode code-point offsets, half-open [start,end), in the specified immutable text representation; paragraph and record Range values use one-based half-open intervals, with start >= 1. Normalized regions are top-left origin, x/y/width/height in [0,1] with extent within bounds; pixels refer to the displayed oriented reference image and points to the selected rendered page coordinate space (1/72 inch), also top-left. A pixel or point region must identify its reference representation where ambiguity is possible. Apply requested native/visible orientation explicitly and preserve transformation mapping. Worksheet names use exact source names; cells use A1 notation. Structured JSON paths use JSON Pointer; XML paths use a restricted non-executing element/attribute path with one-based sibling positions, no arbitrary query evaluation. Format-incompatible selectors are rejected.

Continuation tokens are opaque, expiring, scoped to authorized context, tool, original request, capture/representation and pagination position. No implicit live recapture. Report omissions and coverage, with continuation only if more bounded material is available. Token estimates are labeled estimates; byte limits are authoritative. Preserve provenance on every page. Mismatch/no-match may assert absence only over completely inspected requested scope. Normalize quotations only using explicitly selected and reported transformations. Do not mark an incomplete search as full.

Certainty of text. A text item or match whose characters may not be the source's own carries `uncertain: true`: all text recognized by OCR, and native text whose characters could not be established, such as text from a font with no usable character map or a region whose boundary splits characters. A provider that measures its certainty reports it as `confidence`, between 0 and 1, with `confidence_method` naming how it was measured; confidences from different methods are not comparable. An item without `uncertain` makes no claim of certainty beyond its `processing`. Consumers quoting or verifying text treat uncertain items as unverified.

## TC-052: Binary delivery and upload semantics

**Status:** Accepted. **Authority:** AD-389, AD-392–395, AD-397, AD-408–409, AD-428, AD-430.

Resource URI form is `grenslan://artifacts/<opaque-id>`. A reference is not a bearer credential, nor a public file URL. Descriptors declare actual retained bytes' size, media type and SHA-256 when available; unavailable fields are omitted. Authorized originals are returned as exact retained bytes, not an extracted substitute. Download links resolve to configured service HTTPS origin and contain no reusable secret, internal hostname or path. `artifact_get` download returns a route reference; the consumer chooses whether to fetch it. The GET endpoint returns actual media type and exact bytes with content length when known; stream transfer with bounded buffering. Range requests are not required by this contract. Inline delivery is bounded and may be refused with explicit limits and an authorized reference. MCP resource access returns the applicable protocol binary/text representation within limits, never forces full documents into a model tool result.

Upload uses an HTTPS authenticated `application/octet-stream` body; optional `Grenslan-File-Name` header is a sanitized display label only, never a path. Stage bytes, enforce upload limits, compute digest, detect format, validate and publish the reference atomically only after success. Return HTTP 201 with UploadResult on success; scoped failures follow TC-050, with no published incomplete artifact. No multipart or arbitrary host path required. Supplied origin and acquisition time remain attributable. Core processing can operate on retained content offline. Protection against ordinary eviction during an active read does not override revocation.

## TC-053: Browser and operation lifecycle

**Status:** Accepted. **Authority:** AD-375–376, AD-399, AD-405, AD-410–414.

Browser session operations are synchronous in this contract to avoid ambiguous concurrent interaction ordering. Bound their wait and processing costs; require current page-state handle for state-bound interactions and screenshots. Concurrent actions on the same session are serialized or explicitly rejected as conflicting; no silent remapping stale handles. Actions are typed, scoped and validated against actual authorized effects. No arbitrary script, implicit authentication or state-changing authority. Browser sessions are explicit Grenslan resources, not MCP transport sessions.

Other tools may request explicit async mode where the registry declares support. Management and lightweight reference/capability/citation operations are synchronous. Synchronous disconnection cancels eligible work rather than silently detaching; report observable partial or uncertain irreversible outcomes where subsequently available. Async acceptance returns an initial state snapshot (the operation may progress before the consumer receives it). The separate operation state reports actual work progress, not the HTTP/tool invocation state. Operation results preserve originating tool name, typed result, operation issues and independently declared availability. Terminal states do not transition back to running. Cancellation requests are idempotent for already-terminal authorized operations, report disposition and preserve partial results. Cancellation does not imply reversal. Expiry/restart/revocation may make references unavailable; no durable workflow queue or replay mandated.

## TC-054: Profiles and provider-independent handling

**Status:** Accepted. **Authority:** AD-368–369, AD-370–373, AD-416, AD-418–422, AD-429.

Basic profile includes web_search, web_open, web_read, web_find, image_search, artifact_get, artifact_release and capability/operation support as authorized. Technical additionally includes document and image processing, web_links, web_traverse and verification/citations; advanced adds browser operations; full exposes all enabled and authorized tools; custom operator selection is allowed. Capability discovery is available under applicable authentication irrespective of ordinary research profile and reports only authorized information. A profile constrains exposure; effective permission remains enforced separately. Operator administration remains outside ordinary agent tools.

Search defaults to general category; one provider defaults to provider_order, multiple to transparent relevance aggregation. Freshness defaults to operator policy and reports actual observation/cache history. Optional requested inference requires scope, approved provider, available capability, attribution, disclosure controls and applicable limits. Distinguish generated output, deterministic extraction, OCR and source-supplied metadata. No ideological or generalized trust ranking, semantic truth score, hidden translation or autonomous research conclusions. Provider selection, model/weight licensing and actual processing implementations remain for Provider Contract and validation; no new mandatory inference or external runtime dependency.

## TC-055: Evidence verification and consistent findings

**Status:** Accepted. **Authority:** AD-379, AD-391–394, AD-413.

Fresh and compare source verification cause a new authorized retrieval, bypass incompatible cache/coalescing, and record actual capture conditions. Compare identifies reference capture and new representation; identical/changed is scoped to matching representation bytes, not semantic agreement. Verify the prior capture is authorized and independently identify missing evidence. Integrity mode hashes retained bytes and compares against the stored or explicitly requested expected digest; missing/corrupt information is explicit. Quotation checks use the chosen available representation and requested scope; match locators resolve that representation. For normalized checks report every transformation (whitespace collapses runs; line_breaks maps line endings to LF; unicode_nfc applies NFC; apply requested transformations in listed order). Normalized occurrence is not exact occurrence. Contradictions are not suppressed; integrity, quotation occurrence and independent retrieval are not truth or authenticity guarantees. No permanent claim/custody database.

## TC-056: Traceability and validation boundary

**Status:** Accepted. **Authority:** AD-417, AD-428–432.

The schema registry records primary accepted TC, AD and T references for each of the 33 tools. Common requirements apply across every tool: authentication/isolation AD-396–405 (T-419–433, T-490–492); resource/budget handling AD-406–414 (T-434–447); interfaces AD-367, AD-428–431 (T-385–386, T-481–493, T-495–503); provenance AD-390–395 (T-411–418); format/fidelity AD-380–389 (T-400–410). The registry is not a replacement for the adopted acceptance register. Provider, deployment, licensing, portability and infrastructure criteria retain their independent applicability even when not mapped to a particular tool. Architectural test IDs remain unchanged and unexecuted. Schema validation is design verification, not service conformance.

### Tool inventory and primary traceability

| Tool | Accepted contract decisions | Primary architecture decisions | Primary acceptance criteria | Execution |
|---|---|---|---|---|
| `web_search` | TC-010, TC-011, TC-012, TC-013, TC-015 | AD-370, AD-371, AD-372, AD-373, AD-379, AD-429 | T-388, T-389, T-390, T-391, T-397, T-398, T-399, T-461, T-485, T-486 | Sync / async |
| `image_search` | TC-011, TC-014, TC-015 | AD-371, AD-387, AD-390 | T-389, T-407, T-486 | Sync / async |
| `web_open` | TC-015, TC-016, TC-062, TC-063 | AD-374, AD-378, AD-379, AD-390, AD-412, AD-436 | T-392, T-397, T-399, T-411, T-453, T-521, T-522 | Sync / async |
| `web_read` | TC-017 | AD-382, AD-383, AD-384, AD-392, AD-430 | T-401, T-404, T-489 | Sync / async |
| `web_find` | TC-017 | AD-384, AD-392 | T-404, T-414 | Sync / async |
| `web_links` | TC-017 | AD-376, AD-382, AD-384 | T-394, T-401 | Sync / async |
| `web_traverse` | TC-018 | AD-377, AD-400, AD-412 | T-396, T-426, T-427, T-444 | Sync / async |
| `browser_session_create` | TC-019 | AD-375, AD-399, AD-403 | T-393, T-424, T-425, T-454, T-462 | Sync |
| `browser_navigate` | TC-019, TC-062 (status issues) | AD-374, AD-376, AD-400, AD-412 | T-392, T-396, T-426, T-427 | Sync |
| `browser_observe` | TC-020 | AD-376, AD-391, AD-397 | T-394, T-424 | Sync |
| `browser_interact` | TC-021 | AD-376, AD-397, AD-400, AD-402, AD-405, AD-412 | T-394, T-395, T-431 | Sync |
| `browser_screenshot` | TC-022, TC-061 | AD-376, AD-387, AD-392, AD-430 | T-394, T-488 | Sync |
| `browser_session_close` | TC-019 | AD-399, AD-405, AD-412 | T-424, T-444 | Sync |
| `document_open` | TC-023, TC-024, TC-025, TC-034 | AD-380, AD-381, AD-395, AD-420, AD-430 | T-400, T-402, T-418, T-463, T-497 | Sync / async |
| `document_inspect` | TC-026 | AD-381, AD-382, AD-385, AD-388 | T-400, T-405, T-408 | Sync / async |
| `document_read` | TC-027, TC-033, TC-034 | AD-383, AD-384, AD-385, AD-388, AD-420 | T-403, T-404, T-405, T-408, T-455, T-456, T-489 | Sync / async |
| `document_find` | TC-028 | AD-384, AD-390, AD-412 | T-404, T-415 | Sync / async |
| `document_tables` | TC-029 | AD-386, AD-388, AD-392 | T-405, T-406, T-408 | Sync / async |
| `document_render` | TC-030 | AD-385, AD-388, AD-389, AD-394 | T-405, T-455, T-488 | Sync / async |
| `document_media` | TC-030 | AD-387, AD-388, AD-389 | T-408, T-409 | Sync / async |
| `image_open` | TC-023, TC-031, TC-034 | AD-380, AD-387, AD-391, AD-420 | T-402, T-407, T-418 | Sync / async |
| `image_inspect` | TC-031, TC-033 | AD-387, AD-390, AD-421 | T-407, T-457, T-488 | Sync / async |
| `image_transform` | TC-032 | AD-387, AD-389, AD-391, AD-394 | T-407, T-410, T-412 | Sync / async |
| `image_ocr` | TC-033, TC-034 | AD-383, AD-387, AD-389 | T-403, T-407, T-410 | Sync / async |
| `artifact_get` | TC-035, TC-036, TC-037, TC-061 | AD-392, AD-394, AD-397, AD-430 | T-413, T-417, T-421, T-439, T-487, T-490, T-497, T-498, T-513 | Sync |
| `artifact_release` | TC-037, TC-058 | AD-394, AD-397, AD-430, AD-435 | T-421, T-490, T-508, T-509, T-510, T-511, T-512 | Sync |
| `source_verify` | TC-039, TC-040 | AD-379, AD-392, AD-393, AD-413 | T-399, T-413, T-416, T-446 | Sync / async |
| `quotation_verify` | TC-041 | AD-383, AD-384, AD-392, AD-393 | T-415 | Sync / async |
| `citation_get` | TC-038 | AD-391, AD-392, AD-394 | T-414 | Sync |
| `capabilities_get` | TC-042, TC-043 | AD-368, AD-416, AD-429 | T-386, T-449, T-452, T-484 | Sync |
| `operation_status` | TC-044 | AD-410, AD-411, AD-412 | T-420, T-443 | Sync |
| `operation_results` | TC-045 | AD-394, AD-411, AD-412, AD-430 | T-420, T-443, T-489 | Sync |
| `operation_cancel` | TC-046 | AD-405, AD-411, AD-412, AD-413, AD-414 | T-422, T-444, T-445, T-446 | Sync |

### Design validation performed

- All 32 tools match the architecture inventory and reference 124 shared definitions.
- All schema definitions validated against the Draft 2020-12 meta-schema using jsonschema; local references resolve.
- All 32 representative minimal/normal tool requests validated; all 32 forged application-context requests rejected.
- 13 additional invalid cases rejected (including conflicting source selectors, host file paths, zero page index, arbitrary browser script, async browser navigation, missing crop geometry and invalid verification requests).
- Eight envelope/result assertions checked completed, partial, accepted, failed and typed operation-result behavior.
- No runtime service, authorization enforcement, network isolation, parser behavior, transport, TLS or architecture acceptance tests have been executed. Numeric deployment limits, exact pinned MCP revision/SDK and provider implementations still require implementation-stage validation.

### Acceptance boundary

TC-047 through TC-056 and the companion registry are accepted; TC-057 and TC-058 supplement the contract. Designate this contract and registry as active implementation documents (`docs/contracts/TOOL_CONTRACT.md` and `docs/contracts/TOOL_SCHEMAS.json`); retain historical review revisions in the archive if desired. The Provider Contract has subsequently been accepted. Next review: PRP-001-FOUNDATION. No service implementation begins merely by adopting this contract.

## TC-057: Explicit optional translation and model-assisted OCR

**Status:** Accepted (amended by the maintainer, 2026-12-18, contract revision 24). **Authority:** AD-369, AD-383, AD-385, AD-387, AD-401–402, AD-421–422; PC-063.

This is the adopted pre-implementation amendment to wire contract 1.0. No new tools or architecture decisions. The following three schema definitions change; all other definitions and tool registry records remain unchanged.

- document_read_input: interpretation capability translation requires nonempty target_language; optional allow_model_assisted_ocr (default false) and ocr_provider require method=ocr when opt-in is true or a provider is selected.
- image_ocr_input: optional allow_model_assisted (default false); existing provider preference remains supported.
- Processing: optional model_assisted, target_language and bounded safe material_configuration name/value list. Generated outputs and model-assisted OCR require actual provider/model/material_configuration; model-assisted OCR kind is ocr, translation kind is generated with target_language.

Translation acts only on authorized selected content, explicitly requested with target language, and returns original-language content and separate attributed translated content, bounded or referenced. A consumer may submit recognized image text as an authorized supplied text artifact and request translation. No silent translation, replacement or source rewriting. Conventional OCR is default. Model-assisted OCR requires explicit opt-in, compatible enabled authorized provider and applicable disclosure, even for local endpoints. Preserve native/conventional/original availability and report limitations when optional intelligence fails. Material configuration records actual non-secret material settings, bounded scalar name/value pairs with unique names; secrets, private endpoints and unrelated identities are excluded. Empty list is allowed only when no safely disclosable material settings beyond existing attribution apply, with limitations reported as appropriate.

**Permission.** `intelligence` is a permission name, not a tool, granted as `browser_render` is (TC-062): in `credentials.*.permissions` or by an OAuth scope mapping, allowed by the `advanced` and `full` profiles and by a custom profile that lists it. It is implied by no tool permission. It is required to send content to an intelligence provider: `interpretation` in `document_read` and `image_inspect`, and model-assisted OCR in `image_ocr` (`allow_model_assisted`) and `document_read` (`allow_model_assisted_ocr`). A caller without it receives the deterministic result, or conventional OCR, with an `access_restricted` issue, and nothing is sent. `capabilities_get` reports capability `intelligence` as `enabled` or `disabled` for the caller, and `document_read.interpretation`, `image_inspect.interpretation`, `document_read.model_assisted_ocr` and `image_ocr.model_assisted` as `enabled` when the caller holds `intelligence` and a serving instance declares the capability, `unavailable` when one declares it but none serves, and otherwise `disabled`.

The canonical TOOL_SCHEMAS.json incorporates this amendment. Eleven targeted request/attribution assertions passed at design review; no runtime conformance claimed. All 32 public tools remain. For internal routing and attribution see PROVIDER_CONTRACT.md PC-063.

## TC-058: Explicit artifact release

**Status:** Accepted. **Authority:** AD-394, AD-397, AD-408–409, AD-412, AD-430, AD-435.

This is an additive amendment to wire contract 1.0. It adds one tool, `artifact_release`, with three schema definitions (`artifact_release_input`, `artifact_release_result`, `artifact_release_output`) and its registry record. The `Artifact` definition's `availability` also takes the value `released`; no other existing definition or tool record changes.

`artifact_release` takes `artifact_uri` (the `grenslan://artifacts/<opaque-id>` form) and optional synchronous `execution`. It is synchronous only. A successful release answers `completed` with the same `artifact_uri` and `state: released`.

Only the artifact's owner may release it: the exact application, user, agent and instance context it was published for, while that context is permitted `artifact_release` and the tool is in its profile. Release does not require `artifact_get` permission. Every other object-level request (another owner, or an unknown, malformed, forged or forgotten URI) fails with the same `not_found` issue that `artifact_get` gives for an unknown artifact, so the answer never discloses whether the artifact exists. On REST it is HTTP 404 (TC-050). A context not permitted `artifact_release`, or without it in its profile, receives the same tool-level answer as for any other tool (TC-048, TC-050), which discloses nothing about any artifact.

Release acts on any record its owner can still see through `artifact_get`: a live artifact, or one remembered as expired, corrupt or unavailable. It removes the artifact at once. Afterwards `artifact_get`, `GET /api/v1/artifacts/{artifact_id}` and MCP `resources/read` answer the URI as an unknown artifact (`not_found`, HTTP 404), and the artifact's bytes return to the artifact storage budget. A transfer already in progress completes with the verified bytes; the retained file is removed, and its bytes freed, when the last active reader ends. An inline `artifact_get` answer made after its artifact was released, `completed` with the content or `partial` when the content does not fit, reports the artifact with `availability: released`; these are the only answers in which that value appears. A release by the owner ends the explicit expired or unavailable answer for that record; TC-037 and TC-050 are otherwise unchanged.

A repeated release by the same owner answers `completed` with `state: released` while the service still remembers the released record in its bounded record of ended artifacts; after that it answers `not_found`. Released records are removed on revocation like other records.

Release is admitted synchronous work: it takes an admission slot, is bounded by the call's deadline and is tracked by the shutdown drain. A consumer that wants the bytes keeps its own copy before releasing; release is not a recovery or undo operation.

The canonical TOOL_SCHEMAS.json incorporates this amendment. 33 public tools; 127 shared definitions.

## TC-059: User logins and the browser write guard

**Status:** Accepted (approved by the maintainer on 2026-12-05; amended 2026-12-10, Revision 24). **Authority:** AD-376, AD-396–405, AD-412, TC-021, TC-048.

This is an additive amendment to wire contract 1.0 and to TC-021. It adds the `fill_login` action variant to `browser_interact_input`, a REST-only login route, and the `browser_authenticate` permission.

**Effect established by the write guard.** Every browser session, including transient sessions used by rendered retrieval, runs under a write guard. The guard refuses any request whose method is not GET, HEAD or OPTIONS (including `sendBeacon`), except the allowance of the action running at that moment: for a permitted form submission, one request with the method and to the action URL of the submission the element makes; for a login form's submission, one such request on the supplied login's origin. The submission an element makes is its own: a submit button's `formmethod` and `formaction` override its form's method and action URL, and any other element of the form submits as the form's first submit button does, as Enter in a field does. An allowance ends when the action's page commits a new document, so the page that loads gets none of it. Service workers are blocked; shared workers are closed before their script runs and reported as a refused request with method `SHAREDWORKER`; WebSocket, WebTransport and other connections the guard cannot inspect are refused. Refused requests are reported in the next `browser_interact` or `browser_observe` answer by method and origin only, except background writes, below. An action whose possible effects the guard bounds in this way has an effect that is "reasonably established" in the sense of TC-021: scrolling, expanding, following a permitted link, submitting a GET form without a multi-line, editable, payment or file field, and clicking other buttons (cookie banners, "load more", buttons that start a download) are allowed under ordinary `browser_interact` permission. Every other form submission is denied. Filling a `textarea`, an editable region or a payment field is denied with no permission that grants it; purchases, messages and comments are not offered at any authorization level.

**Background writes.** A refused request is a background write when it is not a WebSocket, WebTransport or other connection, not a shared worker and not a navigation, and it is a beacon (`sendBeacon` or a hyperlink `ping`), or its host is not the same site as the host of the page's top-level document when it is made, or its host is listed in the browser provider's `background_write_hosts`. While a `submit` or `authenticate` action runs, only a beacon is a background write: any other refused write might be the action's own effect. Two hosts are the same site when they are equal, when both are DNS names and share their last two labels, or when one is a single-label name and the other ends with a dot followed by it, compared in lower case without a trailing dot; a host or page host that cannot be read makes the request not a background write. A background write is refused like any other. It is not reported as an issue: each capture an answer publishes records the number refused since the previous answer of the session as the condition `background_writes_refused:<n>`, and an answer that publishes no capture does not report them. Every other refused request is reported as above. A background write does not make an action's effect uncertain. The provider logs the origins of the background writes it counts for each answer, at most 16, without paths, at the service's normal log level. A request to another site that loads part of the page's content is also a background write, so a page can be answered `completed` without that content; this is an accepted limitation.

**Links and unloadable pages.** A link is followed only when its destination is within the session's network scope; otherwise the answer is `access_restricted` and nothing is clicked. An action that leads to a page that cannot be loaded answers `failed` with `network_error`, and the session stays open.

**Accepted risk.** A site can change state through a plain GET request (for example a link that confirms a purchase or an unsubscription). The guard cannot distinguish such a request from reading, and a session in which a login was submitted can therefore perform such a change through a link or button. Deployments and consumers are told so in the service documentation and release notes.

**Login forms.** A login form is a form whose action URL is on the login's origin, whose method is GET or POST, and which has exactly one password input, whose autocomplete is not `new-password`, and at least one username field (an input of type `text` or `email`, or with autocomplete `username` or `email`). Its method and action URL are those of the submission the element acted on makes, as for the write guard's allowance. Forms that ask for a password to confirm another action, or to set a new one, are not login forms.

**`fill_login`.** `{"type": "fill_login", "element_id", "login_id", "field": "username" | "password"}` types the value of a login supplied through the login route into the identified field. It requires the `browser_authenticate` permission, a login with that ID supplied to this session by the same context, a page whose main-frame origin and whose element's frame origin both equal the login's origin, a field of a login form, and, for `password`, that form's password input. A login form may be submitted once, after `fill_login` typed into that same form element on the current page state; a navigation, an observation or an action that changes the page state forgets what was typed. Otherwise the answer is `unauthorized` (or `not_found` for an unknown login) and nothing is typed. While a login typed into the page is on it, observations capture no DOM and no screenshot and report no value of an input or `textarea`. The value never appears in a tool argument, result, issue, observation, log or diagnostic.

**Login route.** `POST /api/v1/browser/sessions/{browser_session_id}/logins`, JSON body `{"origin", "username", "password"}` with an HTTPS origin (scheme, host and optional port), answers `201` with `{"login_id", "origin"}`. Only the session's own context (application, user, agent and instance) holding `browser_authenticate` may call it; every other caller receives the same `404` answer as for an unknown session. A session holds at most four logins, in memory only; they are discarded when the session closes, expires, is lost or is revoked, or the service stops. The route is not an MCP tool and is not reachable through MCP, so a model cannot supply or read a login.

**Permission.** `browser_authenticate` is a permission name, not a tool: it is granted in `credentials.*.permissions` or by an OAuth scope mapping, allowed by the `advanced` and `full` profiles and by a custom profile that lists it, and never implied by `browser_interact`. `capabilities_get` reports it as capability `browser.authenticate` with status `enabled` or `disabled` for the caller.

Logins are not kept between sessions, one-time codes are not automated, and challenges are not solved.

## TC-060: Browser downloads

**Status:** Accepted (maintainer, 2026-12-06). **Authority:** AD-376, AD-391, AD-394, AD-399, AD-400, AD-402, AD-412, AD-430.

This is an additive amendment to wire contract 1.0. It adds the optional `downloads` array to `browser_interact_result` and `browser_navigate_result`, and makes `page` optional in `browser_navigate_result` when `downloads` is present.

A `browser_interact` action or `browser_navigate` that makes the browser download a file captures it within that call. A download belongs to the call if it starts before the call settles; the call waits for it until the call's deadline. A completed download within the effective `max_download_bytes`, the shared download budget and the operator's per-action download count is published as an `original` artifact with its own browser capture and listed in the result's `downloads`, as an `{artifact, capture}` pair, so the consumer sees the download's requested and final URLs and retrieval conditions. A download that does not complete, exceeds a limit or fails is discarded, never published in part, and reported as an issue; the result is then `partial`. A download started when no call is running is discarded and reported in the next answer. A network download's capture records the URL requested and the URL its bytes came from. A download the page generated (`blob:` or `data:`) records the generating page's main-frame URL as both and carries the retrieval condition `generated_by_page`. Downloads started in another page of the session (a popup) are captured the same way before that page is closed. A navigation whose target is a download does not change the session's document; when the session has no page yet, the result carries `downloads` without `page` and the session still has no page. `page` is absent only for a first navigation that only downloaded. No local path is disclosed; the suggested filename may appear, cleaned, as `metadata.filename`. Downloaded files are never opened or executed by the browser path.

The canonical TOOL_SCHEMAS.json incorporates this amendment: a `BrowserDownload` definition (`artifact` and `capture`, both required), the `downloads` array (at least one item) on both results, and `browser_navigate_result` requiring `page` or `downloads`. 33 public tools; 128 shared definitions.

## TC-061: Browser capture provenance

**Status:** Accepted (maintainer, 2026-12-07). **Authority:** AD-376, AD-391, AD-392, AD-394, AD-430.

This is an additive amendment to wire contract 1.0. It adds the optional `browser` object to `Capture` and the optional `capture` to `artifact_get_result`.

A capture made by a browser (`method: browser`) records the browser session and page state it came from in `browser`: `browser_session_id`, and `page_state_id` when the capture came from a page state. For a screenshot or DOM capture, `page_state_id` is the page state the answer reports, which is the page the bytes show; when the page changed during the call, it is the new page state the answer carries. For a download (TC-060), it is the page state the action that started the download ran on; a download made by a first navigation, when the session had no page, records the session only. The IDs are those the consumer holds; they grant no access (TC-048). A capture made by a transient render of `web_open` (TC-062) carries the transient session's ID as `browser_session_id` and the captured page state as `page_state_id`; that session is closed before the answer is sent, cannot be addressed by any browser tool and is never reusable. When the retrieval cache answers another context from such a capture (TC-062 Freshness, Sharing), the answer carries the same `browser_session_id` and `page_state_id`. This, with the capture's `captured_at`, `requested_url` and `final_url`, is the record TC-022 requires with a screenshot artifact, and it applies to every browser capture.

`artifact_get` returns the capture the artifact was published from in `capture` whenever its answer has `artifact`, including an inline answer about an artifact released during the read (TC-058). An answer refused as expired, corrupt or unavailable carries no `artifact` and no capture. The capture's `cache_status` is the one recorded when it was made and its `media_type` is the artifact's. Access is unchanged: an artifact the caller may not read is `not_found`, with no capture.

The canonical TOOL_SCHEMAS.json incorporates this amendment: a `CaptureBrowser` definition (`browser_session_id` required, `page_state_id` optional, both 1–512 characters), `Capture.browser`, and `artifact_get_result.capture`. 33 public tools; 129 shared definitions.

## TC-062: `web_open` routing and browser rendering

**Status:** Accepted (maintainer, 2026-12-07; amended 2026-12-08, Revisions 21 and 22, 2026-12-09, Revision 23, 2026-12-10, Revisions 24 and 25, 2026-12-11, Revisions 26 and 27, 2026-12-12, Revisions 29 and 30, and 2026-12-19, contract revision 25). **Authority:** AD-374, AD-377–379, AD-390, AD-397, AD-408, AD-410–412, AD-429, AD-436; TC-016, TC-019, TC-059, TC-061.

This is an additive amendment to wire contract 1.0 and to TC-016. It adds the `browser_render` permission, the published rule by which `route: auto` escalates to a browser render, the mapping of HTTP statuses to issues, the retrying of transient statuses, the origin holds by which a Retry-After pauses every retrieval from its origin, and the `retrieval_conditions` values that record a route decision, a retry, a wait for an origin hold and a limitation of a browser capture. The `web_open` schemas change only as TC-063 states.

**Permission.** `browser_render` is a permission name, not a tool, granted as `browser_authenticate` is (TC-059): in `credentials.*.permissions` or by an OAuth scope mapping, allowed by the `advanced` and `full` profiles and by a custom profile that lists it. It is implied neither by `web_open` nor by any browser tool permission. It is required for every browser route of `web_open`: `route: browser`, `render: true`, and the escalation of `route: auto`; it governs browser rendering inside `web_traverse` (TC-018) and `web_search` retrieval (TC-013) in the same way. It does not apply to the explicit browser session tools (`browser_*`), which keep their own permissions. `capabilities_get` reports capability `browser.render` as `enabled` or `disabled` for the caller, and capability `web_open.auto_render` as `enabled` when the operator setting `retrieval.auto_render` is on and `browser.render` is enabled for the caller, otherwise `disabled`. `limits.max_batch_items` reports the operator setting `retrieval.max_batch_urls`.

**Artifact access.** What `web_open` acquires is delivered as artifacts, so a caller must be able to fetch them: the context must be permitted `artifact_get`, with `artifact_get` in its profile. A caller that cannot is refused before anything is fetched or read from the retrieval cache: every item fails `access_restricted`, saying that results are delivered as artifacts this context may not fetch, and the call is `failed`. The same holds for each page of `web_traverse` (TC-018) and `web_search` retrieval (TC-013).

**Requests and batches.** A request with more `urls` than `retrieval.max_batch_urls` is `invalid_request` naming the limit; nothing is truncated. `render: true` with `route: http` is `invalid_request`. `representation` defaults to `original`. Items are acquired in request order, at most `retrieval.batch_concurrency` at a time, and answered in request order whatever the order of completion; duplicate URLs are independent observations. One budget spans the call: every item and every escalation charges the same deadline and download allowance. An item started after the allowance is exhausted fails `resource_limit`; an item not started before the deadline is `timed_out`. The call is `completed` when every item completed, `partial` when some did, and `failed` when none did; an item's failure does not stop the other items.

**Route resolution.** `route: http` uses direct HTTP only. `render: false` with `route: browser` is `invalid_request`, with the message "render: false contradicts route: browser"; like `render: true` with `route: http`, it is found by request validation, before any authorization check and before anything is fetched. `render: false` with `route: auto` turns off every automatic escalation of the item: the image representation below, rule 4 and the challenge escalation. Such an item stays on direct HTTP, and the issue it carries in place of an escalation names `render: false`: `unsupported_capability` where the image representation or rule 4 would have escalated, and the `access_restricted` refusal of TC-063 where the challenge escalation would have. `route: browser`, and `render: true` with `route: auto`, render in a browser: without `browser_render` the item fails `unauthorized`, and without an available browser provider it fails `provider_unavailable`, in both cases before anything is fetched. `route: auto` with `representation: image` renders in a browser when `retrieval.auto_render` is on, the caller holds `browser_render` and a browser provider is available, because a screenshot needs a rendered page; when any of these is missing, the item stays on direct HTTP and returns the original with an `unsupported_capability` issue naming the missing condition: the operator setting, the permission or the browser provider. Otherwise `route: auto` uses direct HTTP first and escalates only under the auto rule. `representation: text` does not by itself cause escalation.

**The auto rule.** An `auto` item escalates from its HTTP result to a browser render only when all of the following hold:

1. The HTTP result is complete, its HTTP status is 2xx, and the media type of the received bytes is `text/html` or `application/xhtml+xml`.
2. The HTTP result carries no issue of any kind. In particular `access_restricted`, `unauthorized`, `rate_limited`, TLS and other network failures, and HTTP 401, 403, 407 and 429 responses never escalate under this rule; the only exception is the challenge escalation below. A challenge detected by Grenslan in an otherwise issue-free HTTP result is not itself an issue of that result for this clause; it is governed by clause 3 and TC-063.
3. No challenge marker was detected. A response with a detected marker escalates only by the challenge escalation below (TC-063).
4. Parsing the first `retrieval.auto_render_inspect_bytes` of the HTML, without executing scripts or fetching anything, finds at least one `script` element and fewer than `retrieval.auto_render_max_text_chars` characters of visible text: text outside `script`, `style`, `noscript` and `template` elements, with whitespace collapsed.
5. The operator setting `retrieval.auto_render` is on, the caller holds `browser_render`, a browser provider is available, and the request does not set `render: false` (Route resolution).

When 1 to 4 hold but 5 does not, the HTTP result is returned with an `unsupported_capability` issue saying that the page appears to need rendering and naming the missing condition: the permission, the browser provider or the operator setting.

**Challenge escalation.** An `auto` item whose HTTP response has a 2xx, 403 or 503 status escalates to a browser render when all of the following hold: the request sets `challenges: pass` and TC-063 honors it; a challenge marker was detected in the response's headers or in its inspected body (the first `retrieval.auto_render_inspect_bytes`); the result carries no issue other than the one its status maps to under HTTP statuses below, which is none for a 2xx response, `retrieval_failed` for a 503 response and `access_restricted` for a 403 response; condition 5 holds, which includes that the request does not set `render: false`; and the call's deadline and download allowance are not exhausted. Conditions 1 and 4 do not apply: a 2xx challenge page need not look like a script-only page. A marked 403 or 503 that also carries any other issue, such as `unauthorized`, does not escalate. No other HTTP result with an issue escalates: a 403 or 503 without a detected marker, a response with a marker when `pass` is not asked for or not honored, a 401, 407 or 429 response, and a TLS or other network failure all stay on direct HTTP. A marked 2xx, 403 or 503 response that does not escalate fails the item `access_restricted` as a refused challenge (TC-063); when `pass` was honored but condition 5 does not hold, its issue names the missing condition. When the budget is exhausted, the item fails with the budget issue, as any escalation does.

When an item escalates, the bytes of its HTTP attempt are discarded and the item reports the browser capture only. Every escalation charges the call's budget: an escalation attempted once the download allowance is exhausted, or a render the deadline ends, fails the item with `resource_limit` or `timeout`. A render that fails after escalation is reported as that failure; the item never falls back to the discarded HTTP bytes. An item that fails this way after a challenge escalation still carries the challenge record of TC-063.

**HTTP route outputs.** A complete HTTP result is published as an `original` artifact with a capture of `method: http` and `cache_status: live`, so two live acquisitions of identical bytes have distinct capture IDs. `original` and `metadata` are satisfied by that artifact and its capture and artifact metadata. When the deployment does not produce `text`, `structured`, `html` or `image` from an HTTP original, the original is returned with an `unsupported_capability` issue saying the representation was not produced, and nothing is decoded or extracted. Provider outcomes keep their distinctions: an outage, an access restriction, a rate limit with `retry_after_ms`, an error page and a true empty body are answered differently. A response whose status maps to `retrieval_failed` under HTTP statuses below is complete in this sense: its page is published as the original and the item is `partial`.

**Browser route outputs.** A render runs in a transient session (PC-029) with the operator's default identity profile, counted against the application's browser session limits, under the browser provider's own network scope and the write guard of TC-059. The session is never addressable by a browser tool and is closed before the answer is sent, also on failure or cancellation. The render waits for the bounded readiness of TC-019 and reports an incomplete render as `partial` with an issue. Whether the page has content in closed shadow roots cannot always be determined; that limitation is recorded as the capture condition `shadow_roots_undetermined`, not as an issue, so a render that is otherwise clean is `completed`. Requests the write guard refused as background writes (TC-059) are recorded as the condition `background_writes_refused:<n>`, the number refused during the render, not as an issue, so they do not make a render `partial`. Frames and open shadow roots are read as TC-020 states: each content frame's DOM is published as its own `original` artifact of the same capture after the page's DOM, with `representation: text` the item's `frames` returns each content frame's text, sharing `text_chars` with the page's own `content`, the page's first, and `content` stays the page's own text. Frames whose document did not load are recorded as the condition `frames_not_loaded:<n>`, summed over the render; frames or open shadow content that the render could not read remain an issue, and the item is `partial`. The rendered DOM is published as an `original` artifact (`text/html`) of a capture with `method: browser` and `cache_status: live`, whose `browser` object is as TC-061 states for transient renders. With `representation: text` the bounded rendered text is also returned inline as `content`; with `image` a PNG screenshot artifact is also published; with any other representation that the render does not produce, the DOM artifact is returned with an `unsupported_capability` issue. A render charges the call's deadline, and the bytes it captures (DOM and screenshot) to the call's download allowance; the page's own subresource traffic inside the browser is not metered against that allowance.

**Provider fallback.** The operator's `routing.retrieval` and `routing.browser` lists order the instances of each route. An item is acquired by the first instance of its route that is serving. When that instance fails the item with a failure of its own, `provider_unavailable` or an `internal_error` it reports, and not with an answer from the source, the core tries the next serving instance of the same route, each at most once and in order. An answer from the source never moves an item to another instance: an HTTP status, a challenge, a redirect refused by policy, a TLS failure, a connection the source refused or reset, a timeout, and an empty or short page are answered as they are. A destination that the instance's network scope refuses is refused for the item; no other instance is tried for it, so fallback never reaches a destination the first instance would refuse. Each attempt charges the item's deadline and download allowance and draws on the call's shared retries, and origin holds apply to every instance. On the browser route, fallback happens only while the transient render session is created; a session that fails once created is answered as that failure. The capture names the instance that produced it in `provider`, and an item that fell back records the condition `provider_fallback:<n>`, n being the number of instances that failed before it, with one `informational` issue for each, naming it in `provider`. When every instance fails, the item answers the last failure, with an issue for each instance naming it in `provider`. `browser_session_create` falls back likewise when it creates a session, never afterwards (PC-038).

**HTTP statuses.** The final HTTP status of an item's response maps to an issue by one table, on both routes. On the browser route the status is that of the captured page's own document response (PC-067). `browser_navigate` uses the same table for the page it loads.

| Status | Issue | Message on the HTTP route | Message on the browser route |
|---|---|---|---|
| 401 | `unauthorized` | "the source requires authentication" | "the page answered HTTP 401, which restricts access" |
| 403 | `access_restricted` | "the source refused access" | "the page answered HTTP 403, which restricts access" |
| 407 | `access_restricted` | "the source requires proxy authentication" | "the page answered HTTP 407, which restricts access" |
| 429 | `rate_limited`, with `retry_after_ms` when known | "the source is limiting the rate of requests" | "the source is limiting the rate of requests" |
| any other status of 400 or above | `retrieval_failed` | "the page answered HTTP {N}" | "the page answered HTTP {N}" |
| below 400 | none | | |

`{N}` is the status. A `rate_limited` issue is retryable; `unauthorized` and `access_restricted` status issues are not; a `retrieval_failed` issue is retryable when its status is one of the retried statuses below. A status issue carries `retry_after_ms` whenever the response's Retry-After is known. On the HTTP route, a 401, 403, 407 or 429 response fails the item with its issue unless the challenge escalation applies, and its body is not kept; it is inspected only as TC-063 states. Any other status of 400 or above does not fail the item: the page is kept and published as the original, and the item is `partial` with its `retrieval_failed` issue. On the browser route, every status issue, 401, 403, 407 and 429 included, keeps the rendered page: its outputs are published and the item is `partial` with the status issue. The asymmetry is intended: a browser shows what the source served, as a person would see it, while the HTTP route keeps no body of a refusal beyond the in-memory inspection prefix of TC-063. On either route a challenge page is never kept or published (TC-063). An error page is never `completed`, and it never escalates under the auto rule, whose clause 1 requires a 2xx status.

**Retries.** An item whose final response has status 408, 425, 429, 500, 502, 503 or 504 is retried: on the HTTP route by the direct HTTP provider repeating the request, and on the browser route by reloading the page in the same transient session. No other status is retried, nor 404 or 410, nor a TLS failure or a refusal by network policy. On the HTTP route, a connection that failed before any response arrived is also retried, under the same bounds, reserve and backoff, and those retries count in `retried:<n>`. A retry is the same request after a pause, never a new identity, route, profile or header set. Retries are bounded by the `limits.max_retries` of the provider instance serving the route and by the call's deadline, and no attempt starts after the deadline.

- **Reserve.** A retry leaves room after its pause for the attempt it starts. The reserve is the longer of 250 ms and the time taken by the attempt being repeated: on the HTTP route, the time from that attempt's start until the retry is decided, including the read of its inspected body prefix; on the browser route, the duration of the last navigation. The room is the time left before the call's deadline less the reserve. When the room is zero or less, there is no retry. The reserve applies to the retry of a connection that failed before any response as it does to the retry of a response.
- **Backoff.** Without a Retry-After, the pause before retry `k` (k = 0 for the first retry) is drawn uniformly from [0, min(4 s, 250 ms · 2^k, room)), the room being as above. The draw never decides whether to retry: only no room, or a Retry-After that does not fit, does.
- **Retry-After.** A Retry-After given as delta-seconds or as an HTTP-date is honored. There is a retry only when the time it asks for is shorter than the room; when that time is equal to the room or longer, there is no retry, and the item's status issue carries it as `retry_after_ms`. The pause is the time asked for plus a uniform random spread of 0 to 10% of that time, clipped to the room, so it is never shorter than the time asked for and always leaves the reserve. A Retry-After that is in the past, unparseable or negative counts as absent.
- **Challenges.** A response that carries a challenge marker, in its headers or in its inspected body prefix, is never retried; it is answered as it stands. A rendered page with a detected marker is never reloaded: it goes to the challenge wait or the refusal of TC-063.
- **Origin holds.** A Retry-After pauses every `web_open` retrieval from its origin, not only the item that received it. A final response with status 429 or 503 that carries a usable Retry-After, one that does not count as absent under Retry-After above, and in which no challenge marker was detected, holds its origin until the time it asks for; a 429 or 503 without a usable Retry-After, and a response with a detected marker, create no hold. On the HTTP route, the direct HTTP provider creates the hold for a response it is about to retry, and the core creates it for the response the item answers, after its own challenge detection; on the browser route, the core creates every hold, from the page's own document response (PC-067), keyed on the page's URL, after its challenge detection. The origin is the scheme, the host, compared without regard to case, and the effective port of the response's URL after redirects; a URL from which no origin can be taken is never held and never waits. Holds are keyed by origin alone, not by application, provider instance or route: they are shared by the items of a call, by calls and applications, and by both routes. They are kept in the memory of the service process only, are not shared between processes and are lost on restart. Before every attempt that would send a request to an origin, the first attempt, each retry, and each navigation and reload of a transient render, the origin of the URL about to be requested is checked. When it is not held, the attempt proceeds. When it is held and the time left before the call's deadline, less the time until the hold ends, is at least the reserve above (the longer of 250 ms and the duration of the previous attempt or navigation, and 250 ms before a first attempt), the item waits until the hold ends, the wait charging the call's deadline, and then proceeds. Otherwise no request is sent, the response of an earlier attempt is not used and no capture is published: the item fails `rate_limited`, retryable, with the message "the origin asked for a pause before further requests" and `retry_after_ms` the time until the hold ends, in milliseconds rounded up and at least 1. A retry's pause after a Retry-After already waits the time asked for, so the hold its response created does not delay it further. A later Retry-After from the same origin extends its hold and never shortens it. A redirect hop into a held origin is not checked; the hold applies from the next attempt. A hold lasts at most `retrieval.max_origin_hold_ms`; a longer Retry-After still governs the item's own retry and answer as stated above. At most `retrieval.max_origin_holds` holds are kept: a hold that has ended is dropped, and when the table is full the hold ending soonest is evicted. Either setting at 0 turns origin holds off. The browser session tools neither create nor obey holds, and a page's own subresource requests are not held. Holds are shared across applications because the origin sees one Grenslan; from a wait or a `rate_limited` answer, an application can learn that some request to the origin recently drew a Retry-After and roughly when the hold ends, but not the URL path, application, user or content of that request. For the same reason one application's request can pause an origin for every other application: a single 429 or 503 with a long Retry-After on any path of an origin, whether drawn by accident or on purpose, holds the whole origin for up to `retrieval.max_origin_hold_ms`.
- **Cost.** Every attempt charges the call's deadline. On the HTTP route, the bytes each attempt reads are charged to the call's download allowance, and an attempt that is retried stages nothing. On the browser route, the page's own traffic stays unmetered, as for any render.
- **Answer.** When the retries end, the last attempt's result is answered. When no retry is left or none fits, that is the current response or page, answered under HTTP statuses above. On the HTTP route, a last attempt that failed before any response arrived answers that failure, and one the deadline cut answers `timeout`; the response of an earlier attempt is not used. When the deadline has passed by the time a retry's attempt would start, the item answers `timeout`. On the browser route, a reload whose navigation fails, or whose page cannot be observed, answers that failure, and the page from before the reload is not used; when the deadline has passed by the end of the pause before a reload, no reload starts and the page already observed is answered. A retry or reload that an origin hold stops is answered as Origin holds states. A capture whose answer came after retries records `retried:<n>`, where n ≥ 1 is the number of retries.

`browser_navigate` and the other browser session tools never retry; the caller drives the page and can reload it.

**Freshness.** `web_open` keeps a bounded retrieval cache: an index of the answered items of earlier calls, which references their captures and artifacts and holds no copy of their bytes. It is kept in the memory of the service process only, is not shared between processes and is lost on restart.

- **Scope and key.** The operator setting `retrieval.cache_sharing` decides which contexts an entry can answer. With `owner`, the default, an entry belongs to the exact context that made it: application, user, agent and instance, and is never used for another context. With `application`, an entry that may be shared (Sharing) also answers every other context of the same application; with `all_applications`, every context of every application, which is the operator's authorization to pool across organizations (AD-408). An entry that may not be shared belongs to the context that made it under every setting. `cache.share_eligible_public_content` applies to search and has no effect on this cache. An entry answers only a request with the same URL, as given, the same `route`, `render`, `representation` and `challenges`, the same allowance for inline text, the same configured instances of each route, and the same effective authorization to render (`browser_render` and `web_open.auto_render`) and to proceed through challenges (`browser_challenge` with the operator's policy).
- **What is kept.** An item is kept when its final answer, after the call's output limit was applied, is `completed`, or `partial` with no retryable issue, no `timeout` issue and no `resource_limit` issue other than the one saying that the rendered text was cut at the requested length; the call did not trim it to fit its output limit; it carries no `challenge_not_cleared` condition; and it references at least one artifact. A rendered text cut at the requested length, marked `omitted`, is kept: acquiring the page again with the same allowance for inline text, which is part of the key, cuts it the same way. Failures, challenge records, and canceled, timed-out and interrupted items are never kept. Only an answer that a call acquired live is kept, and it replaces an earlier entry for the same request. An item is kept only once its call's outcome is built, so an item whose artifacts the call releases, because the outcome would not fit the output limit or could not be built, is never kept.
- **Sharing.** With `application` or `all_applications`, a kept entry may be shared only when the response it was made from carried neither the `no-store` nor the `private` directive of `Cache-Control`, carried no `Set-Cookie` header unless its `Cache-Control` held the `public` directive, and its provider could read that response's `Cache-Control`, as the provider reports them (PC-067). That response is the final response of an item acquired over direct HTTP, and the page's own document response of a browser render. `web_open` sends no credentials and every context sends the same request, so no other request header makes an answer differ between contexts. A context answered from an entry another context made receives the same observation: the same capture, with the same `capture_id`, `captured_at`, URLs, `method`, conditions and, for a browser render, `browser` block, whose transient session is closed and gives no access (TC-048); its own `source_id` for the final URL; and its own artifacts. For each artifact the entry references, that is the context's own live artifact of the same bytes when it holds one, otherwise a new artifact with its own `artifact_id`, URI and `created_at`, and the same `sha256`, `size_bytes`, media type, metadata and `expires_at` as the artifact of the acquisition. Each context's artifacts are delivered, released and revoked on their own; releasing one never affects another context's. The bytes are kept once: each artifact counts its full size against its application's share of `cache.max_artifact_bytes_per_application`, and the bytes count once against `cache.max_artifact_bytes`. When a new artifact would exceed the application's share, the item fails `resource_limit`, retryable, "the artifact storage limit is reached; retry later", without network or browser activity, and artifacts already created for the item are released. When the call's outcome cannot be built or does not fit its output limit, the new artifacts its items received are released with those it acquired live.
- **Life.** An entry lasts at most `cache.artifact_lifetime_ms`, and ends when the bytes of any artifact it references are no longer kept: when every artifact of those bytes, in every context, has expired, been released or been removed because its publisher can no longer reach its owner, or when they are found corrupt or unavailable. With `owner` those are the artifacts of the context that made the entry. At most `retrieval.cache_max_entries` entries are kept, across all contexts; when the table is full, the oldest entry of the context that made the most entries is dropped, the oldest overall between contexts that made as many, so one context filling the table pushes out its own entries before another's. Using an entry never extends the life of its artifacts.
- **`default`** answers from an entry kept less than `retrieval.reuse_ms` ago, without any network or browser activity, unless the response it was made from carried the `no-store` directive of `Cache-Control`; otherwise the item is acquired live. Other caching directives and the response's own freshness lifetime (`max-age`, `Expires`) are not consulted.
- **`cache_only`** answers from any entry the context can use, of any age, `no-store` included, and never causes network or browser activity. Without one the item fails `not_found`, "no retained copy of this page is available". It is answered before the item's deadline and download allowance are checked, and uses neither.
- **`revalidate`** checks an entry the context can use with its source. For an entry acquired over direct HTTP whose response carried an `ETag` or `Last-Modified`, the direct HTTP provider sends one conditional request, under origin holds and retries as for any attempt. A 304 answers the entry as `revalidated`: nothing is staged, only the response head is read, the capture keeps its `capture_id` and `captured_at`, its `revalidated_at` is the time of the check, and the entry counts as kept at that time. Any other response is answered as a live acquisition of the item; a 404 or 410 also ends the entry, for every context it answers. An entry without either validator, and an entry acquired by a browser render, cannot be checked conditionally: the item is acquired live, by the entry's route, and its capture records `revalidation_unconditional`. Without an entry the item is acquired live.
- **`fresh_independent`** never reads the cache and never shares another request's acquisition; it is always acquired live, its capture is a new observation with its own `capture_id`, also when its bytes are identical, and it replaces the entry for its request.
- **The answer from an entry** is the kept item: the same capture, with `cache_status` `hit` or `revalidated`, the same `capture_id`, `captured_at` and conditions, and, for the context that made the entry, the same `source_id` and artifact references, for another context those of Sharing, each artifact with its current state. It charges no download allowance and stages nothing; it counts against the call's output limit like any item.
- **Shared acquisition.** While a `default` item is being acquired live, an identical `default` request from a context the entry would answer (the same key) does not start its own acquisition: it waits for that one. A waiting item in the same call is answered from the acquiring item's answer as soon as it is ready; a waiting item in another call is answered once the acquiring call's outcome is built and the item was kept. Either answer is a `hit` whose capture records `coalesced`. When the acquisition is not kept, fails, is canceled or times out, or its response carried `no-store`, no waiting item uses it, and a waiting item of another context does not use it when it may not be shared: each acquires on its own, its waiting time charged to its own deadline. Ending a waiting item, by cancellation or by its deadline, never affects the acquisition it waited for. `cache_only`, `revalidate` and `fresh_independent` items never wait for or share an acquisition. With `retrieval.reuse_ms` at 0, `default` never answers from an entry and no acquisition is shared.
- **Off.** With `retrieval.cache_max_entries` at 0 there is no retrieval cache: `default` and `fresh_independent` both perform a live acquisition, nothing is shared, and `cache_only` and `revalidate` fail the item with `unsupported_capability` without any network or browser activity.
- **Capability.** The capability `web_open.cache` is `enabled` when the caller can use `web_open` and the retrieval cache is on, and otherwise `disabled`.
- **Privacy.** With `owner`, an entry, its key and its URL are visible only to the context that made it, and an entry that may not be shared is so under every setting. With `application` or `all_applications`, a context answered from a shared entry, or from an acquisition in flight, learns that some context in its scope (its application, or with `all_applications` any application) requested the same URL with the same request shape while the entry was kept, and when the page was captured. No answer, issue or log line reveals which application, user, agent or instance made or used an entry, or that context's own artifact or source IDs.

**Recorded conditions.** The capture of an item records in `retrieval_conditions`: `redirected` when its final URL differs from its requested URL; `auto_escalated:script_shell` when rule 4 escalated an `auto` item; `auto_escalated:challenge` when the challenge escalation did; `auto_escalated:image_representation` when `representation: image` sent an `auto` item to the browser; `retried:<n>` when its answer came after n retries; `origin_hold_waited` when its retrieval waited for an origin hold; `background_writes_refused:<n>` when the browser refused n background writes (TC-059) during a render; `frames_not_loaded:<n>` when n content frames of the rendered page did not load (TC-020); `shadow_roots_undetermined` when a browser render could not determine whether the page has content in closed shadow roots, which, if present, may be missing from the captured text and DOM although it is shown on screen and in a screenshot; `coalesced` when the item was answered from another request's acquisition (Freshness); `revalidation_unconditional` when `revalidate` could not check a retained capture conditionally and acquired the item live; and the challenge conditions of TC-063. The route actually used is the capture's `method`.

## TC-063: Bot-detection challenges

**Status:** Accepted (maintainer, 2026-12-07; amended 2026-12-08, Revision 21, 2026-12-09, Revision 23, 2026-12-11, Revision 28, and 2026-12-12, Revision 29). **Authority:** AD-375, AD-376, AD-378, AD-397, AD-412, AD-436; TC-016, TC-018, TC-059, TC-062.

This is an additive amendment to wire contract 1.0. It adds the optional `challenges` property to `web_open_input`, `refuse` (the default) or `pass`, and the `browser_challenge` permission.

**Scope.** TC-063 governs `web_open`, each page of `web_traverse` (TC-018) and each page of `web_search` retrieval (TC-013), whose `challenges` properties it governs in the same way. The explicit browser session tools (`browser_*`) are unchanged by it until a contract amendment defines their challenge handling.

**Detection.** Every `web_open` item is checked for a bot-detection challenge under every setting: the HTTP response's headers and, when its body is one a browser renders as a page (declared `text/html` or `application/xhtml+xml`, declared `unknown/unknown` or `application/unknown`, or without a usable media type), the first `retrieval.auto_render_inspect_bytes` of that body, and the DOM of a browser render together with the headers of its own document response (PC-067), are matched against Grenslan's published, versioned list of challenge markers. The direct HTTP route does not keep the body of a 401, 403, 407 or 429 response; for this check it reads the first `retrieval.auto_render_inspect_bytes` of that body into memory. The prefix is charged to the call's download allowance and is never staged, published, logged or returned on the wire. Markers match the headers, script sources and element structure of known challenge services, not prose, so a page that only discusses a challenge service is not taken for a challenge. The list does not recognize every challenge. A marker identifies challenge pages only; a block page that carries a challenge service's headers but presents no challenge can be taken for one, a known limit of structural detection, and explicit denials are still never circumvented.

**Policy.** Three layers decide whether an item may proceed through a challenge, each of which can only narrow the one above:

1. the operator setting `retrieval.challenges`: `refuse` (the default), `allow_passive` or `allow_checkbox`;
2. the `browser_challenge` permission, granted as `browser_render` is (TC-062) and implied by no other permission, `browser_render` included;
3. the request's `challenges: pass`.

`pass` is honored only when the operator setting is not `refuse` and the caller holds `browser_challenge`. Proceeding through a challenge also needs a browser render, and so `browser_render`, an available browser provider and a request that does not set `render: false`. An item whose request did not ask for `pass`, or whose `pass` is not honored, is handled as under `refuse`; when `pass` was asked for but not honored, the item's `access_restricted` issue names what was missing: the operator setting, `browser_challenge`, `browser_render` or, when the request set `render: false`, that setting. `capabilities_get` reports capability `browser.challenge` as `enabled` when the caller holds `browser_challenge` and the operator setting is not `refuse`, otherwise `disabled`.

**Refusing.** A challenge detected in a 2xx, 403 or 503 HTTP response prevents escalation, and a challenge detected in a rendered page ends the render. The item fails `access_restricted`, with a message saying the page presented an access challenge, and carries the record stated under Provenance.

**Passing.** When `pass` is honored, the HTTP response of an `auto` item that carries a detected marker, with a 2xx, 403 or 503 status, escalates under TC-062's challenge escalation; the other conditions of that rule still apply, and an item whose request sets `render: false` does not escalate. A browser render that finds a challenge waits, within the item's deadline and for at most `retrieval.challenge_wait_ms`, for the check to clear itself, re-checking the page without interacting with it. When no marker remains, the page then shown is captured and returned as the item's content. When markers remain after the full `retrieval.challenge_wait_ms`, the item fails `access_restricted`. When the call's deadline ends the wait before `retrieval.challenge_wait_ms` has elapsed, the item fails with issue `timeout`, retryable, with the message "the call's deadline ended the wait for the access challenge to clear". A challenge detected in a rendered page only by a marker in the headers of its own document response (PC-067), with none in its DOM, cannot be seen to clear, since those headers change only when the page navigates. Those headers are read once the page is ready: a challenge page that has moved on to the checked page by then is judged on the new page's response and DOM, and one that moves on only later is answered as one that did not clear. Under every setting the render does not wait for it: the item is answered at once as a challenge that did not clear, with the refusal of Refusing when it is handled as under `refuse` and otherwise as when markers remain after the wait, and with the record of Provenance; the page is neither published nor reloaded. `allow_checkbox` is accepted by configuration and behaves as `allow_passive` in `web_open`: no part of a challenge is clicked. A `route: http` item cannot wait for a check, so a challenge on it always fails the item `access_restricted`.

**Provenance.** A challenge page is never published or returned as an item's content: a 2xx, 403 or 503 HTTP result that is a challenge page and is not escalated fails the item `access_restricted`. Every item on which a challenge was detected carries `retrieval` with a `capture` whose `retrieval_conditions` include `challenge_encountered` and either `challenge_cleared` or `challenge_not_cleared`. An item that fails because of a challenge, `access_restricted` when it was refused or not cleared within the wait and `timeout` when the deadline ended the wait, still carries `retrieval`: a capture with the `method` of the route that saw the challenge (`http` or `browser`), `cache_status: live`, `requested_url`, `final_url` and `captured_at`, whose conditions are `challenge_encountered` and `challenge_not_cleared`, with `artifacts` empty and no `content`; no byte of the challenge page is published. A capture made by a browser also carries `browser` as TC-061 states. A marker detected in a response whose status is not 2xx, 403 or 503 (a 401, 407, 429, 404 or 502, for example) does not make it a challenge refusal: the item keeps the issue its status maps to under TC-062 (`unauthorized`, `rate_limited`, `retrieval_failed` and so on), and its capture records `challenge_encountered` and `challenge_not_cleared`; the item fails with that issue, and no byte of the page is published. A marked 2xx, 403 or 503 response that is refused, under `refuse` or otherwise, fails the item with the `access_restricted` challenge refusal only: the issue its status maps to, such as the `retrieval_failed` of a 503, is not added.

**Limits.** No CAPTCHA puzzle (image, audio or text) is solved under any setting. No setting switches provider or identity profile, or retries, to get past a challenge: a response carrying a detected marker is never retried and a rendered page carrying one is never reloaded (TC-062); the only route change it allows is TC-062's challenge escalation. Credentialed logins remain TC-059. Access controls such as logins, paywalls and explicit denials, and operator network restrictions, are never circumvented.

The canonical TOOL_SCHEMAS.json incorporates TC-062 and TC-063: the optional `challenges` property of `web_open_input` and the added references in the `web_open` tool record. 33 public tools; 129 shared definitions.

## TC-064: Service health and machine-readable credential output

**Status:** Accepted (maintainer, 2026-12-23, Revision 40, contract revision 26). **Authority:** AD-428, AD-431, AD-438; TC-042, TC-043, TC-048.

This is an additive amendment. It adds one HTTP path that is not a tool, the `health` permission and one operator command output. It changes no tool, schema or envelope of wire contract 1.0.

**Path.** `GET /health` on the service's HTTPS endpoint, with the TLS requirements of AD-428 and the same `Host` and `Origin` checks as every other request. It needs no credential. Any other method is answered 405. The answer is `application/json`, is never cached (`Cache-Control: no-store`), and is produced from state the service holds: no provider is called.

**Answer without a credential.** HTTP 200 and an object with exactly these members:

| Member | Type | Meaning |
|---|---|---|
| `status` | string | `serving`: at least one enabled provider instance is `ready` or `degraded`. `starting`: none is, and at least one enabled instance is `uninitialized` or `initializing`. `unavailable`: neither. |
| `search` | boolean | Whether at least one instance that serves search is `ready` or `degraded`. |

```json
{"status": "serving", "search": true}
```

The listener opens after the first initialization of the enabled instances has ended, so a caller that cannot connect treats the service as not started. `status` describes providers, not each tool: `capabilities_get` remains the answer for a tool (TC-042).

**Answer for a caller that holds `health`.** A request that carries `Authorization: Bearer <credential>` is authenticated as on any protected path (TC-048). An invalid credential is refused with 401 and is never answered in the form above. When the grant holds the `health` permission, the object also has `providers`: an array, ordered by name, of one object per configured provider instance with `name`, the operator's name for the instance, and `state`, one of `uninitialized`, `initializing`, `ready`, `degraded`, `unavailable`, `disabled`, `stopping`, `stopped`. A valid credential without the permission gets the answer without `providers`.

```json
{"status": "serving", "search": true,
 "providers": [{"name": "browser", "state": "unavailable"}, {"name": "searxng", "state": "ready"}]}
```

Neither form carries an endpoint, an implementation name or version, a reason, an issue or an error. Instance names and states are the one exception to the rule of TC-042 that instance identities are never reported, and only for a grant the operator gave `health` to.

**Permission.** `health` is a permission that is not a tool. A credential or an access-token scope may list it. It belongs to no tool profile: a credential's profile neither grants it nor removes it, and it is not reported by `capabilities_get`.

**Stability.** The path, the member names, their types and the values above keep their meaning within wire contract 1.0. Members may be added; a consumer ignores members it does not know. The service's log lines are diagnostics, and their wording is not part of any contract.

**Commands.** `grenslan health`, run where the service runs, asks this path over loopback without a credential. It requires the listener to present the certificate the service is configured with, and exits 0 only when `status` is `serving`; `--json` prints the answer on standard output. The reference image's health check runs it. `grenslan credential new --json` prints exactly one JSON object on standard output and nothing on standard error:

| Member | Type | Meaning |
|---|---|---|
| `token` | string | The new consumer token. It is shown once. |
| `token_sha256` | string | The SHA-256 digest of the token, 64 lowercase hexadecimal characters, for the credential's configuration entry. |

An invalid invocation writes to standard error and exits non-zero. Without `--json` the command prints the `token:` and `token_sha256:` lines it printed before.

**Conformance:** T-527, T-528.

## Review record

| Round | Scope | Status |
|---|---|---|
| TC-1 | Common interface, context, execution and resource identity | Accepted |
| TC-2 | Search, web retrieval and browser | Accepted |
| TC-3 | Document and image processing | Accepted |
| TC-4 | Artifact delivery, citations, verification and operations | Accepted |
| TC-5 | Reconciliation, complete public schemas and conformance | Accepted |
| TC-057 | Optional translation and model-assisted OCR amendment | Accepted |
| TC-058 | Explicit artifact release amendment | Accepted |
| TC-059 | User logins and the browser write guard amendment | Accepted |
| TC-060 | Browser downloads amendment | Accepted |
| TC-061 | Browser capture provenance amendment | Accepted |
| TC-062 | `web_open` routing and browser rendering amendment | Accepted |
| TC-063 | Bot-detection challenges amendment | Accepted |
| TC-064 | Service health and machine-readable credential output amendment | Accepted |

TC-057 adopts no new architecture decision or acceptance criterion. TC-058 is adopted with AD-435 and acceptance criteria T-508–513, in Architecture Revision 15, Checkpoint 014 (contract revision 08). TC-059 and TC-060 are additive amendments to wire contract 1.0 and adopt no new architecture decision or acceptance criterion; contract revision 09, approved by the maintainer on 2026-12-07, adopts them. TC-061 is an additive amendment to wire contract 1.0 and adopts no new architecture decision or acceptance criterion; contract revision 10, approved by the maintainer on 2026-12-07, adopts it. TC-062 and TC-063 are additive amendments to wire contract 1.0, adopted with AD-436 and acceptance criteria T-521 and T-522 in Architecture Revision 20, Checkpoint 019 (contract revision 11, approved by the maintainer on 2026-12-07). Contract revision 12, approved by the maintainer on 2026-12-08 with Architecture Revision 21, Checkpoint 020, amends TC-062 with the mapping of HTTP statuses to issues on both routes and for `browser_navigate`, the retrying of transient statuses, `render: false` and the `retried:<n>` and `shadow_roots_undetermined` conditions, and TC-063 with the inspection of refused bodies and the `timeout` of a challenge wait the deadline ends; both remain additive amendments to wire contract 1.0, TOOL_SCHEMAS.json is unchanged, AD-436 and the text of T-521 are amended to match the `timeout` of a challenge wait, the text of T-522 is amended for `render: false` and `shadow_roots_undetermined`, and no architecture decision or acceptance criterion is added. No runtime conformance tests have been executed by this contract. Contract revision 13, approved by the maintainer on 2026-12-08 with Architecture Revision 22, Checkpoint 021, amends the Retries of TC-062: a retry leaves a reserve after its pause for the attempt it starts, the longer of 250 ms and the duration of the attempt or navigation it repeats, on both routes and for the retry of a failed connection; the backoff is drawn below the room that reserve leaves; a Retry-After is honored only when it is shorter than that room, and its spread is clipped to it; and when the retries end, the last attempt's result is answered, so a last attempt that failed, a deadline-cut attempt and a failed reload answer their failure. It remains an additive amendment to wire contract 1.0; TOOL_SCHEMAS.json is unchanged, and no architecture decision or acceptance criterion is added or changed. Contract revision 14, approved by the maintainer on 2026-12-09 with Architecture Revision 23, Checkpoint 022, amends TC-062 with the origin holds by which a 429 or 503 response's Retry-After pauses every `web_open` retrieval from its origin, on both routes and across items, calls and applications, bounded by `retrieval.max_origin_hold_ms` and `retrieval.max_origin_holds`, with the `rate_limited` answer of an item that a hold stops and the `origin_hold_waited` condition; and TC-063 with the media types whose body prefix is read for challenge markers, the headers of the response that loaded a rendered page, and the immediate answer to a challenge found only in those headers. It remains an additive amendment to wire contract 1.0; TOOL_SCHEMAS.json is unchanged, T-398 covers the origin holds and T-521 the challenge detection, and no architecture decision or acceptance criterion is added or changed. Contract revision 15, approved by the maintainer on 2026-12-10 with Architecture Revision 24, Checkpoint 023, amends TC-059 with background writes: refused requests that are beacons, go to another site than the top-level page's, or go to a host the operator lists, are recorded as the capture condition `background_writes_refused:<n>` instead of being reported as issues, and do not make an action's effect uncertain; and TC-062 with that condition. It remains an additive amendment to wire contract 1.0; TOOL_SCHEMAS.json is unchanged, the text of T-522 is extended to the condition, and no architecture decision or acceptance criterion is added. Contract revision 16, approved by the maintainer on 2026-12-10 with Architecture Revision 25, Checkpoint 024, amends TC-020 with frames and open shadow roots: open shadow content is read as the page's, rendered child frames with content are read into `frames`, labeled with their URLs and bounded together with the page, frames whose document did not load are recorded as `frames_not_loaded:<n>`, and only what could not be read is reported, naming the frames' origins; and TC-062 with the same for renders, frame DOM artifacts and the item's `frames`. It is an additive amendment to wire contract 1.0: TOOL_SCHEMAS.json adds the `FrameContent` definition, `frames` to `browser_observe_result` and `Retrieval`, and the metadata `frame_url` and `frame_inline` (33 public tools; 130 shared definitions). The text of T-394 and T-522 is extended; no architecture decision or acceptance criterion is added. Contract revision 17, approved by the maintainer on 2026-12-11 with Architecture Revision 26, Checkpoint 025, amends TC-062 Freshness with the retrieval cache of `web_open`: an index of kept answers private to the context that made them, reused by `default` for `retrieval.reuse_ms` unless the response carried `no-store`, served by `cache_only` without any network or browser activity, checked by `revalidate` with a conditional request, never read by `fresh_independent`, shared by identical `default` requests in flight, bounded by `retrieval.cache_max_entries`, with a full table dropping the oldest entry of the context holding the most; the `coalesced` and `revalidation_unconditional` conditions; and the capability `web_open.cache`. It is an additive amendment to wire contract 1.0: TOOL_SCHEMAS.json adds the optional `revalidated_at` to `Capture` (33 public tools; 130 shared definitions). No architecture decision or acceptance criterion is added or changed. Contract revision 18, approved by the maintainer on 2026-12-11 with Architecture Revision 27, Checkpoint 026, amends TC-062 Freshness and the browser-capture record: `web_open` may share a kept answer between contexts when the operator sets `retrieval.cache_sharing` to `application` (within one application) or `all_applications` (across applications, the operator's authorization under AD-408); the default `owner` keeps each entry private to the context that made it. Only an answer whose response carried no `no-store` or `private`, and no `Set-Cookie` unless it was marked `public`, is shared, as providers report it in the new `private_response` fact. A context answered from another's entry receives the same capture, including a render's `browser` block, its own `source_id`, and its own artifacts over bytes kept once, each expiring with the acquisition's artifacts and charged in full to its application's share. It is an additive amendment to wire contract 1.0 with no schema change. No architecture decision or acceptance criterion is added or changed. Contract revision 19, approved by the maintainer on 2026-12-11 with Architecture Revision 28, Checkpoint 027, amends TC-018 with the rules of bounded traversal: pages acquired as `web_open` items under one budget, the boundary and redirects, visited pages, link labels read without running the page, `next` links that keep their page's depth, documents listed and never fetched, text shared evenly under `retrieval.traverse_text_chars`, the `documents`, `unvisited` and `skipped` results, a status under which the caller's own bounds are not a shortfall, and the operator's `retrieval.robots` setting; and TC-062 and TC-063 so that rendering and challenge handling govern each page of `web_traverse`. It is an additive amendment to wire contract 1.0: TOOL_SCHEMAS.json adds `web_traverse_input.challenges`, the `TraversalItem` definition and `web_traverse_result.documents`, `unvisited` and `skipped` (33 public tools; 131 shared definitions). No architecture decision or acceptance criterion is added or changed; T-396 and T-444 cover the traversal. Contract revision 20, approved by the maintainer on 2026-12-12 with Architecture Revision 29, Checkpoint 028, amends TC-013 with the rules of search-and-retrieve: pages acquired as `web_open` items under the search call's budget and the request's `challenges` setting, candidates taken in the returned order with skips that are not attempts, the readable rule, attempts after an unreadable page bounded by twice `max_sources` and `retrieval.max_batch_urls`, the share of the deadline each attempt may use, text read as TC-018 reads it, the `discovery_source_id` link and `retrieval_skipped`, output fitting, status and the capability `web_search.retrieve`; and TC-062 and TC-063 so that rendering and challenge handling govern each retrieved page. It is an additive amendment to wire contract 1.0: TOOL_SCHEMAS.json adds `retrieve.challenges`, the default of `retrieve.representation`, `RetrievalItem.discovery_source_id` and `web_search_result.retrieval_skipped` (33 public tools; 131 shared definitions). No architecture decision or acceptance criterion is added or changed; T-411, T-463, T-485 and T-486 cover the composition. Contract revision 21, approved by the maintainer on 2026-12-12 with Architecture Revision 30, Checkpoint 029, amends TC-062, TC-018 and TC-013 so that a caller that cannot fetch artifacts (not permitted `artifact_get`, or without it in its profile) is refused with `access_restricted` before any page is acquired, by `web_open`, `web_traverse` and `web_search` retrieval alike, and `web_search.retrieve` reports `disabled` for it; and TC-013 so that a page passed over for too little text says so with an `extraction_failed` issue. The wire schemas are unchanged. No architecture decision or acceptance criterion is added or changed. Contract revision 22, approved by the maintainer on 2026-12-16, amends TC-051 with the certainty of text: `Content` and `Match` gain the optional `uncertain`, `confidence` (0 to 1) and `confidence_method` (1–128 characters), with `confidence` and `confidence_method` required together. It is an additive amendment to wire contract 1.0 adopting no new architecture decision or acceptance criterion; T-406 covers it, and the public tool count and every other definition are unchanged. Contract revision 23, approved by the maintainer on 2026-12-18, amends TC-050 with the issue code `informational`, a finding or caveat that qualifies a result without reducing it and never by itself makes an outcome `partial`, and TC-039 so that `source_verify` compare reports with it a different final URL, reference paragraphs no longer present and changed bytes with the same extracted text. It is an additive amendment to wire contract 1.0: TOOL_SCHEMAS.json adds `informational` to the `Issue` code vocabulary (33 public tools; the shared definitions are otherwise unchanged). No architecture decision or acceptance criterion is added or changed; T-416 covers it. Contract revision 24, approved by the maintainer on 2026-12-18, amends TC-057 with the permission `intelligence`: a permission name that is not a tool, allowed by the `advanced` and `full` profiles and implied by no tool permission, required to send content to an intelligence provider for interpretation and for model-assisted OCR; a caller without it receives the deterministic result or conventional OCR with an `access_restricted` issue and nothing is sent; and the capabilities `capabilities_get` reports for it. It is an additive amendment to wire contract 1.0 with no schema change. No architecture decision or acceptance criterion is added or changed; T-430 and T-458 cover it. Contract revision 25, approved by the maintainer on 2026-12-19 with Architecture Revision 35, amends TC-062 with provider fallback: an item moves to the next serving instance of its route only when an instance fails it with a failure of its own, never on an answer from the source and never to reach a destination the first instance's scope refuses; on the browser route only while a session is created; the producing instance is named in the capture's new optional `provider`, and a fallback is recorded as `provider_fallback:<n>` with an `informational` issue for each failed instance. It amends TC-013 with relationships: retrieved discovery results with identical originals are marked `identical_bytes`, and otherwise those ending at the same final URL `duplicate_url`, naming each other in `related_source_ids`. It is an additive amendment to wire contract 1.0: TOOL_SCHEMAS.json adds the optional `provider` to `Capture`. No architecture decision or acceptance criterion is added or changed; T-390, T-397, T-423 and T-458 cover it. This revision is the adopted Tool Contract implementation baseline; no architecture acceptance test has been executed.
