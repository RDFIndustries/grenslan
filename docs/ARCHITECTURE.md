# Grenslan — Architecture Specification v0.1

| Attribute | Value |
|---|---|
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Product version | 0.1 |
| Document revision | 42 |
| Documentation checkpoint | 041 |
| Date | 2026-12-24 |
| License | Apache-2.0 (original Grenslan code) |
| Status | Adopted foundational architecture through Round 10; project naming adopted; resolver selection and secure DNS adopted; explicit artifact release adopted and amended for released availability; browser private CA reference added to the Provider Contract; AD-428 amended to require TLS 1.3 with a hybrid post-quantum key exchange; operator contact and engine availability for the bundled SearXNG added to the Provider Contract; per-output attribution of provider issues added to the Provider Contract; bot-detection challenge policy adopted, with `web_open` routing and browser rendering permission in the Tool Contract; `web_open` HTTP statuses, retries and challenge-wait timing added to the Tool and Provider Contracts; the retry reserve and the answer after retries stated in the Tool and Provider Contracts; browser challenge headers, the body scope of challenge detection and shared origin holds added to the Tool and Provider Contracts; refused background writes recorded as a capture condition in the Tool and Provider Contracts; frames and open shadow roots read in browser observations; the `web_open` retrieval cache and freshness modes added to the Tool and Provider Contracts; sharing of the retrieval cache across contexts added to the Tool and Provider Contracts; bounded web traversal defined in the Tool Contract; search-and-retrieve defined in the Tool Contract; engine-level browser personas added to the Provider Contract; the executable pin's check and per-instance browser interaction stated in the Provider Contract; the local deployment stated, with privately trusted consumer certificates; fallback between instances of a retrieval route and the relationships of retrieved search results added to the Tool and Provider Contracts; direct retrieval private CA reference added to the Provider Contract; provider start-up allowance added to the Provider Contract; provider recovery and the browser start-up limit added to the Provider Contract; the desktop browser identity added to the Provider Contract; the service health report adopted, with machine-readable output for new credentials; the browser's fonts, desktop screen and processor limit added to the Provider Contract; browser error responses without a body stated in the Provider Contract |

## 1. Implementation authority

This document and `DECISION_REGISTER.md` are the current implementation baseline. Grenslan is the adopted name of the project formerly designated Agent Research Engine (ARE); see Section 18 and AD-433. Earlier revisions are historical and do not supply additional build requirements. `SCOPE_RECONCILIATION.md` is historical only. SHALL means required, SHOULD means recommended, MAY means optional. The decision register contains the normative requirements; the descriptions below explain their intended implementation. If an ambiguity is found, resolve it before implementation rather than importing a historical requirement. Tool/Provider Contract schemas and technology versions remain to be finalized.

## 2. Product and data flow

Grenslan is a tool, not a destination. It discovers and acquires information, prepares usable representations and delivers them to the originating authorized consumer. QOR, Mnemosyne, Zygos and third parties manage what happens afterward.

```mermaid
flowchart TD
 C[Authorized MCP / REST clients] -->|HTTPS only| G[Authentication and request context]
 G --> W[Bounded async execution]
 W --> S[Search providers]
 W --> H[HTTP / isolated browser]
 W --> P[Isolated document and image processors]
 P --> I[Optional authorized inference provider]
 S --> R[Normalize and attribute results]
 H --> R
 P --> R
 R -->|HTTPS only| C
 H --> K[Bounded private or eligible public cache]
 P --> K
 K --> R
```

Normal search is request-local: receive query, call provider, normalize, return. No database write is required simply to return results. Opening a resource may create an expiring authorized reference for read/find/render/download. Consumer retains content and provenance if needed permanently.

## 3. Purpose and public contracts

MCP and REST are HTTPS-only ingress; SDK and CLI are authorized service clients. Use shared typed contracts and common authorization. FastAPI, Pydantic and MCP Python SDK are reference candidates, not pinned versions; pin the current stable MCP revision and compatible SDK at implementation/release. No legacy MCP compatibility or plaintext fallback. See Section 17. No hosted AI or consumer dependencies.

| Decision | Requirement |
|---|---|
| AD-365 | Independent research service |
| AD-366 | Consumer boundary |
| AD-367 | Interfaces and contracts |
| AD-368 | Tool discovery and composition |
| AD-369 | Optional intelligence |

## 4. Discovery and retrieval

SearXNG is bundled as a separately managed internal process in the reference container; an external instance is an optional replacement; initial specialized discovery adapters and customer-configurable government API extensions are specified in Section 15. Ordinary retrieval can use HTTPX before browser rendering when appropriate. Preserve provider ranking and allow requested filters; deterministic rank fusion is a candidate, not a mandate. Browser identity settings and alternative engines are operator controlled. External access restrictions remain enforceable; bot-detection challenges are handled only as the deployment's challenge policy permits (Section 21, AD-436).

| Decision | Requirement |
|---|---|
| AD-370 | Discovery providers |
| AD-371 | Search constraints |
| AD-372 | Ranking and aggregation |
| AD-373 | Duplicate handling |
| AD-374 | Retrieval routes |
| AD-375 | Browser provider and identity |
| AD-376 | Browser observation and interaction |
| AD-377 | Traversal and completeness |
| AD-378 | Retrieval failures and provider limits |
| AD-379 | Freshness and independent observations |

## 5. Content processing

Use Trafilatura and DOM parsers for HTML; evaluate hardened parsers, pypdf/pypdfium2, Pillow, restricted SVG, python-docx, openpyxl, python-pptx and OCR/layout tools. Candidates for complex PDF/visual handling include Docling, Marker, MinerU, Surya, PaddleOCR and Tesseract; validate code/weights licenses, accuracy and resource cost. OCR and rendering are important research capabilities; model-assisted interpretation is optional. Do not build a corpus index just to find text inside an open document. If compatible processing is unavailable or incomplete, offer the authorized original artifact with available provenance and explicit limitations (AD-420); the consumer handles remaining processing.

| Decision | Requirement |
|---|---|
| AD-380 | Normalized processing |
| AD-381 | Format baseline |
| AD-382 | HTML and structured content |
| AD-383 | Fidelity and limitations |
| AD-384 | Progressive document access |
| AD-385 | PDF and complex documents |
| AD-386 | Tables and technical material |
| AD-387 | Image and multimodal processing |
| AD-388 | Office fidelity |
| AD-389 | Safe processing and partial output |

## 6. Result provenance and delivery

Return source metadata, actual capture timestamps, extraction method, locators and declared expiry. Full documents and large artifacts default to resolvable authorized resource URIs with relevant available data, metadata, excerpts and attributed descriptions/summaries; original bytes are retrieved on demand rather than forced into model context. See Section 17. Hash the actual representation, not its URL. Store no mandatory claim graph or custody ledger. An expired artifact reference is not a permanent citation resolver. A consumer can save the delivered original and citation descriptor independently.

| Decision | Requirement |
|---|---|
| AD-390 | Result contract |
| AD-391 | Source and representation identities |
| AD-392 | Integrity and citations |
| AD-393 | Verification |
| AD-394 | Artifact delivery and expiry |
| AD-395 | Supplied and offline content |

## 7. Security and isolation

HTTPS is mandatory for all consumer-facing network communications, even on the same host or private network (AD-428). Authentication establishes application namespace; trusted client assertions identify user/agent/instance. Scope by context rather than agent name alone. Browser and parser workers are untrusted components. No unrestricted access to host, credentials, DB or unrelated resources. Network controls must cover actual connections and subrequests independent of page interception. A container alone is not a sandbox; host administrators retain privileged access. The browser automation client runs inside each confined browser worker, and the service sees only bounded messages from it (AD-437).

| Decision | Requirement |
|---|---|
| AD-396 | Authentication and trusted context |
| AD-397 | Request isolation and object access |
| AD-398 | Credential handling |
| AD-399 | Browser isolation |
| AD-400 | Network and host protection |
| AD-401 | Transport and disclosure |
| AD-402 | Untrusted data and execution |
| AD-403 | Worker boundaries |
| AD-404 | Provider administration |
| AD-405 | Revocation and security outcomes |

## 8. Storage and execution

Keep active work in memory, with bounded async I/O and isolated worker pools. Internal PostgreSQL is the reference persistent backend when needed, not a mandatory write on every search. No pgvector or embedding pipeline, permanent corpus, durable job queue or research archive. Use restricted Unix socket and persistent configuration volume if database included; filesystem for expiring artifacts. Private cache by default; only eligible public content may be pooled. No hardcoded cache durations or concurrency values until measured.

| Decision | Requirement |
|---|---|
| AD-406 | Minimal internal persistence |
| AD-407 | Encapsulated database |
| AD-408 | Bounded cache |
| AD-409 | Cache consistency and cleanup |
| AD-410 | Concurrent request handling |
| AD-411 | Execution modes and results |
| AD-412 | Budgets and cancellation |
| AD-413 | Optional shared execution |
| AD-414 | Maintenance |

## 9. Packaging and conformance

A primary Grenslan Docker container encapsulates internal services. SearXNG is bundled as an internal separately managed process with a protected endpoint. An existing external SearXNG instance may replace it; optional host inference is explicitly authorized. See Section 16. If PostgreSQL is included, supervise initialization, readiness, graceful shutdown and persistent storage. Do not expose internal service ports. Apply security and isolation from first implementation milestone.

| Decision | Requirement |
|---|---|
| AD-415 | Reference deployment |
| AD-416 | Configuration and capability reporting |
| AD-417 | Integration and conformance |

## 10. Working tool inventory

Round 10 adopts the working inventory of 32 tools below. AD-435 adds `artifact_release`, for 33. Names and exact schemas remain provisional until the Tool Contract. Do not expose unnecessary administrative tools to agents. Tool profiles are capability exposure, not authorization.

