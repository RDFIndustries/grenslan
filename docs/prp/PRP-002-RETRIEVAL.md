# Grenslan v0.1: Retrieval and Browser Implementation PRP

| Attribute | Value |
|---|---|
| PRP | PRP-002-RETRIEVAL |
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Product target | v0.1, milestone 2 of 6 |
| Architecture | v0.1, Revision 33, Documentation Checkpoint 032 |
| Architecture decisions | AD-365 through AD-438 (74) |
| Architecture acceptance criteria | T-384 through T-530 (147) |
| Tool Contract | Revision 12; wire 1.0; TC-001 through TC-064 |
| Provider Contract | Revision 20; internal 1.0; PC-001 through PC-067 |
| Prerequisite | PRP-001-FOUNDATION adopted; supplied handoff reports all 20 foundation gates passed on selected host; formal implementation acceptance and raw evidence review remain prerequisites |
| Status | Adopted by maintainer, 2026-11-28 |
| Scope | Direct HTTP(S) acquisition, browser execution, scoped interaction, traversal, isolation, bounded execution and minimum retained-resource delivery |
| Date | 2026-11-28 (Pacific) |

## 1. Objective and exit deliverable

Extend the working foundation into an authorized, browser-capable research service. A consumer should be able to acquire static and JavaScript-dependent public or specifically authorized internal sources, select an authorized acquisition route, work within an isolated explicit browser session, observe structured page state, perform permitted typed navigation/interactions and obtain attributable original bytes or screenshot references. Search-and-retrieve composition and bounded traversal must use the same authorization, network, execution, provider and attribution boundaries as atomic retrieval.

This is the second increment of the same v0.1 product, not a new release or autonomous research agent. Grenslan acquires evidence and presents available observations. It does not judge truth, autonomously plan research, own durable evidence custody, orchestrate consuming agents or depend on an LLM or GPU.

**Definition of done:** An authorized MCP client and REST client acquire a static fixture through direct HTTP(S) and a scripted fixture through Playwright/Chromium, create and close a scoped browser session, obtain bounded structured observations and a resolvable screenshot/original artifact, reject stale handles and ungranted state-changing interactions, execute a bounded search-and-retrieve/traversal, and obtain clear partial or failure results when limits or policies prevent work. Independent network enforcement must prevent prohibited connections from the service retrieval path and untrusted browser processes, not merely reject a URL string. Scope, expiry, revocation, cancellation and shared budgets remain enforced. Regression and milestone gate evidence is recorded.

## 2. Required reading and prerequisite gate

Before any source modification, read:

1. `AGENTS.md`.
2. `docs/ARCHITECTURE.md` and `docs/DECISION_REGISTER.md`.
3. `docs/contracts/TOOL_CONTRACT.md`, `docs/contracts/TOOL_SCHEMAS.json`.
4. `docs/contracts/PROVIDER_CONTRACT.md`, `docs/contracts/PROVIDER_INTERFACES.py`, `docs/contracts/PROVIDER_CONFIG_SCHEMA.json`.
5. `docs/prp/PRP-000-MASTER.md`, adopted `docs/prp/PRP-001-FOUNDATION.md` and this PRP.
6. Actual foundation validation, handoff, test evidence and repository history, including `docs/implementation/FOUNDATION-VALIDATION.md`, `FOUNDATION-HANDOFF.md`, `ACCEPTANCE-STATUS.md`, `PROVIDER-REGISTRATION.md`, `SEARXNG-EGRESS.md`, `EXECUTION-DESIGN.md`, `EXTENSIONS.md` and `SERVICE-CONFIGURATION.md`, or their documented equivalents.

Inspect the existing checkout, branch and working tree. Reuse the actual package layout, shared validated contracts, provider registry, authentication, ingress, scheduling, budgets, context and policy components. Do not recreate the foundation or overwrite maintainer changes. Verify the foundation's F-G01–F-G20 gate evidence (commands, environment, results, known blocked assertions); rerun relevant regression tests. The supplied foundation handoff and acceptance ledger establish the reported baseline in Section 2.1. The raw gate report and checkout were not supplied for this drafting review. Confirm maintainer acceptance of F01–F08 and review the actual recorded evidence before beginning implementation; this document neither reruns nor independently certifies those gates. Missing mandatory foundation gate evidence or unresolved security-critical prerequisites block the dependent work, not the preparation of this PRP. Record actual findings and resolve blockers rather than silently weaken gates.

The active decision register remains normative, the architecture explains its intent and adopted contracts define exact behavior. New architecture decisions or incompatible contract changes require explicit review; use current requirement IDs, never resurrect archived decisions. The PRP does not modify the architecture or existing public/provider schemas.

**Primary architecture authority:** AD-374–379, AD-390–391, AD-397–405, AD-410–414, AD-418–419, AD-421–422, AD-429 and AD-431. AD-368, AD-380–384, AD-389, AD-392–395, AD-406, AD-408–409, AD-416, AD-423–427, AD-428 and AD-430 govern the applicable composition, evidence, artifact, safety, configuration and transport boundaries. All other adopted requirements remain in force.

**Primary contract authority:** TC-013, TC-015–022, TC-035–037, TC-042–046, TC-048–053, TC-055; PC-005–011, PC-019–038, PC-055–061, PC-064–066.

### 2.1 Foundation baseline from supplied implementation records

The maintainer supplied `FOUNDATION-HANDOFF.md`, `ACCEPTANCE-STATUS.md` and the approved `PROVIDER-REGISTRATION.md`. Treat these as the implementation baseline, not a reason to reimplement or revise the foundation.

| Item | Reported state |
|---|---|
| Foundation gate run | F-G01 to F-G20 passed at commit `12001fb`, 2026-11-29 UTC, on the selected WSL2 x86-64 host, Docker Engine 29.8.2. F-G09 incorporates the previously recorded 2026-11-28 live API smoke, not a repeat. |
| Acceptance ledger | 12 verified, 58 partial (foundation portion), 50 unverified, total 120. Retain statuses until measured evidence supports a change; retest prior verified criteria against new retrieval behavior where applicable. |
| Validated stack | Recorded Python 3.15.2 with OpenSSL 3.5.9, uv 0.13.10, mcp 2.3.0 (MCP revision 2026-07-28), Starlette 1.10.0, uvicorn 0.54.0, AnyIO 4.16.0, httpx2 2.16.2, SearXNG 2026.12.1+21ec6283b. These are handoff-reported pins, not independent recommendations; use the actual checkout and lock as authority. |
| Existing infrastructure | HTTPS ingress, common dispatch, scope and credential enforcement, operator-registered providers, outbound connector and SearXNG egress proxy, discovery cache, per-application admission, shared budgets, cancellation, in-memory owner-scoped operations and shutdown drain. Six available tools; artifact routes and MCP resource reads declared but not serving bytes. |
| Remaining platform risks | Ubuntu 23.10+ AppArmor user-namespace restriction, arm64 and rootless Docker unvalidated; Windows/macOS Docker untested. Host docker0 absent, documented build workaround only. |
| Other limitations | Fairness per application, illustrative execution/cache defaults, anonymous-only live hosted API checks. No release or push reported. |

Reference the actual dated report `docs/implementation/evidence/FOUNDATION-GATES-2026-11-29.md` and reproduce through `scripts/check.sh`, `uv run pytest --gate F-G05` (or appropriate gate), and `scripts/gate-evidence.sh` as needed. Preserve the repository's established evidence format and test markers. Reuse the existing outbound client based on the locked httpx2 distribution; assess gaps for streaming instead of introducing a second HTTP stack or replacing a working lock without evidence and approval.

**Pre-implementation decisions:** (1) confirm maintainer acceptance of the foundation and this PRP, (2) recommend retaining the selected WSL2 x86-64 host as the milestone reference and carrying Ubuntu 23.10+ AppArmor, arm64 and rootless Docker as documented open platform risks, subject to maintainer confirmation, and (3) approve the narrow resource-delivery sequencing refinement in Section 3.2. On any target whose required browser sandbox or worker isolation is unavailable, fail closed. Do not use the SearXNG host build workaround as a browser runtime networking exception. Actual sandbox/egress design and supported browser build must pass technical preflight before implementation that depends on them.

