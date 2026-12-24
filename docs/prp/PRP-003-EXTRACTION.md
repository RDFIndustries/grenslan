# Grenslan v0.1: Structured Extraction and Provenance PRP

| Attribute | Value |
|---|---|
| PRP | PRP-003-EXTRACTION |
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Product target | v0.1, milestone 3 of 6 |
| Architecture | v0.1, Revision 33, Documentation Checkpoint 032 |
| Architecture decisions | AD-365 through AD-438 (74) |
| Architecture acceptance criteria | T-384 through T-528 (145) |
| Tool Contract | Revision 21; wire 1.0; TC-001 through TC-064 |
| Provider Contract | Revision 20; internal 1.0; PC-001 through PC-067 |
| Prerequisite | PRP-002 retrieval milestone demonstrated (`RETRIEVAL-GATES-2026-12-15.md`, 25 of 25 gates) and its handoff, `RETRIEVAL-HANDOFF.md` |
| Status | Adopted by maintainer, 2026-12-15 |
| Scope | Structured extraction of web captures in the native text formats, in a confined parser worker; derived representations with provenance; `web_read`, `web_find` and `web_links` |
| Date | 2026-12-15 (Pacific) |

## 1. Objective and exit deliverable

Turn the captures PRP-002 produces into bounded, source-addressable deterministic representations, and let a consumer read, search and enumerate links in them progressively. Parsing runs in a confined, short-lived parser worker, so that hostile content can cost at most the request that supplied it. The extraction layer is built on the Provider Contract's `ContentProcessor` interfaces and does not depend on which tool calls it, so that PRP-004 can add the `document_*` tools, uploads and the remaining formats on top of it.

This is the third increment of the same v0.1 product. Grenslan presents what a capture contains; it does not judge truth, summarize, translate or depend on an LLM, GPU or embeddings.

**Definition of done:** An authorized MCP client and REST client open a controlled HTML fixture with `web_open`, then use `web_read` to read it section by section with stable locators and bounded continuation, `web_find` to find exact passages with surrounding text and locators, and `web_links` to list its links with original and resolved URLs. The same works for the plain text, Markdown, JSON, XML, CSV and TSV fixtures, within the structure each format has. Every result carries its capture's provenance and, for derived output, its parent artifact and processing method. Mislabeled, malformed, unsupported and hostile inputs produce explicit, bounded outcomes; a parser that crashes, hangs or exceeds its limits is stopped without affecting the service or other requests. Another context's captures are not disclosed. Regression and milestone gate evidence is recorded.

## 2. Required reading and prerequisite gate

Before any source modification, read `AGENTS.md`, the Architecture and Decision Register, both contracts with their schemas and interfaces, `PRP-000-MASTER.md`, this PRP, and the PRP-002 records: `RETRIEVAL-HANDOFF.md` (§8 lists what this milestone may and may not assume), `RETRIEVAL-VALIDATION.md`, `ACCEPTANCE-STATUS.md` and `SERVICE-CONFIGURATION.md`.

**Primary architecture authority:** AD-380–384, AD-389–392, AD-394–395, AD-397, AD-402–403, AD-408–412, AD-418–421, AD-430 and AD-437 (the service re-validates what a confined worker returns). All other adopted requirements remain in force.

**Primary contract authority:** TC-016–017, TC-034–037, TC-042, TC-049–052 and TC-058; TC-026–028 for the structure, selectors, locators and coverage of the native text formats that `web_read` and `web_find` share with the document tools. PC-009, PC-011, PC-039–042, PC-052–058 and PC-062.

### 2.1 Baseline from PRP-002

| Item | State |
|---|---|
| Gate run | R-G01 to R-G25 passed at commit `1115318`, 2026-12-15 UTC, on the WSL2 x86-64 host (Python 3.15.2, Docker Engine 29.8.2); foundation F-G01 to F-G20 passed again |
| Acceptance ledger | 30 verified, 86 partial, 25 unverified, of 141 (RETRIEVAL-VALIDATION §40) |
| Enabled tools | 16, including `web_open`, `web_traverse`, `web_search` with `retrieve`, the six browser tools, `artifact_get` and `artifact_release` |
| Captures | Requested and final URL, method, capture time, media type, digest, route, cache disposition, and browser session and page state where rendered; originals, rendered DOMs, frame DOMs, screenshots and downloads published as owner-scoped artifacts |
| Confinement | `grenslan.workers.confine`: user, PID, mount and network namespaces, a private read-only root, tmpfs limits, a data-segment limit and Grenslan's seccomp profile; used by bundled SearXNG and the browser worker |
| Page text today | `retrieval/page_reader.py` reads text and labeled links with the standard library's HTML parser, in the service process, for routing, traversal and search-and-retrieve |
| Artifact store | Accepts `representation: original` only; refuses derived output |
| Not to assume | Persistence across restarts; any extraction pipeline, format detection beyond the media type, or parser worker |