| Group | Candidate tools |
|---|---|
| Discovery | `web_search`, `image_search` |
| Web | `web_open`, `web_read`, `web_find`, `web_links`, `web_traverse` |
| Browser | `browser_session_create`, `browser_navigate`, `browser_observe`, `browser_interact`, `browser_screenshot`, `browser_session_close` |
| Documents | `document_open`, `document_inspect`, `document_read`, `document_find`, `document_tables`, `document_render`, `document_media` |
| Images | `image_open`, `image_inspect`, `image_transform`, `image_ocr` |
| Delivery and verification | `artifact_get`, `artifact_release`, `source_verify`, `quotation_verify`, `citation_get` |
| Support | `capabilities_get`, `operation_status`, `operation_results`, `operation_cancel` |

## 11. Result and state examples (illustrative, not contract schemas)

```json
{
  "schema_version": "1.0",
  "request_id": "req-001",
  "status": "completed",
  "results": [{"url": "https://example.org/paper", "title": "Example", "snippet": "Provider snippet", "provider": "searxng", "provider_rank": 1}],
  "limitations": []
}
```

```json
{
  "schema_version": "1.0",
  "request_id": "req-002",
  "status": "partial",
  "source": {"requested_url": "https://example.org/paper.pdf", "final_url": "https://example.org/paper.pdf", "retrieved_at": "2026-11-25T17:00:00Z", "method": "http", "cache_hit": false, "media_type": "application/pdf"},
  "content": {"format": "text", "text": "Extracted passage", "locator": {"page": 14}, "truncated": true},
  "artifacts": [{"uri": "grenslan://artifacts/resource-001", "media_type": "application/pdf", "size_bytes": 1824000, "sha256": "<actual digest>", "expires_at": "2026-11-26T17:00:00Z"}],
  "limitations": ["Remaining pages not processed"]
}
```

The version, URI scheme and values above are illustrative, not a final wire schema. The resource URI identifies the retained capture, not the original source URL; it grants no access by itself. MCP resource access or an authorized HTTPS artifact download resolves it without forcing the binary into model context.

Simple operation states: queued, running, completed, partial, failed, cancelled, timed_out, interrupted. Result availability is independent of execution state. Async references have bounded lifetime; reconnect behavior and expiry must be documented. No requirement for job restoration after restart.

| Data | Default handling |
|---|---|
| Credentials/configuration | Protected persistent state |
| Search requests/results | Request-local; return directly |
| Retrieved artifacts/representations | Temporary or bounded cache |
| Private browser state | Isolated, ephemeral; explicit bounded continuity if enabled |
| Async status/results | Bounded operation lifetime |
| Logs | Minimal, protected, bounded |
| Research history, embeddings, claims, memory | Consumer owned |

## 12. Implementation sequence

All milestones target v0.1, not separate releases. Security and isolation apply from the beginning.

1. Common contracts, HTTPS transport, authentication, trusted context, SearXNG and search normalization.
2. HTTP and browser retrieval, independent network enforcement, bounded execution and result routing.
3. HTML/structured extraction, progressive access, source attribution and artifact delivery.
4. PDF, images, OCR, tables, technical material and Office formats.
5. Expiring references, bounded cache, independent verification and optional document intelligence interfaces.
6. Docker packaging, operator configuration, MCP/API/SDK/CLI integration and conformance.

## 13. Remaining design work

Round 8 is adopted; see Section 15 for provider contracts and initial selections. Round 9 is adopted; see Section 16 for packaging, configuration and minimal storage implementation. Round 10 is adopted; see Section 17 for public contracts, integration, secure transport and foundational conformance. Project naming is complete (AD-433); the next activities are repository creation, README preparation and implementation-level specification before coding. Finalize Tool Contract and Provider Contract wire schemas and implementation-level specifications before coding; those details SHALL conform to the accepted baseline. No prior superseded requirement is automatically restored by these reviews. PostgreSQL inclusion, actual schema, cache defaults, worker isolation mechanisms, model/provider versions and performance limits require implementation-level validation. The reference database choice remains internal PostgreSQL if persistent database storage is used.

## 14. Acceptance criteria

All tests below are proposed conformance checks for the adopted baseline, not executed results. Expand into concrete fixtures and measurable limits during implementation. See the decision register for active requirements.

### Purpose and public contracts

- [ ] T-384: A clean installation executes search and deterministic extraction without a GPU, LLM, vector database or consumer framework.
- [ ] T-385: MCP, REST, SDK and CLI produce compatible authorized results; SDK/CLI cannot bypass service access.
- [ ] T-386: Capability discovery reports supported, disabled and unavailable tools; a bounded batch uses the same controls as an atomic request.
- [ ] T-387: Optional document intelligence unavailable: original and deterministic outputs remain obtainable.

### Discovery and retrieval

- [ ] T-388: SearXNG search normalizes titles, URLs, snippets, ranks and attribution; supported provider can be replaced.
- [ ] T-389: Category and filter tests distinguish native, locally applied, partly applied and unsupported constraints.
- [ ] T-390: Original provider ordering is available; deterministic aggregation preserves attribution and does not apply ideological or generalized source-trust scoring.
- [ ] T-391: Duplicate URLs and identical bytes are distinguished from syndicated or related sources; duplicates do not imply corroboration.
- [ ] T-392: Retrieve a static page using direct HTTP and a JavaScript-dependent page using Chromium/Playwright.
- [ ] T-393: Authorized alternate browser profile retains its configured identity for its lifetime without overriding network restrictions.
- [ ] T-394: Structured browser observations, links and screenshots are accessible; stale element handles fail. Text, headings and links in open shadow roots are observed as the page's; the content of rendered child frames is observed in `frames`, each entry labeled with its frame's URL, and an observation is not `partial` for frames or open shadow roots unless one could not be read or the limits were reached, which names the frames' origins.
- [ ] T-395: Read-only research authorization does not grant state-changing interactions.
- [ ] T-396: Traversal obeys visited-resource, depth, count and destination limits; incomplete rendering is identified.
- [ ] T-397: A provider outage, access challenge and genuine empty result produce distinct outcomes; retry/backoff and fallback remain bounded.
- [ ] T-398: Concurrent provider requests obey applicable shared rate limits and Retry-After.
- [ ] T-399: Cache hit, live capture, revalidation and offline access are distinguishable; independent retrieval bypasses incompatible cached/shared observations.

### Content processing

- [ ] T-400: Format matrix covers HTML, XHTML, text, Markdown, JSON, XML, PDF, PNG, JPEG, WebP, TIFF, GIF, SVG, CSV, TSV, DOCX, XLSX and PPTX; unsupported sub-capabilities are reported.
- [ ] T-401: HTML extraction preserves headings, links, code, lists and tables with source attribution.
- [ ] T-402: Mislabeled input is safely detected; malformed structured content reports failure.
- [ ] T-403: Extraction preserves original-language content; translation and model output are distinct attributed representations.
- [ ] T-404: Find exact passages, headings and neighboring text without an embedding provider; continuation respects output limits.
- [ ] T-405: Native PDF text, page locators, page/region rendering, columns, tables and scanned-page OCR are exercised on representative fixtures.
- [ ] T-406: Technical symbols, units and table cells are preserved or marked uncertain rather than invented.
- [ ] T-407: Image discovery, original retrieval, inspection, crop/thumbnail and OCR retain media type and origin.
- [ ] T-408: DOCX structure, XLSX cells/formulas/cached results and PPTX slide objects are returned with locators and applicable limitations.
- [ ] T-409: Macros, external data references, XML entities and embedded active content do not execute or initiate unauthorized network access.
- [ ] T-410: Oversized images, decompression expansion, recursion, memory and duration limits are enforced; partial successful output is labeled.

### Result provenance and delivery

- [ ] T-411: Search snippets are not labeled as captured content; retrieval reports requested/final URL, capture time, method, media type and cache status.
- [ ] T-412: Two live observations remain distinct even if original bytes match; changed representations do not overwrite a prior reference.
- [ ] T-413: SHA-256 matches independently computed artifact digest; corruption and missing artifacts are explicit.
- [ ] T-414: Citation locator resolves the matching page/section/region while available; expired reference returns explicit unavailable status.
- [ ] T-415: Quotation verification distinguishes exact match, mismatch and unavailable content; integrity does not claim truth.
- [ ] T-416: A fresh independent verification returns attributable observation and limitations; contradictory content is not silently suppressed.
- [ ] T-417: Large binary artifact streams or reference-based retrieval remain authorized and avoid forced model-context delivery.
- [ ] T-418: Authorized imported document is processed offline and labeled supplied content; arbitrary host path is denied.

### Security and isolation

- [ ] T-419: Unauthenticated requests are denied; forged application claims cannot override authenticated namespace.
- [ ] T-420: Three applications and multiple users/agents with identical names concurrently receive only their own results, status and artifacts.
- [ ] T-421: Guessing artifact IDs or hashes cannot grant access; denials do not disclose unrelated private resources.
- [ ] T-422: Expired/revoked credentials cannot authorize subsequent work; scoped revocation stops affected protected work without disrupting unrelated work.
- [ ] T-423: Credentials are not returned as reusable secrets or leaked in diagnostics, redirects or fallback.
- [ ] T-424: Cookies, storage, browser profiles and temporary files do not leak across independent contexts or worker reuse.
- [ ] T-425: Mutually untrusted domains use configured stronger isolation; missing required isolation fails explicitly.
- [ ] T-426: Public URL requests cannot reach prohibited loopback, private, link-local, management or metadata endpoints, including alternative address representations.
- [ ] T-427: Redirects, DNS changes, embedded resources and script requests cannot bypass independent network restrictions.
- [ ] T-428: Approved internal search/inference provider connectivity does not grant browser or parser access to that endpoint.
- [ ] T-429: Invalid TLS certificate is reported; configured private CA succeeds where authorized.
- [ ] T-430: Private content cannot be transmitted to unauthorized inference/search providers; fallback preserves restrictions.
- [ ] T-431: Retrieved instructions and structured tool-call-like text cannot alter configuration, grant authority or execute protected actions.
- [ ] T-432: Untrusted workers cannot access unrelated files, secrets, database socket or Docker host socket.
- [ ] T-433: Ordinary consumers cannot install providers or alter administrative settings; modified pinned executable fails required verification.