**Provider registration:** Adopt the existing approved R1–R5 implementation decisions, including one closed JSON manifest per implementation, platform IDs `linux-x86_64`, `linux-aarch64` or `any`, exact installed distribution versions, verified SHA-256 for each external executable/data file (including browser binaries) and license notices, enabled-provider verification before ingress bind, and identical checks by `check-config` without initialization. Use derived container images plus an operator-written launcher for extensions; no discovery, consumer-driven installation, or runtime browser downloads. Python package integrity remains locked image-install verification, not a new startup rehash requirement. Disabled providers follow existing registry behavior. Do not claim a provider is eligible for the selected host until manifest and runtime sandbox checks are satisfied.

## 3. Scope and sequencing

### 3.1 In scope

- Implement direct HTTP(S) RetrievalProvider on the foundation's existing httpx2-based outbound client, validating streaming, policy and transport enforcement.
- Implement common core acquisition routing (auto, http, browser), bounded one-or-many web_open, bounded traversal and bounded search-and-retrieve composition.
- Implement approved Playwright-controlled Chromium reference BrowserProvider and separate BrowserController/BrowserEngine contracts; preserve engine replaceability.
- Implement transient browser acquisition and explicit browser session lifecycle, profile selection, session ownership/expiry, scoped navigation, readiness, observations, typed interactions, screenshots and browser-acquired downloads.
- Validate and enforce network policy at actual connection boundaries for service retrieval and browser workers, including redirects, DNS change/rebinding, all subresources and alternative network paths.
- Establish tested browser process/OS isolation, protected scoped resource staging, independent egress enforcement, no access to unrelated providers/credentials/files or internal management endpoints.
- Extend foundation scheduling and operation management to retrieval/traversal, shared deadlines/rate limits/byte/worker budgets, cancellation, partial results, cleanup and cache freshness.
- Retain minimal original and rendered capture representations and browser screenshot/download artifacts with attributable source/capture identities, verified SHA-256, expiry and secure delivery.
- Provide the minimum authorized artifact_get, HTTPS binary GET and MCP resource read necessary for actual resource references returned in this milestone. Do not return a URI that cannot be resolved as declared.
- Validate approved alternative browser targets (Clearcote Open, Brave Origin) for actual supported platform, compatibility, license, sandbox and network policy. Demonstrate common interface with an approved compatible alternative where feasible; otherwise explicitly report blocked/unavailable tests and retain the requirement for the v0.1 conformance gate.
- Provide controlled fixtures, implementation and dependency/license records, regression and milestone evidence, runtime documentation and handoff for PRP-003.

### 3.2 Narrow sequencing clarification: minimal artifact delivery

The Master PRP schedules full artifact delivery and progressive content processing in PRP-003, and comprehensive lifecycle/cache/verification in PRP-005. However, the adopted Tool Contract requires working authorized resource references for captured originals and browser screenshots. PRP-002 therefore pulls forward **only the minimum retained-resource publication/read path necessary to make its own retrieval outputs usable**.

Implement scoped immutable staging, validated digest and size, bounded expiring metadata, authorized reference lookup, binary streaming, applicable bounded inline content and active-read protection. Reuse or extend existing foundation storage; no permanent archive, database mandate or new public endpoint. This is a sequencing refinement for maintainer review, not a change to public contract or product scope. The one public addition, the `artifact_release` tool (AD-435, Tool Contract TC-058), is a separately approved contract amendment implemented by the R07.1 follow-ups under R07; it is served through the existing MCP and REST tool endpoints and adds no new endpoint. PRP-003 expands it to supplied-file ingestion, structured content, complete progressive processing and applicable representation delivery; PRP-005 completes comprehensive evidence/cache/verification lifecycle.

When a capability cannot be delivered safely, report the limitation; never publish a fabricated available reference. Do not defer working authorization or expiry to a later milestone.

### 3.3 Out of scope in milestone 2

| Subsequent milestone | Deferred work |
|---|---|
| PRP-003-EXTRACTION | Full Trafilatura and structured HTML extraction, native JSON/XML/CSV/Markdown processing, source-addressable sections/passages, public web_read/web_find/web_links, full typed supplied-file upload workflow and progressive representation access |
| PRP-004-DOCUMENTS | PDF layout/table/rendering, Office, image processing, image_open/inspection/transforms, OCR, document tool suite and processing workers |
| PRP-005-ARTIFACTS | Comprehensive storage/cache maintenance, citation_get, source_verify, quotation_verify, optional inference, translation and model-assisted OCR |
| PRP-006-INTEGRATION | Full portable reference distribution, SDK/CLI, all integration and complete acceptance suite |

Basic bounded text/link observation of captured HTML for route evaluation, traversal and browser observations is within this PRP. It is not full HTML/document extraction or an assertion of complete page semantics. No generic crawling at scale, arbitrary browser scripting, stealth bypass, challenge handling beyond the deployment's challenge policy (AD-436), automatic account login, state-changing research by default, model-driven browsing, distributed scheduler or full research archive.

## 4. Implementation-specific preflight

Complete applicable preflight in the actual repository and target execution environment before dependent code. Do not guess library/browser versions, allow a browser to run without its security sandbox, treat successful local execution as proof of isolation, or bypass source restrictions. Extend `docs/implementation/RETRIEVAL-VALIDATION.md` as results are obtained. Pin exact versions and compatible browser binaries only after verification using primary documentation, actual lock and environment tests.

| Choice | Initial implementation direction | Required proof before dependent enablement |
|---|---|---|
| Foundation compatibility | Use existing validated Python/lock, current stable MCP and shared HTTPS service | Actual PRP-001 gate evidence; regression and exact contract hashes; no legacy/unsafe ingress fallback |
| Direct acquisition | Existing locked httpx2 outbound client with controlled async streaming transport | Test DNS/connection-target binding, redirect validation, scoped credential use, TLS verification, timeout/limits, compression treatment, cancellation and connection pool isolation; adapt transport if SDK defaults do not meet policy |
| Browser/controller | Playwright + matching standard Chromium binary, both replaceable by contract | Pin compatible versions, executable integrity and licensing under approved registration R1–R5; prove actual sandbox on selected host/container, headless operation, page and download limits |
| Alternatives | Clearcote Open and Brave Origin evaluation candidates, no automatic commercial/licensed edition | Verify actual binary/source distribution, supported architectures, Playwright/controller compatibility, sandbox, licensing/redistribution, network behavior and identity consistency; disable if unresolved |
| Worker isolation | Restricted per-trust-domain processes/OS boundary with scoped temporary filesystem, restricted identities and independent egress | Reproducible negative tests from actual untrusted worker environment; filesystem, process, secret, internal endpoint and direct network denial; stronger required isolation fails closed |
| Destination enforcement | Shared independent enforcement integrated with existing foundation policy; controlled connector/broker and OS-level restriction candidate | Prove actual socket destination validation, DNS binding and redirect/subresource/WebSocket coverage; workers cannot use direct or alternative egress; no unapproved TLS interception or certificate disable; block unsupported channels |
| Resource staging | Bounded scoped temporary storage and validated atomic publication; small memory metadata and per-scope limits | Measured quotas, SHA-256 and exact streaming behavior, ownership, expiry, active reads, interruption cleanup, no permanent research database |
| Rendering limits | Operator-controlled bounded sessions, page/readiness/actions, screenshot/pixel/download limits | Measure sane default limits against controlled fixtures; enforce actual worker/resource limit, not only caller parameter validation |
| Traversal | Deterministic bounded breadth-first traversal candidate; conservative URL identity | Fixture cycle/duplicate/redirect paths, depth and limit boundaries, stable ordering, nested budget proof |
| Observability | Redacted structured logs, bounded diagnostic metadata | No browser profile secrets, source credentials, raw private queries, download content or mandatory telemetry exported; review browser/runtime network calls |

The product's reference target remains Linux x86-64 and ARM64 where compatible. For PRP-002, the proposed execution-evidence host is the foundation's selected WSL2 x86-64 host; arm64, rootless Docker, Ubuntu 23.10+ AppArmor and other deployment hosts remain open risks until validated. A container alone is not a sufficient sandbox. Windows/macOS Docker/WSL are deployment targets subject to actual provider/platform validation. Record unavailable features by platform, not blanket compatibility assertions. Optional alternative browser validation cannot weaken standard Chromium isolation. Lack of an approved compatible alternative does not justify bundling a restricted binary or falsely closing T-454/T-462; record the gap and follow-up.

### 4.1 HTTPS and outbound policy (explicit)