Confirm the maintainer's review of the handoff, the gate report and the acceptance recheck before implementation. Rerun the PRP-002 regressions named in E-G01.

## 3. Scope and sequencing

### 3.1 In scope

- A confined parser worker and the trusted service side that starts it, bounds it, stops it and re-validates every message it returns.
- Format detection by content and structure within bounded inspection (PC-041), with explicit mislabeled, malformed and unsupported outcomes.
- Native text processors: HTML/XHTML (Trafilatura as reference extractor with lxml DOM parsing, AD-382), plain text, Markdown, JSON, XML (restricted) and CSV/TSV, implementing `InspectProcessor`, `ReadProcessor` and `FindProcessor` with the PC-040 minimum capabilities for these formats.
- Derived representations in the artifact store (TC-035, TC-051): parent artifact, capture, processing method and processor version, immutable, with stable locators.
- `web_read`, `web_find` and `web_links` through common dispatch, profiles and capability discovery, with continuation bound to the context, tool, request, capture, representation and position (TC-051).
- `web_open`'s `structured` representation and other representations this layer can produce, where the contract defines them; today they are reported as not produced.
- Distinguishing duplicate URLs, identical bytes and syndicated or related sources without inferring corroboration (T-391).
- Controlled and hostile fixtures, dependency and license records, gate evidence, documentation and the handoff to PRP-004.

### 3.2 Boundary with PRP-002

PRP-002 produces captures and publishes their bytes; this milestone consumes them. It does not re-implement acquisition, capture recording, routing, retries, caching or challenge handling. Representations it derives carry the capture and artifact they were made from. Whether the page text of `web_open`, `web_traverse` and `web_search.retrieve` moves from `page_reader` to the new layer is settled in E04's specification; keeping PRP-002's behavior is acceptable, and any change must keep R-G03, R-G16 and R-G17 passing.

### 3.3 Sequencing refinement: uploads and document tools move to PRP-004

The draft of this PRP and PRP-002 §3.3 placed the supplied-file upload workflow here. This PRP moves it, with the `document_*` tools for the native text formats, to PRP-004. Their criteria (T-400, T-418) are PRP-004's in PRP-000 §5, none of this milestone's criteria need them, and the upload endpoint is a new ingress surface whose security work belongs with the milestone that uses it. The `ContentProcessor` layer is built so that PRP-004's tools call the same processors without changing them. This is a sequencing refinement for maintainer review, not a change to the public contract or the product scope.

### 3.4 Out of scope

| Subsequent milestone | Work |
|---|---|
| PRP-004-DOCUMENTS | `POST /api/v1/uploads` (TC-024, the upload half of TC-052); `document_open`, `document_inspect`, `document_read`, `document_find` and the other document and image tools, for every format including the native text formats; PDF, Office and image processing and OCR, in parser workers extended from this milestone's |
| PRP-005-ARTIFACTS | Comprehensive lifecycle and cache, `citation_get`, `source_verify`, `quotation_verify`, optional inference and translation |
| PRP-006-INTEGRATION | Distribution, SDK, CLI and full conformance |

No semantic search, embeddings, summaries, translation or model-based extraction; no crawling beyond PRP-002's traversal; no permanent store.

## 4. Implementation-specific preflight

Record results in a new `docs/implementation/EXTRACTION-VALIDATION.md` as they are obtained. Pin versions only after verification against primary documentation, the lock and tests.