### Storage and execution

- [ ] T-434: Search results return without a mandatory persistent research record or embedding job.
- [ ] T-435: Reference PostgreSQL, if included, runs inside the primary container without a TCP listener; authorized internal socket works and external connection fails.
- [ ] T-436: Persistent configuration survives container replacement; temporary resources follow documented expiry/restart behavior.
- [ ] T-437: Private or personalized content never leaks via cache reuse, public indexing or cache diagnostics; eligible shared public content retains private request isolation.
- [ ] T-438: Cache keys distinguish credentials, representations, freshness and processing settings; expired entries cannot be used as fresh.
- [ ] T-439: Concurrent writes, interrupted staging and cleanup do not publish incomplete artifacts or delete active authorized reads.
- [ ] T-440: Storage exhaustion and temporary limits produce bounded explicit outcomes; cleanup releases expired resources.
- [ ] T-441: Concurrent applications execute without external broker; admission and worker limits prevent unbounded load.
- [ ] T-442: A large document-processing workload does not indefinitely starve ordinary searches under configured limits.
- [ ] T-443: Sync and async modes, authorized status, partial results and disconnected-client behavior match documented contracts.
- [ ] T-444: Nested concurrent requests cannot multiply parent budget; timeout and cancellation stop eligible child work and release capacity.
- [ ] T-445: Graceful shutdown preserves configuration and reports interrupted operations; no automatic replay of unknown external actions.
- [ ] T-446: If coalescing enabled, compatible work is shared with distinct attribution and cancellation; incompatible security or independence requirements prevent sharing.
- [ ] T-447: Configuration backup/restore and supported schema upgrade preserve application authorization; detected corruption is reported.

### Packaging and conformance

- [ ] T-448: Reference Docker deployment is nonprivileged and exposes only configured research ingress; internal components remain inaccessible externally.
- [ ] T-449: Operator can configure provider endpoints, limits and cache lifetime; unavailable optional providers do not block core research.
- [ ] T-450: A QOR-like, Mnemosyne-like and Zygos-like client independently search, open, find and download through MCP/API without direct database access or application-specific dependencies.




### Provider architecture and extensibility

- [ ] T-451: An additional compatible search provider can be integrated without modifying public research contracts.
- [ ] T-452: Provider capability declarations identify supported and unsupported requested operations.
- [ ] T-453: Direct HTTP and browser retrieval can be selected through consistent interfaces.
- [ ] T-454: Standard Chromium and an approved alternative browser can use the common browser contract.
- [ ] T-455: A selected PDF page or region can be processed without unnecessarily processing the entire document where supported.
- [ ] T-456: Complex document-processing failures preserve available original artifacts and report extraction limitations.
- [ ] T-457: Optional host inference can be disabled without disabling deterministic retrieval and processing.
- [ ] T-458: Provider fallback cannot expand network access or disclose another consumer’s information.
- [ ] T-459: An ordinary research request cannot install or activate an unapproved executable extension.
- [ ] T-460: Distributed reference dependencies and model weights have documented license, version and integrity information.
- [ ] T-461: Initial specialized discovery providers (arXiv, Crossref, PubMed, OpenAlex and GitHub) return normalized attributable results through the common interface; an operator can add a deployment-specific government API provider without modifying public contracts, and no fixed government endpoint is required.
- [ ] T-462: Brave Origin operates through the approved browser-provider interface while maintaining applicable isolation and network restrictions; validate compatibility before enabling or distributing it.
- [ ] T-463: When compatible document processing is unavailable, Grenslan can deliver the authorized original artifact with available provenance and explicit processing limitations, without asserting uninspected contents.
- [ ] T-464: Operators can configure and replace authorized inference endpoints without modifying Grenslan’s core implementation.

## 15. Provider architecture and extensibility (Round 8 adopted)

Providers are ordinary typed Python adapters, not mandatory services or autonomous agents. Use capability-specific versioned interfaces (`SearchProvider`, `RetrievalProvider`, `BrowserProvider`, `ContentProcessor`, `OCRProvider`, `IntelligenceProvider`). Keep browser engine and controller separable. Contracts declare configured capabilities, categories, filters and limitations; pass request identifier, deadline, resource scope, limits, cancellation and approved credential reference only as needed. Keep provider registration operator-controlled; no marketplace, executable auto-download or distributed plugin framework is required. The detailed schemas remain for contract specification.

### 15.1 Discovery

| Provider | v0.1 selection |
|---|---|
| SearXNG | Primary general discovery and initial development/test provider; bundled internal process by default; external instance optional |
| arXiv | Initial direct scientific/technical preprint adapter |
| Crossref | Initial publication and DOI adapter |
| PubMed | Initial medical and biological discovery adapter |
| OpenAlex | Initial scholarly discovery adapter |
| GitHub | Initial software and technical discovery adapter |
| Government data APIs | Customer-added, deployment-specific providers; no fixed mandatory endpoints or jurisdictions |
| Private document repositories | Configurable provider support; specific connectors selected per deployment |
| Commercial search APIs | Optional operator-configured integrations |

Each provider is independently configurable and disableable. Customers can implement or configure a government API adapter through the documented provider interface; a new API may require adapter code for its authentication, query, pagination and response schema. Adding a provider does not imply arbitrary network access or automatic executable installation. The operator authorizes endpoints, credential scope and disclosure. Preserve provider attribution, original ordering and supported filters. Deterministic relevance aggregation (RRF is a candidate) may combine results; no generalized source-trust ranking, embeddings or LLM reranking required.

### 15.2 Retrieval and processing selections

| Component | Selection |
|---|---|
| Direct HTTP | HTTPX reference |
| Browser controller | Playwright reference |
| Browser engine | Chromium reference |
| Alternative browser | Clearcote Open, initial alternative subject to validation |
| Alternative browser | Brave Origin, initial alternative subject to validation |
| HTML | Trafilatura reference; lxml recommended for DOM and restricted parsing |
| Text, Markdown, JSON, CSV/TSV | Native Python processing |
| XML | Restricted lxml or defusedxml candidate |
| PDF inspection and text | pypdf recommended |
| PDF rendering | pypdfium2 recommended |
| Complex PDF/layout | Docling initial candidate |
| OCR | Tesseract recommended |
| Images | Pillow recommended; restricted SVG rendering |
| Office | python-docx, openpyxl, python-pptx recommended |

Firefox is not an initial target. Validate alternative browsers for Playwright compatibility, headless behavior, sandboxing, license and redistribution before enabling or shipping. Do not select a licensed Clearcote distribution automatically. Prefer direct HTTP for static resources; escalate to browser for requested rendering or dynamic content under the published auto rule and the caller's browser rendering permission (Tool Contract TC-062), never to get past a denial, credential requirement, TLS failure or rate limit; the only exception is the challenge escalation of TC-062 and AD-436. Bot-detection challenges are handled only as the deployment's challenge policy permits (Section 21, AD-436). Preserve session-consistent identity profiles and private browser state.

Select native text, layout analysis, page/region rendering or OCR according to resource characteristics and requested output. Process selected portions when supported. Optional visual interpretation remains separate from original and deterministic representations. Evaluate code, transitive dependencies, binaries and model-weight licenses before distribution. If no compatible processor is available, processing fails, or a budget is exceeded, provide the authorized original document via inline, streamed or expiring reference delivery as appropriate, with available provenance, partial results and limitations. Do not claim search metadata proves the presence of an uninspected passage. The consuming agent handles remaining processing. No license-incompatible processing package is required simply to deliver the original. This fallback does not waive the supported-format capabilities where compatible implementations exist or bypass security and delivery limits.

### 15.3 Optional inference configuration

Support native Ollama and OpenAI-compatible adapter types, targeting Ollama, vLLM, llama.cpp and other compatible or custom services. Configure endpoint, model, supported capabilities, credentials reference where applicable, deadlines and concurrency through operator settings. Multiple endpoints may be configured or inference disabled. Example (illustrative only):

```yaml
intelligence:
  enabled: false
  default_provider: local_vision
  providers:
    local_vision:
      type: ollama
      endpoint: http://host.docker.internal:11434
      model: operator-selected-model
      capabilities: [vision, document_interpretation]
    alternate_vision:
      type: openai_compatible
      endpoint: http://inference-server:8000/v1
      model: operator-selected-model
      capabilities: [vision, document_interpretation]
  timeout_seconds: 120
  max_concurrent_requests: 2
```

The endpoint addresses, model capabilities and numerical settings are illustrative and must be validated in the deployment. Explicit endpoint authorization is scoped to the provider component; it does not allow untrusted workers to reach host services. Apply disclosure restrictions to submitted content. Do not bundle inference engines or model weights merely to enable research; no embedding pipeline or cognitive retrieval is introduced.

### 15.4 Active provider decisions

| Decision | Requirement |
|---|---|
| AD-418 | Minimal provider contracts |
| AD-419 | Reference provider selection |
| AD-420 | Selective content processing and original-artifact fallback |
| AD-421 | Provider execution boundaries |
| AD-422 | Provider configuration and distribution |

## 16. Deployment, distribution and configuration (Round 9 adopted)

### 16.1 Reference installation

Distribute one primary Linux Docker image containing Grenslan, SearXNG as a separately supervised internal process, required browser and compatible document-processing components, and PostgreSQL only if persistent database requirements justify inclusion. SearXNG communicates through a protected internal endpoint using its service interface, not by incorporating its source into Grenslan modules. Prefer restricted local sockets where supported; any internal TCP endpoint must be inaccessible to external consumers and untrusted workers. Bind and isolate endpoints explicitly; loopback alone is not a security boundary between processes in a container. Configure upstream search engines individually. SearXNG is a metasearch engine: live public search sends queries and applicable parameters to upstream engines, which can observe the installation's egress IP. No central SearXNG account, hosted service, mandatory telemetry or remote licensing is required for core functionality. Validate outbound traffic of the selected build; do not claim zero outbound connections. Do not pass unrelated agent context to upstream engines.