All consumer-facing endpoints, including MCP, REST, resource reads and binary artifact delivery, remain HTTPS-only, including localhost, same-host, container networks and LAN. TLS 1.3 only, with a hybrid post-quantum key exchange (X25519MLKEM768 preferred); a service that cannot provide it refuses to start (AD-428, Revision 17). Preserve certificate identity, validity and trust verification; configure approved private CAs. No plaintext client ingress, no legacy MCP/HTTP+SSE, no certificate-error fallback to insecure transport.

Per AD-428, an explicitly authorized outbound HTTP-only research source may be retrieved. This does not permit insecure client ingress. Validate every outbound URL scheme, actual destination and applicable disclosure/credential scope. Do not automatically downgrade failed HTTPS to HTTP. Treat HTTPS-to-HTTP redirect as a policy-sensitive transition; deny by default unless the operator's explicit outbound policy permits that destination/transition and no protected credential or content is disclosed. Invalid/untrusted HTTPS upstream certificates produce explicit failure, not a browser-engine workaround. Any decision to prohibit outbound HTTP altogether would be a distinct maintainer policy/architecture choice, not assumed from this PRP.

## 5. Work packages and execution order

### R01. Foundation checkpoint and retrieval preflight

- Inspect the existing Grenslan checkout and adopted contract revisions; record branch/state, foundation result evidence and actual baseline hashes without destructive actions.
- Review all F-G gate outcomes, pending risks, network/security and dependency lock. Verify the supplied baseline against the actual gate report and acceptance ledger; obtain the maintainer's pre-implementation decisions in Section 2.1. Rerun the relevant foundation regressions for authorization, TLS, provider registration, rate limits, operations and discovery.
- Validate candidates in Section 4 with minimal disposable proof-of-concept tests. Establish reproducible pinned dependencies/browser binaries and applicable license/source/integrity records. No mandatory runtime downloads.
- Select a tested isolation/egress design for Linux execution. Document privilege and OS requirements, fallback limitations and how it will fail closed before untrusted browsing is enabled.
- Establish bounded local controlled HTTP/HTTPS and scripted fixture hosts, protected test certificates and controlled DNS/redirect policy tests. Do not use private production credentials or unauthorized live endpoints.

**Deliverables:** `RETRIEVAL-VALIDATION.md`, selected/tested technical choices, dependency lock updates and sanitized fixtures. If a security mechanism cannot be validated, block dependent behavior, continue unrelated approved work, and report.

### R02. Core acquisition and direct HTTP(S) provider

- Implement the adopted RetrievalProvider and RetrievalRequest/Result types using actual configured provider context, approved HTTP transport and shared resource scope.
- Acquire bytes with streaming and bounded buffering, request deadline, max_download_bytes, encoded/decoded size and expansion limits, safe response metadata and no unsolicited external references. Preserve exact retained original representation; document transfer/content-encoding treatment and verify actual digest. Never describe a truncated response or failed body as complete original bytes.
- Preserve requested/final URL, actual redirects and observation time, reported media type, actual route and cache condition. Sanitize credentials or protected query material from diagnostics; do not expose arbitrary upstream headers/cookies.
- Reuse connections only where compatible with credential, network, disclosure, personalization and freshness requirements. Revalidate actual connection destination; no unrestricted environment proxy configuration that bypasses policy. Do not forward destination-scoped secrets across unapproved redirects.
- Support explicit HTTP(S) route; handle bounded redirects, upstream access restrictions, retryable failures and rate limits via existing foundation scheduling. Do not retry arbitrary unsafe external actions. No silent fallback from TLS failure, access challenge or denied destination; an access challenge is handled only as the deployment's challenge policy permits (AD-436), and its handling is recorded.
- Detect incomplete transfer, inconsistent content length, oversized/compressed response, cancellation and timeouts. Preserve valid authorized partial outputs only if correctly labeled; clean aborted staging.

**Deliverables:** replaceable HTTPX retrieval adapter, direct fixture retrieval with correct attribution, streamed original bytes and negative tests.

### R03. Independent network and worker enforcement

- Reuse or extend foundation NetworkScope, DisclosureScope and scoped credentials. Policy must be checked for initial URL and every actual connection, not just browser interception or DNS precheck.
- Canonicalize permitted HTTP(S) URL and host input, reject malformed/ambiguous authority, prohibited schemes and destination forms, embedded credentials and invalid addresses. Apply allow/deny policy to canonical resolved addresses, IPv4/IPv6 equivalents, actual socket destination, port, DNS changes, redirects and rebinding. Use explicit narrow exceptions only for independently authorized internal sources and controlled fixtures.
- Enforce default denial of unintended loopback/private/link-local/metadata/host-management endpoints, internal search/inference/DB/worker sockets and host Docker socket. Respect controlled authorized network scopes; do not grant unrelated privileges to browser workers.
- Restrict browser workers at OS/process level so all applicable network paths are mediated or denied, including frame/subresource, redirect, script fetch/XHR, websocket, dynamic DNS, service worker, direct DNS/UDP/QUIC or other alternate channels where applicable. If a path cannot be controlled, disable/deny it and explicitly report limitation. Browser request interception is defense-in-depth, not the independent policy boundary.
- Enforce approved DNS and target binding such that actual connection cannot escape checked scope, including retries and connection pool reuse. Provide independent egress evidence from the actual worker context. No blanket host networking or privilege escalation.
- Restrict process identity, filesystem, mounted inputs, writable temporary location and capability handles to the assigned scope. No unrelated files, credentials, process state, internal service socket or administrative access. Preserve browser sandbox and process isolation. Apply separate stronger process/OS isolation for mutually untrusted contexts; fail closed if required isolation unavailable.
- Scope diagnostics and metrics; no unapproved telemetry, provider fallback disclosure or credentials returned to model. Untrusted fetched instructions and model-like text remain inert data.
- Implement AD-434 resolver selection and secure DNS: one service-wide resolver configuration in the service configuration file, used by the direct client, the bundled SearXNG egress proxy and browser workers; system resolver by default; DNS-over-HTTPS or DNS-over-TLS default and domain routes as configured; plain DNS only to non-public resolvers; fail closed with no fallback; resolver answers grant no access. Build on the retrieval preflight design (RETRIEVAL-VALIDATION §3.5) with the selected dnspython library.

**Deliverables:** verified independent destination/worker boundary, the AD-434 resolver on every outbound path, fixture deny/allow proofs and security design record. Do not expose browser capability before this gate is demonstrated. Review the existing confined SearXNG egress pattern for reuse without sharing its internal destination permissions, credentials or network namespace; prove any browser-specific adaptations independently. Do not disable AppArmor, use --no-sandbox, mount a Docker socket, or grant privileged container execution to make a test pass.

### R04. Reference browser provider and engine/controller boundary

- Implement BrowserProvider via separate registered BrowserEngine and BrowserController components, using Playwright and approved pinned Chromium. Do not duplicate public session/auth/operation management in the adapter. No arbitrary public executable/launch flags, arbitrary scripting, developer-tools injection or provider installation.
- Launch through validated isolated worker handle, approved engine/profile and scoped resource/network context. Verify sandbox actually operates in target environment. Provide bounded startup, health, shutdown and crash/interruption classification.
- Support bounded transient sessions for auto/browser web_open and explicit sessions for six browser tools. Preserve controller/engine abstraction and configured instance identity. Transient session cleanup must not destroy independently retained authorized artifacts.
- Implement operator-defined compatible profiles: engine, user agent, viewport, screen, scale, language, locale, time zone and approved supported properties. Default/fixed/profile-set selection as adopted; optional randomized selection once at creation from approved complete compatible profiles. Keep selected profile consistent across lifetime and report unsupported properties. A profile must not grant source-access or network permission.
- Validate standard Chromium reference first. Evaluate Clearcote Open and Brave Origin via same approved interface; no automatic download/install/license purchase or change to network policy. Record actual compatibility, supported platform and license/security findings.

**Deliverables:** reference browser startup/health/session acquisition, separate engine/controller implementations, profile fixtures and alternate browser evaluation record.

### R05. Browser lifecycle, navigation, observation and state handles