| Choice | Initial direction | Required proof before dependent enablement |
|---|---|---|
| HTML extraction | Trafilatura, applied to bytes already captured, never to a URL; lxml for DOM structure and links | Exact versions of Trafilatura and its whole dependency tree; licenses and redistribution, including the C libraries bundled in lxml (already inventoried in `DEPENDENCIES.md`); fidelity on golden fixtures for headings, links, lists, tables, code and metadata; no network or file access attempted |
| Other formats | Standard-library text, JSON and CSV with explicit size, depth and field limits; restricted lxml or defusedxml for XML (no DTD loading, entities, external references or network); a Markdown parser or a native structural scanner | Malformed, deeply nested, oversized and expansion fixtures fail with explicit outcomes inside the limits; the Markdown choice is justified by fidelity and dependency cost |
| Parser worker | One short-lived worker per extraction under `confine.py`: private read-only root, no network interface but loopback and no egress relay, a data-segment and CPU limit, a bounded tmpfs, input and output over a bounded channel, killed at the deadline or on cancellation | Probes from inside the worker show no network, no service files, secrets, sockets or other workers' data; a crash, hang, memory blow-up or oversized output ends that request only, with an explicit issue; measured startup cost per extraction. If `confine.py` cannot run without an egress relay, add that mode rather than an exception |
| Re-validation | The service checks every worker message against size limits and a closed schema, as for the browser worker (AD-437) | Malformed, oversized and out-of-range messages from a deliberately broken worker are refused |
| Locators | TC-051 code-point offsets and one-based indices in an immutable representation; section and heading identities stable within it | Locators returned by `web_find` resolve to the same text through `web_read`; a new processor version produces a new representation rather than changing an old one |
| Continuation | Opaque, expiring, scoped tokens per TC-051 | Forged, cross-context, cross-tool, changed-request and expired tokens are refused |
| Limits | Operator-configurable bytes in and out, nesting, expansion, elapsed time and memory, with defaults measured on fixtures | Each limit is exercised; partial output is labeled; the original artifact stays deliverable (TC-034, AD-420) |

Reference host and platform risks are unchanged from PRP-002: the WSL2 x86-64 host is the evidence host; arm64, rootless Docker and AppArmor hosts remain open risks. A host where the parser worker cannot be confined fails closed for extraction, while acquisition and original delivery keep working.

## 5. Work packages and execution order

Each package follows the PRP-002 workflow: a specification and plan, any needed Revision wording stopped for maintainer approval, implementation with focused tests, and one full validation and review at the end of the package.

### E01. Preflight and the parser worker

- Complete the §4 preflight for Trafilatura, lxml and the other parsers; record versions, licenses, notices and fidelity results.
- Build the parser worker and its trusted controller on `confine.py`: start, input, bounded output, deadline, cancellation, crash and kill handling, and re-validation of every message.
- Register the native text processor through the existing operator-controlled provider registry (PC-004, PC-060) with declared capabilities (PC-039, PC-056).
- Hostile-input and confinement fixtures from the start; they grow with each format.

### E02. Formats

- Format detection from content and structure within a bounded prefix (PC-041); report a material mismatch with the declared media type.
- Inspect, read and find for HTML/XHTML, plain text, Markdown, JSON (JSON Pointer paths), XML (restricted element paths) and CSV/TSV (columns and record ranges), meeting PC-040 for these formats.
- Explicit outcomes for mislabeled, malformed, ambiguous and unsupported input; the original remains deliverable (T-402, TC-034).

### E03. Derived representations and provenance

- Extend the artifact store to accept derived representations, recording parent artifact, capture, processing method and processor version; no invented lineage (TC-035, TC-051). Identical derived bytes may share storage, never identity.
- Carry the capture's requested and final URL, method, capture time, media type and cache disposition into every result built on it, and keep search snippets distinct from captured content (T-411).
- Stable locators within each immutable representation.
- Fixtures and assertions that distinguish duplicate URLs, identical bytes and syndicated or related sources, without treating any of them as corroboration (T-391).

### E04. Public tools

- `web_read`, `web_find` and `web_links` through common dispatch, validation (TC-049), profiles and `capabilities_get`; synchronous and asynchronous as the contract allows.
- Reads of already acquired content only; a missing, released or expired capture is reported as unavailable, never silently re-acquired (TC-017).
- Literal find by default, case-insensitive unless requested; bounded regex only if E01 shows a safe engine and budget, otherwise reported as unsupported. Complete no-match is distinguished from incomplete search (TC-028, TC-051).
- `web_links` returns original and resolved URLs with the TC-017 filters; a link grants no retrieval authority.
- Bounded output with continuation and coverage, provenance on every page (T-404, T-489, T-401).
- `web_open` representations this layer produces; the page-text decision of §3.2.

### E05. Integration, regression and handoff

- `scripts/gate-evidence.sh` gains an `extraction` milestone and an evidence script runs every E-G gate, with the PRP-002 retrieval gates as regressions.
- Documentation: configuration of the processor and its limits, the parser worker, supported structure per format and known limitations.
- `EXTRACTION-HANDOFF.md`, including the `ContentProcessor` layer, locator and representation conventions and worker boundary that PRP-004 extends.