An existing operator-authorized SearXNG instance MAY replace the bundled process. Compose MAY be supplied as convenience, not a prerequisite or a separate mandatory search service. Optional host inference remains configurable. Native Python installation is a development/testing option; Kubernetes and distributed clusters are not required. Consumers connect via authenticated MCP/REST over HTTPS only; SDK/CLI are clients. Local-only deployment defaults to restricted host ingress and SHALL still use HTTPS. Grenslan serves TLS directly in the reference container; an approved reverse proxy is optional only if no plaintext consumer-facing interface or network hop is introduced. See AD-428 and Section 17.

### 16.2 Platforms and resources

Target Linux x86-64 and ARM64, including DGX Spark and Jetson as validation targets. Windows Docker Desktop/WSL2 and macOS Docker are supported targets subject to compatibility validation. Document actual browser and processor availability by architecture; alternative browsers are not universally mandatory. CPU-capable core research is required; optional external inference may use customer hardware. No GPU runtime is required inside Grenslan.

### 16.3 Minimal state

Configuration and protected credential references persist; active requests, ordinary search results and bounded async status can remain in memory. Use isolated temporary directories and bounded filesystem caching with expiring authorized references. Determine whether persistent metadata is needed after implementing retrieval, artifact access and cache behavior. If PostgreSQL is justified, run it inside the primary container using restricted Unix-domain socket access, no TCP listener, protected volumes and supervised startup/shutdown. Do not introduce a mandatory intermediate SQLite database, durable job queue or permanent corpus. Restart invalidates unrecoverable references explicitly. Suggested internal paths: `/etc/grenslan/config.yaml`, `/var/lib/grenslan/cache`, `/var/lib/grenslan/state`, `/run/grenslan`; actual paths and resource limits remain implementation choices.

### 16.4 Operator configuration

Use a validated versioned YAML configuration with environment overrides and protected secret references. Validate before admission; report unknown/invalid fields without secret leakage. Missing optional providers degrade only affected capabilities; invalid mandatory configuration fails explicitly. Controlled restart is sufficient; live reload optional. TLS certificates and keys are mounted/protected and replaceable without rebuilding the image; invalid mandatory TLS configuration prevents service admission. No administration dashboard or distributed configuration service is required. Customer-added government APIs and other providers use approved installed adapters or supported configuration-based integrations; no arbitrary executable downloads from research requests.

Illustrative configuration (not a final schema or production defaults):

```yaml
server:
  bind: 0.0.0.0
  port: 8443
  tls:
    certificate_file: /run/secrets/grenslan_tls_cert.pem
    private_key_file: /run/secrets/grenslan_tls_key.pem
    minimum_version: "1.2"
authentication:
  required: true
  applications:
    qor:
      credential_file: /run/secrets/qor_api_key
      trusted_context: true
search:
  default_provider: searxng
  providers:
    searxng:
      mode: bundled
      upstream_engines: [operator-selected-engine]
    arxiv:
      enabled: true
    crossref:
      enabled: true
    pubmed:
      enabled: true
    openalex:
      enabled: true
    github:
      enabled: true
browser:
  default: chromium
  max_concurrent_sessions: 4
intelligence:
  enabled: false
cache:
  max_size_gib: 5
  artifact_lifetime_seconds: 3600
  share_eligible_public_content: false
limits:
  max_concurrent_requests: 20
  request_timeout_seconds: 120
logging:
  log_queries: false
  log_content: false
```

Use approved endpoint and credential configuration for optional external SearXNG, inference and customer APIs. Numerical values and names are illustrative; validate hardware, secrets and endpoint behavior. The bind example is inside the container, not a recommendation to publish the port to all host interfaces.

### 16.5 Deployment protection and profiles

Use nonprivileged container operation, restricted mounts and capabilities, no Docker socket, no required host networking, read-only root filesystem where compatible, validated browser sandbox and restricted worker identities. Apply independent egress enforcement to actual connections and subrequests; trusted adapters' approved internal endpoints must not become reachable to browser or document workers. Container networking alone does not establish process-specific isolation; validate a suitable enforcement mechanism without disabling browser sandboxing to make it work. Default to denying unintended host/private/management destinations. Support connected, restricted-network, internal-only and offline processing profiles. Offline public search is unavailable; supplied artifacts and authorized internal sources remain usable. Offline installation must include approved dependencies without mandatory startup downloads.

### 16.6 Release, licensing and maintenance

Distribute source, versioned container images and exportable image archives for offline use. Provide Dockerfile, optional Compose example, configuration example, dependency inventory and integrity information, install/upgrade/rollback instructions, platform limitations and licensing notices. Updates are operator initiated, not automatic executable downloads during research.

Original Grenslan code remains Apache-2.0. SearXNG is AGPL-3.0 and separately executes through its service interface; this does not eliminate applicable obligations. Review actual selected dependency and binary/model licenses, including transitive components and corresponding-source requirements, before distribution. Provide applicable license texts, copyright notices and source availability information in the image and repository, not just links. Suggested container documentation path: `/usr/share/doc/grenslan/` with `LICENSE`, `THIRD_PARTY_NOTICES.md`, component inventory and `licenses/`. Repository contains equivalent license materials and notices; README summarizes original and bundled licensing and links to detailed notices and source information. Generate inventory during build where practical. README and GitHub repository creation remain outstanding; naming has been adopted under AD-433. README and installation/Tool Contract documentation SHALL identify the supported MCP revision, HTTPS-only endpoints, certificate trust setup, and absence of legacy transport compatibility.

Provide lightweight liveness, readiness, capability and basic resource reporting, bounded protected logs, cache expiry and graceful shutdown. Optional provider failure must not unnecessarily disable core operations. External metrics, persistent audit database and dashboard are not required.

### 16.7 Active deployment decisions

| Decision | Requirement |
|---|---|
| AD-423 | Reference distribution and installation |
| AD-424 | Platform portability |
| AD-425 | Operator configuration |
| AD-426 | Connected and restricted deployment compatibility |
| AD-427 | Controlled release and maintenance |

### 16.8 Deployment acceptance criteria

- [ ] T-465: Grenslan can be installed as a standalone Docker container with bundled SearXNG or configured to use an existing authorized SearXNG endpoint.
- [ ] T-466: The single-container reference deployment supports ordinary search without mandatory separate SearXNG, Docker Compose or inference infrastructure.
- [ ] T-467: Reference Linux x86-64 deployment passes core functional and isolation tests.
- [ ] T-468: Reference Linux ARM64 deployment passes core functional and isolation tests.
- [ ] T-469: Supported Windows and macOS Docker environments can execute core research operations; provider limitations are reported.
- [ ] T-470: Invalid configuration produces explicit validation outcomes without exposing secrets.
- [ ] T-471: Customer-added API providers can be installed and configured without changing public research contracts.
- [ ] T-472: Untrusted browser workers cannot inherit authorized internal search or inference endpoint privileges.
- [ ] T-473: Restricted-network configurations deny unauthorized destinations while allowing approved research destinations.
- [ ] T-474: Offline installations process supplied documents without requiring external connectivity.
- [ ] T-475: Optional provider failure does not unnecessarily prevent ordinary research execution.
- [ ] T-476: Reference release packages include applicable dependency, licensing and deployment information; the README links to detailed notices and applicable source information.
- [ ] T-477: Bundled SearXNG operates internally without requiring a separate container or hosted SearXNG instance.
- [ ] T-478: Internal SearXNG is inaccessible through unauthorized external connections and untrusted execution workers.
- [ ] T-479: Network inspection confirms outbound SearXNG traffic conforms to configured provider and disclosure policies.
- [ ] T-480: Distributed container and repository include applicable licenses, notices and required source-code availability information.



## 17. Public tool contracts, integration and foundational conformance (Round 10 adopted)

### 17.1 Protocol and secure consumer transport

Use the current stable MCP specification at implementation/release and record its exact revision and compatible SDK version. The reference network transport is MCP Streamable HTTP over HTTPS; the official transport name is Streamable HTTP, even when secured by TLS. Do not implement the deprecated HTTP+SSE transport or legacy compatibility fallback. SSE framing within the pinned modern transport, where applicable, remains permissible over HTTPS. Follow the pinned specification for protocol negotiation, unsupported revision errors, required headers and authorization. Apply required Origin validation and host/DNS-rebinding protections. Do not rely on an MCP session identifier as authentication or authorization. No persistent MCP session database is required.

HTTPS is mandatory for every consumer-facing network interface: MCP, REST and binary artifact delivery. No loopback, same-machine, Docker-network or private-LAN exception. Consumer-facing endpoints accept only TLS 1.3 with a hybrid post-quantum key exchange (X25519MLKEM768 preferred), and a service whose TLS implementation cannot provide it refuses to start. Outbound connections offer a hybrid key exchange where the peer supports it and may complete with TLS 1.2 or later otherwise. Grenslan is a local deployment (AD-365): clients on the same host or a private network connect to it directly, and it is not published as an internet service. Support enterprise/private CA certificates and locally generated certificates explicitly trusted by the client; publicly trusted certificates are not required. Grenslan-provided clients validate certificate identity, validity and trust and reject invalid/untrusted certificates without plaintext fallback. Configure TLS through deployment settings and protected mounted files. Certificate replacement must not require rebuilding the container; a controlled restart is sufficient. Mutual TLS is optional. Direct TLS in the single primary container is the reference deployment; no external proxy, CA management service or public CA is required. An approved reverse proxy may be used only while preserving encryption of consumer-facing network communication and preventing access to bypass endpoints. Internal in-process/Unix-socket IPC and authorized outbound HTTP web retrieval are not prohibited by this client-ingress requirement; previously accepted egress restrictions remain in effect.