- Implement browser_session_create, browser_navigate, browser_observe and browser_session_close under the canonical schema. Public browser operations are synchronous; internal async dispatch and independent sessions can execute concurrently within existing budgets.
- Core issues opaque authorized browser_session_id; scope to application/user/agent/instance and effective authority. Provider uses internal handle. Do not use MCP protocol sessions or connection stickiness. Enforce configured lifetime, per-context/provider/global concurrency, expiry, revocation, shutdown and cleanup; closing is scoped and idempotent for already closed authorized session when supported by the contract.
- Isolate cookies, browser storage, identity settings, downloaded files, page handles, context/profile and temporary memory. Clean state before any eligible reuse. Do not reuse across independent trust domains when stronger isolation required; do not share credentials or sessions.
- Navigate only within scope, with bounded dom_ready/load/selector readiness and deadline. Selector support must be bounded and non-executable; do not accept arbitrary JavaScript. Return available observations with explicit incompleteness if criterion fails; a load event alone does not guarantee semantic completeness.
- Observe current URL/title, bounded rendered text, headings, links, accessibility-oriented elements, permitted element actions and optional DOM/screenshot representations; include actual observation time, page state and limits. Do not claim complete content when dynamic/omitted/blocked. Escape or treat all observed strings as inert data.
- Core issues page_state_id and opaque elements bound to exact session, frame/document and relevant observed state. Revalidate actual state immediately before use; invalidate handles on navigation or material state change. Do not silently retarget another element, selector or page. Serialize or reject concurrent conflicting actions in a session. Observations must not expose password values, cookies or confidential session internals.
- Crash/expiry/revocation yields explicit unavailable/interrupted issue; never silently recreate state. Cancel eligible work and clean isolated process resources. Preserve separately published authorized captures.

**Deliverables:** scoped session lifecycle, navigation/readiness and observation implementation; stale handle, isolation, expiry, crash and cleanup fixtures.

### R06. Typed interactions, screenshots and acquired downloads

- Implement browser_interact discriminated scroll/click/fill/select/press and browser_screenshot viewport/bounded full-page/region/element selectors. Validate session/page-state/element ownership, freshness, action parameters, target bounds, request limits and provider capability before effect.
- Evaluate authorization of actual expected effect and disclosure, not merely action name, element text or HTTP method. TC-059 defines how the write guard establishes an action's effect, and how user logins are supplied and typed. Ordinary research may perform bounded read-only actions where safely established; authentication, external changes, sending messages, publishing, purchases and uploads require distinct explicit authorization. Where effect or target cannot reasonably be established within granted scope, deny/request expanded authority; never treat a click or Enter as automatically harmless.
- Enforce network policy independently during scripted side effects/subresource requests. Do not accept arbitrary user scripts, Playwright code, selector-as-code or untrusted tool-like page instructions. Do not solve challenge puzzles or circumvent access restrictions by changing profiles/providers; a bot-detection challenge is handled only as the deployment's challenge policy permits (AD-436).
- For allowed effects, use approved typed action translated by controller, track actual effect/uncertainty and irreversible actions; never retry a potentially external state change without authority. Serialize actions; report stale/conflict rather than applying to another page. Return updated page-state handle when valid.
- Screenshot captured page state under width/height/pixel/memory/deadline limits. Return retained artifact reference by default, bounded inline when specifically permitted, or applicable authorized download. Preserve time, source URL, browser/session/page-state provenance in capture/core metadata using accepted public schema; classify actual screenshot as original bytes of its own capture or derived representation with real parent and method, not fabricated HTML original. No fake parent links to satisfy schema.
- Intercept browser-acquired downloads into scoped staging with authorized effect, actual requested/final URL, observation time, content type and limits; no automatic external upload or execution of files. Browser local paths are never exposed. Run through the same validation/hash/artifact pipeline as direct retrieval.
- Where screenshot download mode is requested, return an authorized artifact descriptor/reference and resolve the HTTPS download through the adopted artifact_get/download flow. Do not add undeclared public fields. Honor bounded inline and resource limits.

**Deliverables:** typed authorized interaction and screenshot tools, protected screenshot/download staging, state-changing denial and uncertain effect tests.

### R07. Capture provenance and minimum artifact delivery

- Implement/reuse core capture and source identities distinguishing search discovery, actual HTTP(S)/browser acquisition, rendered page/screenshot and derived representations. A new live observation receives distinct capture identity even if bytes identical; no overwriting prior observation or representing snippets as captured content.
- Stage immutable bytes with scoped temporary storage, enforce effective limits and validate actual size/media type and independently computed SHA-256 before publishing. Preserve reported vs actual media-type limitations; full format recognition and structured parsing are PRP-003/004. Return safe original bytes when processing not available. Distinguish incomplete output and unavailable originals.
- Use adopted Artifact and Capture definitions, actual identifiers, expiry, availability, timestamps and processing attribution. A returned available URI must resolve exactly retained bytes and integrity. If using a derivative, retain real parent/lineage; do not invent lineage. Preserve capture provenance across bounded outputs and browser downloads.
- Implement minimum scoped artifact_get reference/inline/download, `GET /api/v1/artifacts/{artifact_id}` over HTTPS and authorized MCP resources/read where appropriate to this milestone; retain exact bytes and validated MIME. Bounded MCP response limits apply; direct binary transfer for large resources. Never force large PDFs/images into model context.
- Enforce owner/context permission, expiry, revocation, integrity and disclosure on every access and stream, including active authorized reads protected from ordinary eviction. An opaque ID, digest or URI grants no authority. Non-disclosing denial, expiry/corruption/missing outcomes are explicit for authorized requests as permitted. No secret in download route, no paths, no permanent evidence archive.
- Bound storage and metadata count, TTL, staging cleanup, orphan/interruption cleanup, per-context limits, cache association and shutdown; fail explicitly when quota exhausted. Cache reuse private by default, scoped to authorization/credentials/representation/freshness. No consumer permanently retains Grenslan resources by ID alone.
- Preserve retention independence from browser closure; revoked or expired resources remain inaccessible. Record what remains for full artifact/upload/processing/lifecycle milestones.

**Deliverables:** minimal capture and artifact record, scoped byte staging and authorized delivery, integrity/expiry/cross-context tests.

### R08. Route orchestration, bounded traversal and search-and-retrieve

- Implement web_open single URL or bounded URLs batch under TC-016. Respect explicit http/browser route; auto normally attempts direct retrieval for static sources and may escalate for authorized dynamic rendering need. Respect render flag and representation compatibility; communicate unsupported requested representation and safe original fallback. No browser escalation to defeat denial, TLS error, credentials or rate limit, other than the challenge escalation of TC-062 and AD-436; auto escalation follows the published rule and the `browser_render` permission (TC-062). Separate item outcomes/provenance; enclosing budgets span all items.
- Detect bot-detection challenges on both routes and handle them by the deployment's challenge policy (AD-436, TC-063): the operator's `retrieval.challenges` setting, the `browser_challenge` permission and the request's opt-in, each narrowing the one above. Implement `refuse` and `allow_passive`; `allow_checkbox` is accepted by configuration and behaves as `allow_passive` in `web_open`. On `auto`, a 2xx, 403 or 503 response carrying a detected marker escalates only when `pass` is honored, browser rendering is permitted and available, and the request's budget is not exhausted (TC-062); a plain 403 or 503 never does. Never present a challenge page as content; record `challenge_encountered` and `challenge_cleared` or `challenge_not_cleared`; never solve a puzzle.
- Implement bounded conservative static link/text observation where needed without executing fetched markup (or use authorized rendered DOM), keeping original representation and limitations; do not conflate this with complete structured HTML processing. Do not fetch embedded links automatically merely because text references them.
- Implement web_traverse from one authorized starting URL using deterministic ordering, default starting host boundary, explicit include_domains constrained by existing authorization, max_depth/max_pages, visited tracking, effective current connection policy and shared budgets. Include redirect and duplicate handling, preserve per-item results, coverage and omitted/deferred/blocked traversal where known. Depth 0 means start only; do not silently broaden host or exceed count when redirect/duplicates occur. Respect cancellation; no open-ended crawl.
- Extend existing web_search.retrieve deterministic composition under TC-013. Select up to requested eligible sources according to effective discovery ranking and budget; use authorized web_open path. Preserve discovery/provider attribution separately from actual capture and per-item failure. No LLM-driven source selection or interpretation. If text/other requested processing not supported, return available bounded compatible observations or attributable original with explicit limitation; do not fabricate excerpts. No forced full artifact inline.
- Support applicable cache freshness for acquired observations: default, cache_only, revalidate, fresh_independent. Cache-only causes no network or browser navigation; distinguish stored access from live capture. Conditional unchanged observation identifies revalidation without claiming downloaded new original bytes. Independent acquisition bypasses incompatible cached/coalesced observation, uses independently scoped transient session where applicable. Cache entries distinguish context, credentials, route, representation and capture settings. Do not silently re-fetch a requested retained artifact.
- Report true empty results separately from provider/access/network or extraction errors. Respect shared limits, Retry-After and bounded permitted retries/fallback; do not bypass access or limit by alternate providers.
- Map final HTTP statuses to issues with one core mapping for both `web_open` routes and `browser_navigate` (TC-062, PC-067): an HTTP error page other than 401, 403, 407 and 429 is kept and published with a `partial` item. Retry 408, 425, 429, 500, 502, 503 and 504 within `limits.max_retries` and the deadline, with jittered backoff and Retry-After, in the direct HTTP provider and by reloading a `web_open` render's transient session; never retry a challenge, and record `retried:<n>`. Refuse `render: false` with `route: browser`. Record an undetermined shadow-root limitation as `shadow_roots_undetermined`. Inspect an in-memory prefix of 401, 403, 407 and 429 bodies for challenge markers without staging it, and answer a challenge wait the deadline ends as `timeout` (TC-063).