## 6. Public tool enablement

| Tool or interface | PRP-003 disposition |
|---|---|
| `web_read`, `web_find`, `web_links` | Enabled for captures in the native text formats |
| `web_open` | Adds the representations this layer produces |
| `capabilities_get` | Reports the new tools, formats and their limitations truthfully |
| `artifact_get`, `artifact_release`, HTTPS GET and MCP resource reads | Extended to derived representations, with unchanged authorization, expiry and release semantics |
| Uploads and `document_*` | Deferred to PRP-004 (§3.3) |
| Other tools | Unchanged |

At most 19 public tools are enabled at the exit gate. No public schema change is expected: the adopted schemas already define these tools and derived artifacts. If a package finds that one is needed, it is proposed as a Revision for maintainer approval before implementation.

## 7. Controlled fixtures and milestone acceptance gates

Use controlled fixtures, including golden HTML pages, each native format, mislabeled and malformed files, and hostile inputs (entity expansion, deep nesting, very long lines and fields, huge outputs, pathological regex input, parser crash and hang triggers). The E-G labels are milestone evidence labels, not new acceptance criteria, as in PRP-002 §7.

| Gate | Fixture and measured assertion | Primary T references |
|---|---|---|
| E-G01 | Retrieval handoff verified; artifact release, resource reads, delivery authorization, capture records, traversal and search-and-retrieve regressions re-run | PRP-002 regressions |
| E-G02 | Canonical URL duplication, byte identity and syndicated or related sources are distinguished; none implies corroboration | T-391 |
| E-G03 | Golden HTML preserves headings, links, lists, tables and code with attribution; each native format exposes its structure; mislabeled, malformed and unsupported fixtures have explicit, bounded outcomes | T-401, T-402 |
| E-G04 | Exact finding returns stable locators that `web_read` resolves, surrounding text and bounded continuation, without embeddings | T-404 |
| E-G05 | Results distinguish discovery snippets from captures and carry the required acquisition metadata | T-411 |
| E-G06 | A capped multi-section read identifies omitted content, resumes, and keeps source attribution on every part | T-489 |
| E-G07 | Cross-context and cross-application access, forged and mismatched continuations, released and expired captures, unavailable representations and artifact integrity | T-401, T-402, T-411 (negative paths) |
| E-G08 | Inside the parser worker: no network, files, secrets or sockets; entity, expansion, nesting and output limits hold; a crash, hang or memory blow-up ends one request with an explicit issue while others complete; malformed worker messages are refused | T-409, T-410 (text-format portions) |

**Gate policy:** every gate passes on the evidence host for milestone completion. Criteria owned by later milestones (T-409, T-410 and others touched here) stay partial, naming their owner. Do not mark a criterion verified from a partial gate.

### 7.1 Evidence record

As in PRP-002 §7.1: gate and mapped AD, T, TC and PC references; commit and clean-tree state; versions; exact command, time and result as PASS, FAIL, BLOCKED or NOT RUN; negative assertions with the observed evidence; scope measured and what remains. Report acceptance counts only from executed evidence.

## 8. Security stop conditions

Do not enable or claim the dependent capability if:

- Parsing runs outside the confined worker, the worker can reach the network, service files, secrets or sockets, or a confinement failure is bypassed rather than reported.
- A parser can resolve external entities, DTDs or references, execute content, or write outside its bounded temporary storage.
- A hostile input can exhaust the service's memory or CPU, stall unrelated requests, or produce output the service accepts without re-validation.
- A locator, continuation token or artifact URI grants access across contexts, or a derived representation misstates its parent, method or coverage.
- A missing capture is silently re-acquired, or an incomplete search or read is reported as complete.
- A dependency is unlicensed or unvalidated, or extraction needs a runtime download, network access, an LLM, a GPU or embeddings.

Report the blocker, keep valid independent progress, and propose compliant alternatives for review.

## 9. Handoff and next milestone

At completion provide reviewable changes, the dependency and license records, the parser worker's confinement evidence, the processor capability matrix by format, configuration documentation, gate and regression evidence with the acceptance ledger, and `EXTRACTION-VALIDATION.md` and `EXTRACTION-HANDOFF.md` with PRP-004's prerequisites. Do not start PRP-004 implementation until this milestone's gate is demonstrated and PRP-004 is reviewed.

## 10. Review points

Confirm the sequencing refinement in §3.3, the parser worker design in §4, the format support and limitations recorded in E01 and E02, locator stability across processor versions, and the page-text decision in §3.2.