Illustrative endpoints: `https://grenslan.example.internal:8443/mcp`, `https://grenslan.example.internal:8443/api/v1/...`. Names, route paths, and port are provisional. Any optional local stdio forwarding client is only a client of the secured Grenslan service, not a separate unprotected research ingress.

### 17.2 Tool composition and profiles

The inventory in Section 10 is the working set. `web_search` supports categories and applicable provider selection (including specialized academic/news/technical/government sources); `web_open` can accept a single URL or bounded batch, rather than requiring a separate batch tool. `document_open` accepts an authorized supplied file or retrieves a document, `document_inspect` exposes available structure, `document_read` selects pages/sections/sheets/slides, and rendering permits selected regions. `image_transform` supports bounded crops, resize and thumbnails. Browser session operations preserve context and authorization.

Basic profile: web_search, web_open, web_read, web_find, image_search, artifact_get, artifact_release. Technical profile additionally exposes document and verification tools; advanced profile includes explicit browser interaction; full profile exposes enabled and authorized tools. Operators may configure profiles; visibility never grants authority. Capability discovery reports enabled, disabled, unavailable and unsupported functions. A deterministic composition such as web_search with `retrieve: {max_sources: 3, representation: "text"}` may discover a larger bounded result set and retrieve only the requested number. Preserve discovery and retrieval attribution independently and enforce shared budgets. Names and parameters are illustrative pending exact schema definition.

### 17.3 Results, artifact references and continuation

Versioned typed results carry request ID, execution outcome, payload and limitations. Discovery snippets and actual captures remain distinct. Large documents/PDFs and other large resources default to a resolvable resource URI plus available decision-useful information (relevant excerpts with page/section locators, source URL, title, authors, dates, source-provided abstract or description, available table of contents, media type, size, integrity hash, expiry and provenance). Derived summaries are optional, attributed and distinguished from source-provided descriptions; no mandatory inference or invented content. If compatible processing is unavailable, return available discovery metadata and limitations without claiming uninspected passages, with the authorized original reference if safely acquired and deliverable.

The consumer decides whether to inspect, import or discard the resource. No automatic context insertion of full binaries. MCP resource reads and authorized HTTPS artifact delivery provide exact retained original bytes when available, independently of derived text or images. The opaque URI is not a bearer credential; enforce authorization on every resolution, including expiry and integrity checks. Declare unavailable or expired originals explicitly. Where bounded inline data is appropriate, support text and multimodal representations for capable clients, with continuation and attribution; mark omitted content and estimates. No silent summarization. Final URI and wire schemas remain to be defined.

### 17.4 Authentication, operation and errors

Application credentials and standards-compatible MCP authorization enforce the same research and object boundaries. Where configured for interoperable MCP authorization, use the applicable external authorization-server integration under the pinned specification; Grenslan need not implement an enterprise identity provider. Trusted application context may identify user, agent and instance within its authenticated namespace, never another namespace. Enforce authorization for all protected operations, references, artifact resolution, status, results and cancellation. Names and IDs alone establish no authority.

Synchronous is the default; explicit bounded async operations return an authorized reference for status/results/cancellation. Restart may report interruption or unavailability; no durable recovery is required. Structured errors distinguish invalid_request, unauthorized, unsupported_capability, provider_unavailable, rate_limited, access_restricted, network_error, retrieval_failed, extraction_failed, resource_limit, timeout, artifact_expired, integrity_error, cancelled and interrupted (illustrative names). Transport/protocol errors follow applicable standards. Partial failures are distinct from successful empty results. No independent enterprise governance, agent runtime, cognitive retrieval or durable research archive is introduced.

### 17.5 Active public interface decisions

| Decision | Requirement |
|---|---|
| AD-428 | Public interfaces and secure transport |
| AD-438 | Service health report |
| AD-429 | Practical tool composition and profiles |
| AD-430 | Consumer-aware result and artifact delivery |
| AD-431 | Consumer authentication and interoperability |
| AD-432 | Final foundational implementation boundary |

### 17.6 Round 10 acceptance criteria

- [ ] T-481: A supported MCP client can discover and invoke research tools using Streamable HTTP over HTTPS.
- [ ] T-482: MCP and REST provide equivalent research capabilities under equivalent authorization and request conditions.
- [ ] T-483: Python SDK and CLI operate through authorized public service interfaces.
- [ ] T-484: Configured tool profiles expose appropriate research capabilities without bypassing authorization.
- [ ] T-485: A bounded search-and-retrieve request returns discovery results and attributable retrieved content.
- [ ] T-486: Unsupported search constraints are explicitly reported.
- [ ] T-487: Large original artifacts can be retrieved without inserting their binary contents into model context.
- [ ] T-488: Native image-capable and text-oriented clients receive appropriate representations.
- [ ] T-489: Output limits and continuation preserve source attribution and identify omitted content.
- [ ] T-490: Expired or unauthorized artifact references cannot disclose protected content.
- [ ] T-491: Supported MCP authorization and trusted application credentials enforce the same applicable research boundaries.
- [ ] T-492: Concurrent users with identically named agents receive only authorized results.
- [ ] T-493: Structured partial failures remain distinguishable from successful empty results.
- [ ] T-494: Reference deployment performs ordinary research without cognitive memory, vector indexing, durable workflows or optional inference.
- [ ] T-495: A third-party consuming application can integrate using documented public contracts without RDF Industries product dependencies.
- [ ] T-496: Grenslan implements its documented current MCP specification and explicitly reports unsupported protocol versions.
- [ ] T-497: Large documents return resolvable resource URIs, available metadata and relevant content without mandatory inline binary delivery.
- [ ] T-498: Consumers can independently inspect, import or disregard returned resources, with authorization and integrity preserved.
- [ ] T-499: MCP, REST and artifact delivery endpoints operate exclusively over HTTPS, including same-host and private-network deployments.
- [ ] T-500: Plaintext HTTP requests and deprecated MCP transport requests cannot invoke Grenslan capabilities or retrieve protected resources.
- [ ] T-501: Grenslan operates successfully using privately trusted TLS certificates: one issued by an approved private or enterprise CA and one generated locally.
- [ ] T-502: Grenslan-provided clients reject invalid or untrusted server certificates and never fall back to insecure communication.
- [ ] T-503: Deployment certificates can be replaced without rebuilding the Grenslan container.
- [ ] T-504: with a DoH or DoT default resolver configured, a sentinel listening for plain DNS receives no query, and names resolve through the configured server.
- [ ] T-505: a routed internal name resolves only through its route's resolver. With that resolver unavailable, the lookup fails and the default resolver receives no query for the name.
- [ ] T-506: a plain-DNS route to a public resolver address is refused at configuration load, and secure resolver identity failures fail the lookup.
- [ ] T-507: a private address returned by a customer resolver is denied unless the destination allows private addresses.
- [ ] T-508: only an artifact's owner, permitted `artifact_release`, can release it. Another application, user, agent or instance, and an unknown, malformed, forged or forgotten reference, all receive the same not-found answer, indistinguishable from one another. A context without `artifact_release` permission or profile receives the same tool-level answer as for any other tool, whether or not the artifact exists.
- [ ] T-509: after a release, `artifact_get`, the HTTPS download route and MCP resource reads all answer the reference as an unknown artifact.
- [ ] T-510: a transfer in progress when its artifact is released completes with the verified bytes.
- [ ] T-511: repeating a release while the released record is remembered answers released; once it is forgotten, the answer is not found.
- [ ] T-512: released bytes return to the artifact storage budget at once, or when the last active reader ends.
- [ ] T-513: an inline `artifact_get` answer made after its artifact was released, complete or partial, reports the artifact's availability as `released`.
- [ ] T-514: a browser provider configured with an approved private CA reaches an HTTPS destination whose certificate it issued; the same destination fails certificate validation without it; an unreadable or non-CA reference fails configuration.
- [ ] T-515: A client that offers no hybrid key exchange, or only TLS 1.2, is refused by the MCP, REST and artifact endpoints; a client offering X25519MLKEM768 connects and the negotiated group is X25519MLKEM768.
- [ ] T-516: A service whose TLS implementation cannot set the hybrid groups refuses to start and names the reason.
- [ ] T-517: Outbound connections negotiate a hybrid group with a server that supports one and complete with a classical group against a server that does not.
- [ ] T-518: A configured bundled engine that SearXNG does not load is reported as unavailable, with its name and reason, in capabilities and in search issues; a search over the remaining engines answers partial and names it; with no engine loaded the provider is unavailable.
- [ ] T-519: With search.contact_url set, the Wikipedia engine loads and its requests carry the contact in the User-Agent; without it no request carries contact information; an external deployment that sets it fails configuration.
- [ ] T-520: For each requested browser observation output that is not delivered, the core adds at most one issue of its own: its staging refusal of that output, or, when neither such a refusal nor a provider issue explains the output, one issue that it was not produced. A provider issue whose named outputs the core all refused is not reported; one that also names an output the core did not refuse is reported unchanged, as are several provider issues that name the same output. An issue attributed to an output the request did not include makes the provider result invalid. A provider that attributes no output still gets the core's issue for each requested output it did not produce. A delivered but clipped screenshot keeps its provider issue.
- [ ] T-521: With the operator setting `refuse`, or without the `browser_challenge` permission or the request's opt-in, a page presenting a challenge that clears itself is answered `access_restricted` and is not escalated to a browser; with a setting other than `refuse`, the permission and the opt-in, the content the page shows after the check clears is returned; a challenge that does not clear within `retrieval.challenge_wait_ms` is `access_restricted` under every setting, and one whose wait the call's deadline ends first is `timeout`. On `auto`, an HTTP 2xx, 403 or 503 response carrying a challenge marker escalates to a browser render under a setting other than `refuse` with the permission and the opt-in, recorded as `auto_escalated:challenge`, whether or not the page looks script-only, and under `refuse` fails `access_restricted` without escalating. Every such item carries a capture whose retrieval conditions record that a challenge was encountered and whether it cleared, including a refused or not-cleared item, which publishes no artifact; a challenge page is never returned as content.
- [ ] T-522: Without the `browser_render` permission, a `web_open` request for the browser route or `render: true` is refused before any fetch, and `auto` returns the direct HTTP result with an issue saying rendering might produce more; with it, `auto` escalates a script-only HTML page under the published rule and records the rule that fired. Other than by the challenge escalation T-521 states, no HTTP result carrying an issue escalates: a plain HTTP 403 or 503 without a challenge marker, HTTP 401, 407 and 429 responses and TLS failures never do. With `retrieval.auto_render` off, `auto` with `representation: image` stays on direct HTTP and returns the original with an issue naming the operator setting. `route: browser` with `render: false` is `invalid_request`, found by request validation before any authorization check or fetch. A browser render with no other omission is `completed`, with `shadow_roots_undetermined` recorded in its capture when it could not determine whether the page has content in closed shadow roots. A render whose only refused requests were background writes (TC-059: beacons, requests to another site, or to a host the operator lists) is `completed`, with `background_writes_refused:<n>` recorded in its capture; a refused request to the page's own site that is not a beacon or listed remains an `access_restricted` issue. A render of a page whose frames and open shadow roots were all read, or showed nothing, is not `partial` for them; its content frames' DOMs are published as artifacts of the capture, and frames whose document did not load are recorded as `frames_not_loaded:<n>`.
- [ ] T-523: A page that pushes oversized values (a 64 Mi-character address, a multi-MiB title, frame name and console output) reaches the service only as bounded messages, the service's memory does not grow with them, and a worker that sends an oversized or out-of-bound message is stopped and its call interrupted.
- [ ] T-524: A persona profile on a browser that declares persona support presents, in a page and a dedicated worker alike, the platform, language and time zone it claims at the engine's major version, without a headless brand; a persona profile on a browser without declared support, or one that sets a user agent, screen or device scale factor, is refused at configuration load.
- [ ] T-525: An enabled provider whose initialization failed serves again, without a restart of the service, once the cause is gone; a serving provider whose backend stops is reported unavailable and is started again by the service; every lifecycle call stays within its bound and no instance has two at once; a failure that lasts is retried at a wait that grows to the configured longest wait; and shutdown is not delayed by a check in progress.
- [ ] T-526: A browser profile without a persona presents the engine as a desktop Chrome of the engine's own major version on Linux unless it sets `identity: engine`: the page, its cross-site frames and a dedicated worker report the same user agent, client-hint brands (none of them a headless product) and platform, `navigator.webdriver` is false, the profile's language and time zone are reported, and the `User-Agent` and `Sec-CH-UA` headers the browser sends agree with them. A profile whose observed identity differs is refused when the provider starts. A profile with `identity: engine` presents the engine unchanged.
- [ ] T-527: `GET /health` is answered over the consumer-facing HTTPS endpoint without a credential, with only a status (`serving`, `starting` or `unavailable`) and whether search is served; a caller whose credential holds the `health` permission also receives each provider instance's name and state; no answer names an endpoint, an implementation, a reason or an error; a request with an invalid credential, a host the ingress does not allow or another method is refused; the `grenslan health` command exits 0 only when the running service, presenting its configured certificate, reports `serving`; and the reference image's health check reports the container healthy on that basis.
- [ ] T-528: `grenslan credential new --json` prints exactly one JSON object with `token` and `token_sha256`, the SHA-256 digest of the token in lowercase hexadecimal, on standard output and nothing else; an invalid invocation writes to standard error and exits non-zero; without `--json` the output is unchanged.
- [ ] T-529: A browser profile without a persona and without `identity: engine` reports, where it sets none itself, a screen of 1920 by 1080 when its viewport fits within one, and runs on at most eight processors, or on the number its `hardware_concurrency` names, so that a page and a dedicated worker of it report the same processor count and never more than that; a profile's `screen` and `hardware_concurrency` are reported as set; a persona profile may set neither. The reference image draws pages with installed fonts: Arial, Times New Roman and Courier New resolve to fonts of the same metrics, an emoji is drawn in color, and Chinese, Japanese and Korean text is drawn unless the image was built without those fonts.
- [ ] T-530: A browser navigation that ends in an error response without a body, in place of which the browser shows an error page of its own, is answered with that response's address, status and Retry-After, so that the issue of its status is reported as for a response with a body; the observation and the render that follow are of an empty document at that address, and nothing of the browser's own error page is returned, staged or published.