**Deliverables:** integrated authorized direct/browser web_open, traversal, and search composition with deterministic fixture evidence and actual provenance.

### R09. Bounded execution, cancellation and fault containment

- Expand existing operation manager to eligible web_open/web_traverse/search composition, keeping sync default and explicitly requested async acceptance. Return typed operation result, issues and available partial output; keep browser session tools synchronous.
- Share enclosing deadline, byte/output/download/temp storage, page/depth, retry, worker and provider limits across all nested work, redirects, subrequests, render, screenshots and batch/traversal children. Enforce actual scheduling and resource use rather than duplicating limit fields. Do not let intensive browser work indefinitely starve lightweight search.
- Recheck authority and revocation before admission, during queued/active protected work and artifact transfer. Stop eligible child work and release capacity on cancellation/timeout; preserve valid authorized results and uncertainty. Explicitly report already irreversible or uncertain external effects, never promise reversal.
- Handle disconnect without silent sync detachment, bounded async result expiry, graceful shutdown, browser crashes and process interruption. No durable job replay or automatic replay of uncertain interactions. If shared execution/coalescing exists, independently verify compatible scope and cancellation; disable where independent observation or authorization would be violated.
- Exercise quotas, output truncation/continuation, storage exhaustion and cleanup under load. Record measured defaults and limits; no unauthorizable status/operation/resource access.

**Deliverables:** extended operation management, shared budget/fault/cancellation tests and resource cleanup evidence.

### R10. Integration, regression and handoff

- Run relevant foundation regressions, all mandatory retrieval gate checks and actual HTTPS MCP/REST integration against controlled fixtures with identical authority. Validate exact public schema envelopes and no unauthorized tool advertisements. Maintain current-only MCP policy established during foundation.
- Demonstrate reference browser in intended isolated runtime/container using actual network/file/process negative probes; a browser running on an unrestricted workstation is not isolation evidence. Verify authorized exceptions are scoped, actual browser sandbox works and protected internal endpoints remain inaccessible.
- Record actual versions, platform, alternative browser evaluation, licensing, configuration, runtime resource measurements, test commands/results, blockers and T-status evidence. Update the existing ACCEPTANCE-STATUS.md rows without altering copied criterion text, preserving verified/partial/unverified distinctions and foundation evidence. Use dated retrieval gate reports under docs/implementation/evidence/ and existing gate runner/test markers.
- Update README and operator configuration documentation truthfully. Include applicable provider notices/source/distribution records; no unreviewed dependency. Record observed limitations (render readiness, formats, processing, profiles, supported platforms, security requirements).
- Produce `docs/implementation/RETRIEVAL-HANDOFF.md`, `RETRIEVAL-VALIDATION.md`, gate result matrix and PRP-003 prerequisites. Preserve authoritative contracts unless maintainer expressly approves changes. Do not publish/push or start PRP-003 automatically.

## 6. Public tool enablement

| Tool or interface | PRP-002 disposition |
|---|---|
| web_search, image_search | Preserve foundation behavior; enable deterministic search-and-retrieve for web_search |
| capabilities_get | Truthful effective authorized implemented capabilities incl. engine/format limitations |
| operation_status, operation_results, operation_cancel | Extend to eligible retrieval/traversal and composition; preserve foundation |
| web_open | Direct HTTP(S), authorized browser route and bounded auto acquisition |
| web_traverse | Bounded deterministic traversal with coverage and actual captures |
| browser_session_create, browser_navigate, browser_observe, browser_interact, browser_screenshot, browser_session_close | Implement six synchronous browser tools; independent concurrent sessions |
| artifact_get | Minimum safe reference/inline/download access for retained retrieval artifacts only |
| artifact_release | Owner-only release of retained artifacts (AD-435, TC-058) |
| HTTPS GET artifact and MCP resources/read | Resolve actual available authorized originals/screenshot artifacts with applicable bounds |
| web_read, web_find, web_links | Deferred to full progressive extraction in PRP-003; internal bounded link observation is not public web_links |
| document_* and image_open/image_inspect/image_transform/image_ocr | Deferred to applicable processing milestones; original image/PDF bytes may be captured by web_open |
| citation_get, source_verify, quotation_verify; uploads | Deferred to applicable PRP-003/005 scope; preserve capture/locator/identity metadata needed by later tools |

The six foundation tools plus eight new web/browser tools plus minimal artifact_get and artifact_release are a maximum of 16 implemented public tools at the exit gate, subject to authorization/configuration/capability. Other 17 remain defined but not operational. Do not silently advertise unsupported operations or fake completeness. No public schema additions other than the adopted `artifact_release` amendment (TC-058). Retain exact names and adopted error/status mapping, including partial with explanatory issues, stale_handle, conflict, access_restricted, resource_limit, timeout, cancelled, interrupted, artifact_expired, integrity_error and other applicable adopted issue codes.

## 7. Controlled fixtures and milestone acceptance gates

Use controlled reproducible fixtures and sanitized test-only HTTPS endpoints. Explicit local fixture exceptions must be narrowly scoped, not global production-private-network allowances. Probe actual network targets using instrumented sentinel hosts/listeners that record whether a connection occurred; a rejected API return without observing traffic is insufficient. For isolation, exercise the actual worker/process identity and egress boundary, not only the trusted service unit. Live public testing is optional where authorized, bounded and non-sensitive; it does not replace fixtures.

The following R-G labels are milestone evidence labels, not new architecture acceptance criteria. T references are primary mapping, not assertions of existing success. Multi-milestone T criteria remain partial/unverified until their complete adopted scope is demonstrated.