## 18. Project identity and naming

Grenslan is the adopted public product name, superseding the working designation Agent Research Engine (ARE). The name is an Old Norse word for inquiry or investigation, chosen for ease of spelling and pronunciation, distinctive identity and alignment with the service's purpose.

| Attribute | Adopted identity |
|---|---|
| Public product name | Grenslan |
| Canonical technical identifier | `grenslan` |
| Owner | RDF Industries, Inc. |
| Intended GitHub repository | `RDFIndustries/grenslan` |
| Product descriptor | Open-source, self-hosted research infrastructure for AI agents and applications |

Grenslan remains independent of QOR, Mnemosyne, Zygos and all other consuming applications. The rename applies to project documentation and project-owned technical naming examples; it does not alter interface semantics, licensing, provider selection, security requirements, existing decision IDs or acceptance criteria. Wire schemas, routes, URI formats and deployment paths remain provisional where previously identified as such. The intended repository is not a claim of repository creation, registry reservation, domain ownership or trademark clearance; these are not prerequisites to this naming adoption.

| Decision | Requirement |
|---|---|
| AD-433 | Project identity and naming |

No additional implementation acceptance criterion is introduced by the naming decision. Documentation consistency is checked editorially, not counted as an executed runtime acceptance test.

## 19. Outbound name resolution

Every outbound destination name is resolved through one service-wide resolver configuration: Grenslan's own requests, provider requests, and the egress proxy that resolves for bundled SearXNG and browser workers all use it. Without configuration it is the host's system resolver, so no external DNS service is needed by default. An operator may choose a default resolver using DNS-over-HTTPS or DNS-over-TLS, for privacy on the network path, and domain routes that send named domains and their subdomains to the customer's own resolver, for internal names that resolve only there. A domain route may use plain DNS only to a resolver at a non-public address, so an unencrypted lookup stays on the customer's network.

Resolution fails closed. A configured resolver that cannot answer fails the lookup as unresolved; there is no fallback to another resolver, the system resolver or plain DNS, and a routed name is never sent to any other resolver. A resolver's answer grants no access: resolved addresses remain subject to the destination's address rules and the connection-time checks (AD-400). The resolver servers are themselves explicitly configured destinations, given as addresses so that no bootstrap lookup is needed.

The retrieval preflight demonstrated this design with loopback fixtures (`docs/implementation/RETRIEVAL-VALIDATION.md` §3.5). The DNS message library is selected separately, with its license and integrity review.

| Decision | Requirement |
|---|---|
| AD-434 | Resolver selection and secure DNS |

## 20. Explicit artifact release

A consumer that has what it needs from a retained artifact can release it with `artifact_release`, instead of waiting for expiry or for the release that follows a completed delivery. Only the artifact's owner can release it, under its own `artifact_release` permission; any other request gets the same not-found answer as `artifact_get`, so release never discloses or removes another owner's artifact. Release frees the artifact's storage at once and its reference stops resolving on every delivery path. A transfer already sending verified bytes finishes first, and the storage it holds is freed when it ends; an inline `artifact_get` answered this way, complete or partial, reports the artifact as `released`. A repeated release answers released while the service still remembers the record, in the same bounded record that keeps expired artifacts.

| Decision | Requirement |
|---|---|
| AD-435 | Explicit artifact release |

## 21. Bot-detection challenges

Some sources answer an automated visitor with a bot-detection challenge before serving the page: an interstitial that examines the browser and clears itself after a short delay, a checkbox, or a puzzle. A challenge is not an access control in the sense of a login, paywall, license or explicit denial; those are never circumvented, whatever the challenge setting. Browser use by an agent acting on a person's instructions may act as that person would, and whether Grenslan proceeds through a challenge is the deployment's choice rather than a fixed property of Grenslan.

This policy applies to acquisition tools whose contract defines challenge handling: `web_open` now, and `web_traverse` and `web_search` retrieval when their contracts adopt it. Explicit browser sessions (the `browser_*` tools) keep their current behavior until a tool contract defines theirs. In those tools detection always runs. A published, versioned list of challenge markers (response headers such as `cf-mitigated: challenge`, and the script sources and element structure of well-known challenge services) is checked against the direct response and the rendered page. Markers match page structure, not prose, so a page that discusses a CAPTCHA service is not taken for a challenge; the list will miss new or unknown challenges.

The policy has three layers, each narrowing the one above: the operator's `retrieval.challenges` setting (`refuse` by default, `allow_passive` or `allow_checkbox`), the `browser_challenge` permission, and the consumer's per-request opt-in. With `refuse`, or with any layer missing, a challenge on a 2xx, 403 or 503 response ends the item as `access_restricted` and never causes escalation. With a setting other than `refuse`, the permission and the opt-in, a direct response carrying a detected challenge marker, whether its status is 2xx, 403 or 503, escalates on `auto` to a browser render when browser rendering is permitted and available and the request's budget is not exhausted, and is recorded as `auto_escalated:challenge`; a 403 or 503 without a marker never does. A browser render then waits, within the item's deadline and the operator's `retrieval.challenge_wait_ms`, for the check to clear itself, and returns what the page shows afterwards. A check that has not cleared after the full wait ends the item as `access_restricted`; a wait that the deadline ends first ends it as a retryable `timeout`, and both record the challenge as not cleared. A response or page carrying a detected marker is never retried or reloaded. `allow_checkbox` is accepted by configuration; until a tool contract defines the click, it behaves as `allow_passive`. Puzzles are never solved, and credentialed logins remain the separate, explicitly authorized path of Tool Contract TC-059. An item for a challenged page always carries a capture whose `retrieval_conditions` record `challenge_encountered` and `challenge_cleared` or `challenge_not_cleared`; a refused or not-cleared item carries that capture with no artifact, and a challenge page is never presented as content. Tool Contract TC-063 states the wire behavior.