| Gate | Fixture and measured assertion | Primary T references |
|---|---|---|
| R-G01 | Verify foundation handoff and mandatory F-G results; rerun current schema, HTTPS/auth, provider discovery, rate/operation and authorization regressions; no current-only MCP/HTTPS downgrade | T-385 (portion), T-419–423, T-481–482, T-491–493, T-496, T-499–500 |
| R-G02 | Controlled static HTTP and HTTPS source via direct RetrievalProvider; actual captured bytes, requested/final URLs, media type, time, method and hash match fixture; TLS certificate trust/identity failures explicit | T-392, T-411–413, T-429, T-453 |
| R-G03 | JS-dependent fixture: direct route differs from rendered DOM; authorized Chromium/Playwright browser rendering produces actual observed script-generated elements; auto selects route transparently, explicit HTTP/browser respected; challenge handling follows the deployment's policy | T-392, T-396–397, T-453, T-521, T-522 |
| R-G04 | Single/batch web_open partial item failures (success, timeout, denial, access challenge, provider failure); source snippets not captured evidence; batch cannot multiply download/time budgets | T-386 (portion), T-397, T-411, T-444, T-493 |
| R-G05 | Authorized fixed and randomized-approved profiles remain consistent within session lifetime; different independently created sessions maintain isolated identity and state; unsupported options explicit | T-393, T-424, T-526, T-529 |
| R-G06 | Create/navigate/observe/close; bounded load/dom_ready/selector fixtures including perpetual background work; explicit incomplete observation; independent context/session IDs and lifecycle expiry | T-394, T-396, T-420, T-424, T-514, T-520, T-530 |
| R-G07 | Dynamic mutation/navigation invalidates relevant page/element state; stale/forged handles and wrong session/context rejected; conflicting same-session actions serialized/rejected without applying to wrong element | T-394, T-420–421 |
| R-G08 | Read-only scroll/expand/search fixture permitted only with scoped effect/disclosure; actions whose effect the write guard bounds (TC-059: GET search and filter forms, cookie banners, "load more", download buttons) permitted under ordinary interaction permission; other form submissions, purchase, message, comment, external write and unknown effect the guard cannot bound denied; authentication denied without separate `browser_authenticate` permission and a login supplied for the page's origin; sentinel confirms no state change through a data-changing request; arbitrary script rejected. Writes a site makes through a plain GET request are the accepted, documented risk of TC-059. | T-395, T-431 |
| R-G09 | Bounded viewport/full-page/region/element screenshots with actual state/size/provenance; URI and approved bounded inline form; correct bytes/hash, incompatible selectors/oversize denied or partial; text-only client not forced image binary | T-394, T-413, T-417, T-488 |
| R-G10 | Browser-downloaded bytes stage under same policy and attribution as HTTP(S); interrupt/oversize/redirect fail safely; no executable content launched, no host path exposed | T-411–413, T-426–427, T-439–440 |
| R-G11 | Cross-app/user identical agent-name fixtures cannot access/reuse cookies, storage, profile, downloads, temporary files or page handles, or release another context's artifacts; clean reuse; distinct trust-domain stronger isolation; missing boundary fails closed | T-420, T-424–425, T-432, T-508 |
| R-G12 | Direct acquisition SSRF negative probes for loopback/private/link-local/metadata/management, alternate IPv4/IPv6 forms, malformed URL and unauthorized port; actual connection sentinel remains untouched; approved scoped exception succeeds | T-426 |
| R-G13 | DNS rebinding/change, redirects to prohibited targets, HTTPS downgrade policy, certificate error and credential-cross-origin tests; connector binds checked actual destination and no secret reaches unauthorized sentinel | T-423, T-427, T-429–430, T-458 |
| R-G14 | Real browser worker script/iframe/image/CSS/fetch/WebSocket/redirect and alternate direct/DNS network-channel probes; forbidden sentinel not contacted; permitted fixture works; browser interception alone cannot bypass underlying egress boundary | T-426–428, T-472 |
| R-G15 | Browser worker filesystem/process probes deny unrelated secrets, files, protected internal SearXNG/inference/DB endpoints and Docker host socket; actual sandbox remains enabled; nonprivileged runtime where applicable | T-425, T-428, T-432, T-448 (portion), T-472 |
| R-G16 | Cyclic/repeated link fixture, redirects, cross-domain candidates, max_depth=0 and bounded depth/page limits; stable ordering, visited count, partial coverage and per-item failure; discovered link is not authority | T-396, T-444 |
| R-G17 | Deterministic bounded web_search.retrieve against ordered fixture results, per-source actual acquisition/attribution separate from snippets; unavailable text/processor explicit, safe original fallback; no hidden AI or broadening selection | T-411, T-463 (portion), T-485–486 |
| R-G18 | Two live observations with identical bytes receive distinct capture IDs; hit/revalidate/cache_only/fresh_independent distinguish outcomes, cache-only emits no traffic, no incompatible shared observation; private/credential-specific keys remain isolated | T-399, T-412, T-437–438, T-446 (if enabled) |
| R-G19 | Authorized artifact_get + HTTPS binary GET + applicable MCP resource reads return exact retained original/screenshot bytes; ID guessing/cross-context denied, no secret URLs; expire/corrupt/missing resource explicit, active authorized read protected from ordinary eviction; owner-only artifact_release hides the artifact on every path, lets a transfer in progress complete and repeats idempotently; an inline answer made after a release reports it released | T-413, T-417, T-421–422, T-439–440, T-487, T-490, T-497–498, T-508–511, T-513 |
| R-G20 | Queue/global/provider/application/browser/byte/time/worker limits under concurrent retrieval; lightweight search progresses; nested subrequests and traversal cannot multiply allocation; bounded Retry-After/retry and cancellation | T-398, T-441, T-442 (browser portion), T-443–444 |
| R-G21 | Explicit async web_open/traverse accepted then scoped status/results/cancel; preserve usable partial results; sync disconnect/timeout stops eligible work, revoked context blocked, unrelated session unaffected | T-420, T-422, T-443–446 |
| R-G22 | Browser crash, worker failure, session expiry, service shutdown/restart, interrupted staging, storage quota and cleanup; no silently recreated session or automatic replay; no unverified bytes published; retained authorized artifacts independent of session closure; released bytes return to the artifact budget at once or when the last reader ends | T-424, T-436, T-439–440, T-445, T-512 |
| R-G23 | Actual configured reference Chromium/Playwright integration and approved alternative target evaluation via shared controller/engine contracts, observed platform/licensing/sandbox/egress results; unavailable alternatives disabled and blocked/unverified criteria recorded | T-393, T-454, T-460, T-462, T-524 |
| R-G24 | Independent authorized MCP and REST consumers retrieve equivalent controlled fixture evidence (both HTTPS); only actually supported/configured tools advertised; no reliance on QOR, GPU/LLM or permanent archive; invalid TLS and legacy MCP still denied | T-385 (portion), T-386, T-450 (portion), T-481–484, T-494–500 |
| R-G25 | One service-wide resolver configuration applies on the direct client, the bundled SearXNG egress proxy and a browser worker: a DNS-over-HTTPS or DNS-over-TLS default leaves a plain-DNS sentinel untouched; routed internal names reach only their route's resolver and fail closed when it is down, with no query to any other resolver; a plain-DNS route to a public address is refused at configuration load; a resolver identity failure fails the lookup; a private answer is denied unless the destination allows private addresses; without configuration the system resolver is used | T-504–507 |

**Gate policy:** All mandatory reference execution/security/retrieval and foundation regression assertions must pass on the actual selected target environment for milestone completion. Alternative-specific gates require actual evaluation and evidence; if no approved compatible alternative is available, report specific blockers and mark T-454/T-462 unverified, not passed. Assess whether the remaining alternative work requires maintainer resolution before v0.1 release; do not enable unsafe/unlicensed components to make a test pass. Full parser/Office/OCR, durable evidence, complete SDK/CLI and all platform conformance remain subsequent milestone scope. Do not claim a full T criterion based on a partial gate or design test.

### 7.1 Evidence record

For each gate/test record:

- Gate ID and mapped existing AD/T and TC/PC references.
- Actual commit/worktree baseline, test file/name, selected dependency/platform/browser versions, scope and redacted configuration.
- Exact command, date/time, expected and actual result with PASS/FAIL/BLOCKED/NOT RUN.
- Actual negative assertions and independent sentinel evidence, including observed outbound traffic and process/filesystem tests where applicable.
- Scope of criterion measured, outstanding pieces, reproduction and fix/retest notes.

Maintain the full conformance ledger (139 criteria since the Revision 20 amendment). Report actual cumulative counts only from executed evidence; no bootstrap, schema or preflight check alone establishes runtime T compliance.

## 8. Security stop conditions

Do not enable or claim completion of the dependent capability if:

- A consumer-facing route becomes plaintext or accepts invalid TLS, or legacy MCP bypasses existing ingress policy.
- The proposed transport cannot enforce actual destination across DNS/redirect/retry/connection reuse.
- Browser can reach forbidden destinations or internal service/host endpoints directly, or browser interception is the only egress control.
- Required process/OS isolation cannot be demonstrated, browser sandbox disabled, prior context state leaks, or unrelated secrets/files are accessible.
- Typed interaction could perform ungranted state-changing action, disclose private data, accept arbitrary script or silently retarget stale elements.
- Provider/browser fallback bypasses source access, security, network or license restrictions.
- Returned resource URI is fabricated/unresolvable, artifact bytes/digest/provenance misleading, expired/unauthorized access permitted or staged incomplete bytes presented as complete.
- Budgets/cancellation are not enforced across children, unbounded work starves other users, or uncertain actions are automatically replayed.
- A reference dependency is unlicensed/unvalidated, or runtime must download executable components or use mandatory external AI, GPU, telemetry or a permanent research archive.

Report the actual blocker, preserve valid independent progress, propose compliant alternatives for review. Never weaken an adopted requirement to demonstrate a successful retrieval.

## 9. Handoff and next milestone

At milestone completion provide:

1. Reviewable implementation changes in the authorized checkout (do not commit/push/publish unless authorized).
2. Reproducible dependency lock, browser binary/integrity records, selected isolation/egress proof and installation/test instructions.
3. Actual controller/engine/reference/alternative capability matrix with platform/license and security findings.
4. Redacted retrieval/browser/provider configuration and HTTPS credential/network/worker isolation documentation.
5. Gate and regression evidence, architecture T-status ledger, actual enabled tools and known partial/unverified outcomes.
6. `docs/implementation/RETRIEVAL-VALIDATION.md` and `RETRIEVAL-HANDOFF.md`: actual results, decisions, risks, artifact/lifecycle boundaries, follow-up requirements and precise PRP-003 prerequisites.

Do not proceed to PRP-003 implementation until this milestone gate is demonstrated and PRP-003 is reviewed. PRP-003 builds on actual captures and secure retained resources to provide structured HTML/native format extraction, progressive access and supplied-file processing under the adopted contracts.

## 10. Approval

The maintainer adopted this PRP on 2026-11-28 and decided the Section 2.1 pre-implementation items:

1. The foundation (F01–F08) and this PRP are accepted.
2. The selected WSL2 x86-64 host remains the milestone reference. Ubuntu 23.10+ AppArmor, arm64 and rootless Docker remain documented open platform risks.
3. The Section 3.2 sequencing refinement (minimum artifact delivery for retrieval outputs) is approved.

The maintainer also directed that, during R01, the Ubuntu 23.10+ AppArmor workarounds be investigated (sandboxing is required; no workaround may disable it), and that Brave Origin and Clearcote Open be checked as alternative browser targets. Work packages are executed one at a time, each with its own design and plan, starting with R01.

Following that research, the maintainer decided on 2026-11-28:

- **Clearcote Open** is the Clearcote open (free, reproducible) build. It is evaluated as an alternative browser and may be found unsuitable.
- **Brave Origin** is installed by the operator, never bundled. The container may accept Brave Origin's Linux free tier only when the operator explicitly configures that acceptance; Grenslan never accepts third-party terms by default.
- **Browser identity and access restrictions.** Realistic, consistent browser fingerprints from operator-defined profiles, including engine-level fingerprint consistency such as Clearcote's, are permitted so that ordinary public pages do not misclassify research traffic as automated. This is within AD-375's identity profiles and does not override authorization, network rules or external access restrictions. When a source presents an explicit restriction (a CAPTCHA or other challenge, a bot wall, a login wall or a paywall), Grenslan reports `access_restricted`. It does not solve the challenge, switch browser, provider or profile to get past it, or retry to evade it. This is how this PRP applies its Section 3.3 exclusion of stealth and challenge bypass, the decision register's rule that fallback does not circumvent restrictions, and AGENTS.md §5.

The maintainer amended this PRP on 2026-11-29, after adopting AD-434 (resolver selection and secure DNS, Revision 13) from the retrieval preflight:

- R03 also implements the AD-434 resolver on every outbound path.
- Gate R-G25 measures it, mapped to T-504 to T-507, and the conformance ledger counts 124 criteria.

The maintainer decided on 2026-11-29, after the browser runtime preflight (RETRIEVAL-VALIDATION §5), to defer the alternative browser evaluation (R01 part 4):

- Playwright's bundled Chromium (the pin approved in RETRIEVAL-VALIDATION §5.9) is the only browser built and tested in this milestone. The Clearcote open build and Brave Origin are evaluated after the rest of this PRP is complete. This is permitted by AD-419, which names them as targets subject to licensing, compatibility and validation, and by the gate policy in Section 7.
- R-G23 is assessed on the reference Chromium only. T-454 and T-462 are reported unverified, with the deferral as the reason, and are not passed. They remain v0.1 criteria. (Superseded on 2026-12-14: R-G23 assesses T-454 and T-462 on the alternative browsers, RETRIEVAL-VALIDATION §37 and §38.)
- R04 keeps the browser engine and controller contracts separate (AD-375), with the browser executable chosen by operator configuration, so an alternative can be added without changing the contracts.
- For that later evaluation, the maintainer, acting as operator, accepted Brave Origin's Linux free tier, so the evaluation may launch it with the switch that records that acceptance. This does not change the default: Grenslan never accepts third-party terms unless the operator configures it.

The maintainer amended this PRP on 2026-12-02, after adopting AD-435 (explicit artifact release, Revision 14) from the artifact store review (RETRIEVAL-VALIDATION §10 and §11):

- The R07.1 follow-ups, a work package under R07, implement the `artifact_release` tool (Tool Contract TC-058). It is the one public schema addition in this milestone, made by that approved amendment, and the milestone's maximum becomes 16 implemented public tools.
- Gates R-G11, R-G19 and R-G22 measure it, mapped to T-508 to T-512, and the conformance ledger counts 129 criteria.

The maintainer amended AD-435 on 2026-12-02 (Revision 15): an inline `artifact_get` answer made after its artifact was released, complete or partial, reports the artifact's availability as `released` (Tool Contract TC-058, revision 08). Gate R-G19 measures it, mapped to T-513, and the conformance ledger counts 130 criteria.

The maintainer amended the Provider Contract on 2026-12-02 (Revision 16): an operator may approve a private certificate authority for a browser provider through `browser.private_ca_ref` (PC-036), so a browser can reach an internal HTTPS destination whose certificate a private CA issued. It is an internal-contract amendment and changes no decision. Gate R-G06 measures it, mapped to T-514, and the conformance ledger counts 131 criteria.

The maintainer amended AD-428 on 2026-12-03 (Revision 17): consumer-facing endpoints accept only TLS 1.3 with a hybrid post-quantum key exchange, and outbound connections offer one and may complete classically otherwise. Gates F-G02 and F-G03 measure it, mapped to T-515 to T-517, and the conformance ledger counts 134 criteria. For the client-reference package, its Python clients need Python 3.15 to set the groups themselves, or any interpreter built against OpenSSL 3.5, whose defaults offer X25519MLKEM768, because the endpoint requires hybrid key exchange (AD-428, Revision 17).

The maintainer amended the Provider Contract on 2026-12-03 (Revision 18): an operator may set `search.contact_url` for the bundled SearXNG, which passes it to engines that use SearXNG's own User-Agent, including those that require a contact value, and every configured bundled engine that the instance did not load is reported as unavailable by name and reason (PC-013). It is an internal-contract amendment and changes no decision. Gate F-G06 measures it, mapped to T-518 and T-519, and the conformance ledger counts 136 criteria.

The maintainer amended the Provider Contract on 2026-12-04 (Revision 19): a provider issue may name the requested outputs it explains, and each requested `browser_observe` output that is not delivered is no longer reported twice by the core and a provider; its explanation is, in order of preference, the core's own staging refusal, then the provider's attributed issue, then the core's own report that the output was not produced (PC-058). It is an internal-contract amendment; the public issue shape is unchanged and no decision changes. Gate R-G06 measures it, mapped to T-520, and the conformance ledger counts 137 criteria.

The maintainer adopted AD-436 on 2026-12-07 (Revision 20), the bot-detection challenge policy, with Tool Contract revision 11 (TC-062, `web_open` routing and the `browser_render` permission; TC-063, challenge handling) and Provider Contract revision 10 (PC-021, PC-028). Whether Grenslan proceeds through a bot-detection challenge is now a deployment choice made by three narrowing layers (operator setting, `browser_challenge` permission, per-request opt-in), with `refuse` as the default. This narrows the 2026-11-28 decision on browser identity and access restrictions above for bot-detection challenges only: under `refuse`, or with any layer missing, a challenge is still reported `access_restricted` with no switch of browser, provider or profile; under `allow_passive` a browser render may wait for a check to clear itself. Puzzles are never solved, and logins, paywalls, explicit denials and operator network restrictions are never circumvented. R08 implements it, gate R-G03 measures it, mapped to T-521 and T-522, and the conformance ledger counts 139 criteria.