| Decision | Requirement |
|---|---|
| AD-436 | Bot-detection challenge policy |

## 22. Documentation checkpoint 022

Round 10 remains adopted with current MCP compatibility only, URI-first large-artifact delivery and mandatory HTTPS for all consumer-facing network interfaces. The foundational architectural review is closed; all active implementation requirements target v0.1. Grenslan is adopted under AD-433. Revision 42 supersedes Revision 41 (Checkpoint 040) as the implementation baseline. It adopts Provider Contract revision 28, approved by the maintainer on 2026-12-24, which amends PC-067 with error responses without a body: a browser navigation that ends in an error response with no body, in place of which the browser shows an error page of its own, is answered as the page of that response with its status, and is observed and rendered as an empty document, never as the browser's error page. It adds acceptance criterion T-530 and adopts no new architecture decision. The Tool Contract stays at revision 26. Before it, Revision 41 supersedes Revision 40 (Checkpoint 039) as the implementation baseline. It adopts Provider Contract revision 27, approved by the maintainer on 2026-12-24, which amends PC-028 and the browser profiles of the provider configuration with `hardware_concurrency`: a profile without a persona that keeps the default identity reports a desktop screen larger than its window and runs on, and so reports, at most eight processors unless it names a number, and the reference image carries the fonts pages are ordinarily drawn with. It adds acceptance criterion T-529 and adopts no new architecture decision. The Tool Contract stays at revision 26. Before it, Revision 40 supersedes Revision 39 (Checkpoint 038) as the implementation baseline. It adopts AD-438 and Tool Contract revision 26 (TC-064), approved by the maintainer on 2026-12-23: the service answers `GET /health` on its HTTPS endpoint without a credential, with only a status and whether search is served; a caller whose credential holds the `health` permission also receives each provider instance's name and state; the `grenslan health` command and the reference image's health check ask that path; and `grenslan credential new --json` prints the new token and its digest as one JSON object. It adds acceptance criteria T-527 and T-528. The Provider Contract stays at revision 26. Before it, Revision 39 supersedes Revision 38 (Checkpoint 037) as the implementation baseline. It adopts Provider Contract revision 26, approved by the maintainer on 2026-12-23, which amends PC-028 and the browser profiles of the provider configuration schema: a profile without a persona presents the engine as a desktop Chrome of its own version on Linux (user agent, client hints and `navigator.webdriver`) unless the operator sets `identity: engine`, which leaves the engine as it is; the start-up probe refuses a profile whose page, worker or sent headers differ. It adds acceptance criterion T-526. The challenge policy (AD-436) is unchanged. Before it, Revision 38 supersedes Revision 37 (Checkpoint 036) as the implementation baseline. It adopts Provider Contract revision 25, approved by the maintainer on 2026-12-23, which amends PC-010 and the provider configuration schema: while the service runs, the core asks each serving provider instance for its health and initializes each unavailable instance again at an operator-configured interval (`health.check_interval_ms`, 60 s unless set, 0 to turn the checks off), each call within its bound and one lifecycle call per instance at a time; an instance that stopped serving is asked for its health once more before it is initialized again; the wait between one instance's initializations doubles up to `health.max_retry_interval_ms` and never ends; `initialize()` may therefore be called again on an instance, and never after `shutdown()`. The reference browser implementation takes the longest a browser worker may take to start from `adapter_settings.startup_timeout_ms` and declares its start-up allowance from it. It adds acceptance criterion T-525. No decision is added or changed, and the Tool Contract stays at revision 25. Revision 37 supersedes Revision 36 (Checkpoint 035) as the implementation baseline. It adopts Provider Contract revision 24, approved by the maintainer on 2026-12-20, which amends PC-010 so that a provider may declare a start-up allowance derived from its operator configuration, such as the time a process it starts may take to answer, and the core bounds its initialization by the longer of the instance's deadline and that allowance, while health checks, shutdown and requests keep the instance's deadline; the bundled SearXNG declares its `startup_timeout_ms`. It adds and changes no decision or acceptance criterion, and the Tool Contract stays at revision 25. Revision 36 supersedes Revision 35 (Checkpoint 034) as the implementation baseline. It adopts Provider Contract revision 23, approved by the maintainer on 2026-12-20, which amends PC-019 so that a direct HTTP retrieval instance may trust an operator-approved private certificate authority in addition to the public roots; it adds and changes no decision or acceptance criterion, and the Tool Contract stays at revision 25. Revision 35 supersedes Revision 34 (Checkpoint 033). It adopts Tool Contract revision 25 and Provider Contract revision 22, approved by the maintainer on 2026-12-19, which amend TC-013, TC-062, PC-007 and PC-038, additively to wire contract 1.0: a `web_open` item, and a browser session when it is created, moves to the next serving instance of its route only when an instance fails it with a failure of its own, never on an answer from the source and never to reach a destination the first instance's scope refuses, under one budget; the capture names the producing instance in a new optional `provider`; and `web_search` retrieval marks retrieved results with identical originals `identical_bytes`, and otherwise those ending at the same final URL `duplicate_url`, naming each other. No decision or acceptance criterion is added or changed. Revision 34 supersedes Revision 33 (Checkpoint 032) as the implementation baseline. It amends AD-365 and AD-428, approved by the maintainer on 2026-12-19: Grenslan runs as a local deployment whose consumer-facing endpoints are reached directly by clients on the same host or a private network and are not published as an internet service, so its certificates are privately trusted and publicly trusted certificates are not required. The text of T-501 is amended to match; no decision or acceptance criterion is added, and the Tool and Provider Contracts are unchanged. Revision 33 supersedes Revision 32 (Checkpoint 031) as the implementation baseline. It adopts Provider Contract revision 20, approved by the maintainer on 2026-12-14, which amends PC-026: the SHA-256 of an operator-selected browser executable is checked when the instance is created and before each launch, the executable is started by its path after that check, so its installation must not be writable by the service, and the instance is unavailable while the check fails; and an operator may declare, with `interact: false`, that such an executable cannot act on pages, so that its instance does not declare `browser.interact` and the core refuses interaction in its sessions as unsupported. No decision or acceptance criterion is added or changed, and the Tool Contract stays at revision 21. Revision 32 supersedes Revision 31 (Checkpoint 030) as the implementation baseline. It adopts Provider Contract revision 19, approved by the maintainer on 2026-12-14, which amends PC-026, PC-028 and the browser profiles of the configuration schema: a browser profile may carry an engine-level persona, a seed and a platform that the engine applies at launch, used only on a browser instance whose operator declares persona support; a persona profile sets no user agent, screen or device scale factor, its language and time zone are applied by the engine, and it is checked for presenting what it claims consistently in a page and a dedicated worker at the engine's major version, while profiles without a persona keep the Linux, engine-version rules. An operator may select an installed alternative executable for the reference browser implementation, pinned by SHA-256, through its `adapter_settings`. It adds acceptance criterion T-524. No decision is added or changed, and the Tool Contract stays at revision 21. Revision 31 supersedes Revision 30 (Checkpoint 029) as the implementation baseline. It adds AD-437, approved by the maintainer on 2026-12-13: the browser automation client runs inside the confined browser worker, and the service exchanges only bounded, Grenslan-defined messages with it, re-validating every value a worker returns and stopping a worker that violates them, with acceptance criterion T-523. The Tool Contract stays at revision 21 and the Provider Contract at revision 18. Revision 30 supersedes Revision 29 (Checkpoint 028) as the implementation baseline. It adopts Tool Contract revision 21, approved by the maintainer on 2026-12-12, which amends TC-013, TC-018 and TC-062 without changing the wire schemas: a caller that cannot fetch artifacts is refused with `access_restricted` before `web_open`, `web_traverse` or `web_search` retrieval acquires any page, since everything they acquire is delivered as artifacts; and a search result passed over for too little text carries an issue saying so. The Provider Contract stays at revision 18. No decision or acceptance criterion is added or changed. Revision 29 supersedes Revision 28 (Checkpoint 027) as the implementation baseline. It adopts Tool Contract revision 20, approved by the maintainer on 2026-12-12, which amends TC-013, TC-062 and TC-063, additively to wire contract 1.0: `web_search` with `retrieve` acquires pages from its returned results in order as `web_open` items would, under the search call's budget and the request's `challenges` setting; it skips results that cannot be fetched without counting them, tries the next result when one is not readable, up to twice `max_sources` attempts and never more than `retrieval.max_batch_urls`, and gives each attempt a share of the remaining deadline; it reads a direct page's text without running it, as traversal does; and each retrieved item names the discovery result it came from. The Provider Contract stays at revision 18. No decision or acceptance criterion is added or changed; T-411, T-463, T-485 and T-486 cover the composition. Revision 28 supersedes Revision 27 (Checkpoint 026) as the implementation baseline. It adopts Tool Contract revision 19 and Provider Contract revision 18, approved by the maintainer on 2026-12-11, which amend TC-018, TC-062 and TC-063, additively to wire contract 1.0: `web_traverse` acquires each page as a `web_open` item would, under one budget and the request's `challenges` setting; it stays within the starting host and `include_domains`, a start redirect that only adds or drops `www.` joining the boundary; it reads links without running the page, from the original or the published rendered DOM, labels each `next`, `document`, `sponsored`, `clutter` or `content`, follows only `next` and `content` links, a `next` link keeping its page's depth, and lists documents without fetching them; it returns each page's text from a budget shared evenly among the pages (`retrieval.traverse_text_chars`); it reports `documents`, `unvisited` and `skipped`; the caller's own bounds are not a shortfall; and the operator setting `retrieval.robots` decides whether robots.txt is applied to discovered links. No decision or acceptance criterion is added or changed; T-396 and T-444 cover the traversal. Revision 27 supersedes Revision 26 (Checkpoint 025). It adopts Tool Contract revision 18 and Provider Contract revision 17, approved by the maintainer on 2026-12-11, which amend TC-062, the browser-capture record of the Tool Contract and PC-067, additively to wire contract 1.0 and with no schema change to TOOL_SCHEMAS.json: `web_open` may share a kept answer between contexts when the operator sets `retrieval.cache_sharing` to `application` (within one application) or `all_applications` (across applications, the operator's authorization under AD-408); the default `owner` keeps each entry private to the context that made it. Only an answer whose response carried no `no-store` or `private`, and no `Set-Cookie` unless it was marked `public`, is shared, as providers report it in the new `private_response` fact. A context answered from another's entry receives the same capture, including a render's `browser` block, its own `source_id`, and its own artifacts over bytes kept once, each expiring with the acquisition's artifacts and charged in full to its application's share. No decision or acceptance criterion is added or changed; T-399, T-437, T-438 and T-446 cover the sharing. Revision 26 supersedes Revision 25 (Checkpoint 024). It adopts Tool Contract revision 17 and Provider Contract revision 16, approved by the maintainer on 2026-12-11, which amend TC-062 and PC-067, additively to wire contract 1.0: `web_open` keeps a bounded retrieval cache, private to the context that made each entry, that indexes published captures and artifacts without copying their bytes; `default` reuses a kept answer for `retrieval.reuse_ms` unless its response carried `no-store`, `cache_only` answers without network or browser activity, `revalidate` checks a kept answer with a conditional request and answers `revalidated` with the capture's `revalidated_at`, `fresh_independent` never reads it, and identical `default` requests in flight share one acquisition, recorded as `coalesced`. No decision or acceptance criterion is added or changed. Revision 25 supersedes Revision 24 (Checkpoint 023) as the implementation baseline. It adopts Tool Contract revision 16 and Provider Contract revision 15, approved by the maintainer on 2026-12-10, which amend TC-020, TC-062 and PC-067, additively to wire contract 1.0: browser observations and renders read the text, headings and links of open shadow roots as the page's and serialize them into the DOM, read rendered child frames with content into a `frames` list labeled with each frame's URL and bounded together with the page, publish each such frame's DOM as an artifact of the capture, record content frames whose document did not load as the capture condition `frames_not_loaded:<n>`, and report only what could not be read, naming the frames' origins. The text of T-394 and T-522 is extended to match; no decision or acceptance criterion is added. Revision 24 supersedes Revision 23 (Checkpoint 022). It adopts Tool Contract revision 15 and Provider Contract revision 14, approved by the maintainer on 2026-12-10, which amend TC-059, TC-062 and PC-034, additively to wire contract 1.0 and with no schema change to TOOL_SCHEMAS.json: a request the browser's write guard refuses that is a beacon, goes to a host that is not the same site as the top-level page's, or goes to a host the operator lists in the browser setting `background_write_hosts` is a background write, refused like any other but recorded as the capture condition `background_writes_refused:<n>` instead of an issue, and it does not make an action's effect uncertain. The text of T-522 is extended to match; no decision or acceptance criterion is added. Revision 23 supersedes Revision 22 (Checkpoint 021). It adopts Tool Contract revision 14 and Provider Contract revision 13, approved by the maintainer on 2026-12-09, which amend TC-062, TC-063 and PC-067, additively to wire contract 1.0 and with no schema change to TOOL_SCHEMAS.json: a 429 or 503 response's Retry-After holds its origin for every `web_open` retrieval of the service process, on both routes and across items, calls and applications, so that a later attempt to that origin waits for the hold when the wait leaves the retry reserve and otherwise answers `rate_limited` without sending a request, a capture that waited recording `origin_hold_waited`; holds are kept in memory only and bounded by the new settings `retrieval.max_origin_hold_ms` and `retrieval.max_origin_holds`; challenge detection reads the body prefix only of a body a browser renders as a page, and on a browser render also the challenge headers of the response that loaded the page, which a browser provider reports in `BrowserPage.signal_headers`; and a challenge found only in those headers is answered at once as one that did not clear. It adds and changes no decision or acceptance criterion; T-398 covers the origin holds and T-521 the challenge detection. Revision 22 supersedes Revision 21 (Checkpoint 020). It adopts Tool Contract revision 13 and Provider Contract revision 12, approved by the maintainer on 2026-12-08, which amend the retries of TC-062 and PC-067, additively to wire contract 1.0 and with no schema change: a retry or reload leaves a reserve after its pause for the attempt it starts, the longer of 250 ms and the duration of the attempt or navigation it repeats; the backoff is drawn below the room that reserve leaves; a Retry-After is honored only when it is shorter than that room; and when the retries end, the last attempt's result is answered, so a failed reload on the browser route answers its failure. It adds and changes no decision or acceptance criterion; T-397 covers the bounded retries. Revision 21 supersedes Revision 20 (Checkpoint 019). It adopts Tool Contract revision 12, approved by the maintainer on 2026-12-08, which amends TC-062 and TC-063, additively to wire contract 1.0 and with no schema change: one mapping of final HTTP statuses to issues on both `web_open` routes and for `browser_navigate`, under which an HTTP error page other than 401, 403, 407 and 429 is kept and published with a `partial` item; bounded retries of the statuses 408, 425, 429, 500, 502, 503 and 504 with jittered backoff and Retry-After, never of a challenge, recorded as `retried:<n>`; `render: false`, which turns off automatic escalation on `auto` and contradicts `route: browser`; the undetermined shadow-root limitation recorded as the condition `shadow_roots_undetermined`; challenge detection over an in-memory prefix of refused bodies; and a `timeout` for a challenge wait that the deadline ends. It adopts Provider Contract revision 11 (PC-067), under which providers report statuses, Retry-After and the shadow-root limitation as facts that the core maps to issues and conditions. It amends AD-436 for the timed-out wait and changes no other decision; AD-378 already requires bounded retries, backoff and Retry-After. It adds no acceptance criterion and amends the text of T-521 for the timed-out wait and the text of T-522 for `render: false` with `route: browser` and the `shadow_roots_undetermined` condition. T-397 covers the distinct outcomes of error statuses and the bounded retries, T-521 the challenge handling, including the inspection of refused bodies and the timed-out wait, and T-522 the escalation rules, the refusal of `render: false` with `route: browser` and the `completed` render that records `shadow_roots_undetermined`. Revision 20 supersedes Revision 19 (Checkpoint 018). It adds AD-436, the bot-detection challenge policy, approved by the maintainer on 2026-12-07, and amends AD-375 and AD-378 to refer to it, with acceptance criterion T-521. It adopts Tool Contract revision 11, with TC-062 (`web_open` routing, the published auto rule and the `browser_render` permission, with acceptance criterion T-522) and TC-063 (challenge handling and the optional `challenges` request property), both additive to wire contract 1.0, and Provider Contract revision 10 (PC-021, PC-028 and the optional `retrieval` operator settings). No other decision is changed. Revision 19 supersedes Revision 18 (Checkpoint 017). It amends the internal Provider Contract (revision 08, PC-058), approved by the maintainer on 2026-12-04, so that a provider issue may name the requested outputs it explains and each requested browser observation output that is not delivered is no longer reported twice by the core and a provider, with acceptance criterion T-520. It adds and changes no decision, the public issue shape is unchanged, and the Tool Contract stays at revision 08. Revision 18 supersedes Revision 17 (Checkpoint 016). It amends the internal Provider Contract (revision 07, PC-013), approved by the maintainer on 2026-12-03, so that an operator may set `search.contact_url`, a value of the operator's choosing that Grenslan passes to the bundled SearXNG for engines that use SearXNG's own User-Agent, including those that require a contact value, and so that every configured bundled engine the instance did not load is reported as unavailable by name and reason, with acceptance criteria T-518 and T-519. It adds and changes no decision, and the Tool Contract stays at revision 08. Revision 17 supersedes Revision 16 (Checkpoint 015). It amends AD-428, approved by the maintainer on 2026-12-03, so that consumer-facing endpoints accept only TLS 1.3 with a hybrid post-quantum key exchange (X25519MLKEM768 preferred) and refuse to start without one, and outbound connections offer a hybrid key exchange, with acceptance criteria T-515–517; no other decision is changed, the Tool Contract stays at revision 08 and the Provider Contract revision is unchanged. Revision 16 supersedes Revision 15 (Checkpoint 014). It amends the internal Provider Contract (revision 06, PC-036), approved by the maintainer on 2026-12-02, so that an operator may approve a private certificate authority for a browser provider through `browser.private_ca_ref`, with acceptance criterion T-514. It adds and changes no decision, and the Tool Contract stays at revision 08. Revision 15 supersedes Revision 14 (Checkpoint 013). It amends AD-435, approved by the maintainer on 2026-12-02, so that an inline `artifact_get` answer made after a release, complete or partial, reports the artifact's availability as `released`, with acceptance criterion T-513; no other requirement is changed. Revision 14 added AD-435, explicit artifact release, approved by the maintainer on 2026-12-02, with acceptance criteria T-508–512 and the `artifact_release` tool (Tool Contract TC-058). Revision 13 added AD-434, resolver selection and secure DNS, with T-504–507. Historical IDs remain reserved, not implementation requirements. Acceptance criteria remain unexecuted until implementation and recorded validation; their status is recorded in `docs/implementation/ACCEPTANCE-STATUS.md`.

| Item | Count or identifier |
|---|---|
| Active accepted decisions | 74 (AD-365–438) |
| Pending architectural decisions | 0 |
| Active acceptance criteria | 147 (T-384–530) |
| Next decision | AD-439 |
| Next test | T-531 |
| Next activity | Continue PRP-002 (retrieval) implementation |