The maintainer approved Revision 21 on 2026-12-08, with Tool Contract revision 12 (TC-062 and TC-063 amended) and Provider Contract revision 11 (PC-067), and amended AD-436 so that a challenge wait the deadline ends is a `timeout`. `web_open` maps final HTTP statuses to issues with one core mapping that `browser_navigate` shares, keeps and publishes an HTTP error page with a `partial` item, retries transient statuses on both routes within the instance's retry limit and the deadline, refuses `render: false` with `route: browser`, records the undetermined shadow-root limitation as a condition, and inspects the bodies of refused responses for challenge markers without staging them. R08 implements it, gates R-G03 and R-G04 measure it, mapped to T-397, T-521 (its text amended for the timed-out wait) and T-522 (its text amended for `render: false` with `route: browser` and `shadow_roots_undetermined`); no criterion is added and the conformance ledger still counts 139 criteria.

The maintainer approved Revision 22 on 2026-12-08, with Tool Contract revision 13 and Provider Contract revision 12 (TC-062 and PC-067 amended). A retry on the HTTP route, and a reload on the browser route, is made only when the time left after its pause holds a reserve for the attempt it starts, the longer of 250 ms and the duration of the attempt or navigation it repeats; the backoff is drawn below the room that reserve leaves, and a Retry-After is honored only when it is shorter than that room. When the retries end, the last attempt's result is answered, so a reload whose navigation fails answers that failure. Gate R-G04 measures it, mapped to T-397; no criterion is added and the conformance ledger still counts 139 criteria.

The maintainer approved Revision 23 on 2026-12-09, with Tool Contract revision 14 and Provider Contract revision 13 (TC-062, TC-063 and PC-067 amended). A 429 or 503 response's Retry-After holds its origin for every `web_open` retrieval of the service process, on both routes and across items, calls and applications: a later attempt to that origin waits for the hold when the wait leaves the retry reserve, and otherwise answers `rate_limited` without sending a request. Holds are kept in memory only, bounded by the new settings `retrieval.max_origin_hold_ms` and `retrieval.max_origin_holds`, and neither created nor obeyed by the browser session tools. Challenge detection reads the body prefix only of a body a browser renders as a page; a browser render is also checked against the challenge headers of the response that loaded it, reported in `BrowserPage.signal_headers`, and a challenge found only there is answered at once as one that did not clear, without a reload. Gates R-G03 and R-G04 measure it, mapped to T-398 and T-521; no criterion is added and the conformance ledger still counts 139 criteria.

The maintainer approved Revision 24 on 2026-12-10, with Tool Contract revision 15 and Provider Contract revision 14 (TC-059, TC-062 and PC-034 amended). A request the browser's write guard refuses that is a beacon, goes to another site than the top-level page's, or goes to a host listed in the browser setting `background_write_hosts` is recorded as the capture condition `background_writes_refused:<n>`, not as an issue, and does not make an action's effect uncertain. docs/guides/BACKGROUND-WRITE-HOSTS.md tells an operator's agent how to maintain the list.

The maintainer approved Revision 25 on 2026-12-10, with Tool Contract revision 16 and Provider Contract revision 15 (TC-020, TC-062 and PC-067 amended). Browser observations and renders read open shadow roots as the page's content and rendered child frames into a `frames` list labeled with each frame's URL; frames whose document did not load are recorded as `frames_not_loaded:<n>`, and only what could not be read is reported as an issue. T-394 and T-522 are extended.

The maintainer approved Revision 26 on 2026-12-11, with Tool Contract revision 17 and Provider Contract revision 16 (TC-062 Freshness and PC-067 amended). `web_open` keeps a bounded retrieval cache private to each context: `default` reuses a kept answer for `retrieval.reuse_ms` (10 minutes by default) unless its response carried `no-store`, `cache_only` answers without any network or browser activity, `revalidate` checks a kept answer with a conditional request, `fresh_independent` never reads it, and identical `default` requests in flight share one acquisition. The cache indexes published captures and artifacts and holds no copy of their bytes. Sharing kept answers across contexts is not part of this revision.

The maintainer approved Revision 27 on 2026-12-11, with Tool Contract revision 18 and Provider Contract revision 17 (TC-062 Freshness, the browser-capture record and PC-067 amended). `web_open` may share a kept answer between contexts when the operator sets `retrieval.cache_sharing` to `application` (within one application) or `all_applications` (across applications, the operator's authorization under AD-408); the default `owner` keeps each entry private to the context that made it. Only an answer whose response carried no `no-store` or `private`, and no `Set-Cookie` unless it was marked `public`, is shared, as providers report it in the new `private_response` fact. A context answered from another's entry receives the same capture, including a render's `browser` block, its own `source_id`, and its own artifacts over bytes kept once, each expiring with the acquisition's artifacts and charged in full to its application's share. R08 implements it; gate R-G18 measures it under T-399, T-437, T-438 and T-446. No decision or acceptance criterion is added or changed.

The maintainer approved Revision 28 on 2026-12-11, with Tool Contract revision 19 and Provider Contract revision 18 (TC-018, TC-062 and TC-063 amended). `web_traverse` follows only next-page and content links, never navigation, sponsored links or other clutter; lists the documents its pages link to without fetching them; adopts the challenge handling of `web_open` for each page; returns each page's text from a budget shared evenly among the pages; does not count the caller's own bounds as a shortfall; and applies robots.txt only when the operator sets `retrieval.robots` to `respect`. R08 implements it; gate R-G16 measures it under T-396 and T-444. No decision or acceptance criterion is added or changed.

The maintainer approved Revision 29 on 2026-12-12, with Tool Contract revision 20 (TC-013, TC-062 and TC-063 amended). `web_search` with `retrieve` reads up to `max_sources` pages from its returned results in order, trying the next result when one is not readable, up to twice `max_sources` attempts; each retrieved item names its discovery result; direct pages' text is read without running them, as traversal reads it. R08 implements it; gate R-G17 measures it under T-411, T-463, T-485 and T-486. No decision or acceptance criterion is added or changed.

The maintainer approved Revision 30 on 2026-12-12, with Tool Contract revision 21 (TC-013, TC-018 and TC-062 amended). A caller that cannot fetch artifacts is refused with `access_restricted` before `web_open`, `web_traverse` or `web_search` retrieval acquires any page, and `web_search.retrieve` is `disabled` for it; a search result passed over for too little text says so. Gates R-G04, R-G16 and R-G17 measure it. No decision or acceptance criterion is added or changed.

The maintainer approved Revision 31 on 2026-12-13, which adds AD-437 with T-523: the Playwright client runs inside each confined browser worker, and the service exchanges only bounded messages with it. It is implemented with the retrieval work before R09.

The maintainer approved Revision 32 on 2026-12-14, with Provider Contract revision 19 (PC-026 and PC-028 amended) and T-524: a browser profile may carry an engine-level persona, such as Clearcote's, on a browser whose operator declares persona support, and an operator may select an installed alternative browser executable pinned by SHA-256. It belongs to R01.4 and gate R-G23.

The maintainer approved Revision 33 on 2026-12-14, with Provider Contract revision 20 (PC-026 amended): the executable pin's check precedes a launch that starts the executable by its path, so the installation must not be writable by the service; and an operator may declare with `interact: false` that an executable cannot act on pages. Clearcote's open build is configured that way, because its pages cannot be acted on through the controller (RETRIEVAL-VALIDATION §38), and T-454 stays partial.

The text below is the proposal as reviewed.

This PRP was proposed for maintainer review. The supplied handoff reports 20/20 foundation gates passed and the supplied acceptance ledger establishes the 12 verified / 58 partial / 50 unverified baseline. The raw gate evidence and checkout have not been independently inspected or rerun here. Maintainer foundation acceptance, technical preflight and the platform-risk decision in Section 2.1 remain prerequisites. Recommended sequencing refinement: minimum artifact delivery for retrieval outputs is implemented here; full progressive extraction and storage/lifecycle remain later milestones as described in Section 3. This proposal changes no adopted AD/TC/PC decision, schema or T acceptance criterion. No source repository modification or runtime test claim is made by drafting it.

The maintainer placed the open PRP-002 follow-ups on 2026-12-05, when reviewing the draft PRP-003 to PRP-006:

- The alternative browser evaluation (R01 part 4) stays in this milestone, after the rest of this PRP, as decided on 2026-11-29. PRP-006 consumes its recorded results and does not repeat it.
- Running the Playwright client inside the confined browser worker, so page data never reaches the service process (RETRIEVAL-VALIDATION §15.3), is a work package of this milestone. It needs its own design and approval, and is completed before R10.
- The leaked bundled-SearXNG processes after test runs, and the confinement process that ignores SIGTERM once orphaned, are fixed under R09 (controlled shutdown and worker cleanup, R-G22).
