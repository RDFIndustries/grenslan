# Grenslan v0.1: Provider Contract

| Attribute | Value |
|---|---|
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Architecture baseline | v0.1, Revision 42, Checkpoint 041 |
| Public Tool Contract | Revision 26, TC-001 through TC-064 accepted |
| Public wire contract | 1.0 |
| Provider Contract revision | 28 |
| Review round | PC-5 |
| Status | Adopted: PC-001 through PC-067 |
| Date | 2026-12-19 (Pacific) |

This is the adopted internal Provider Contract. It is an internal implementation contract, not a competing public API or replacement for the adopted architecture, decision register or Tool Contract. PC identifiers do not consume architecture decision IDs. The adopted Master PRP gates service implementation on finalized Tool and Provider Contracts, approved PRP-001 and resolved foundation-affecting implementation choices. Examples in PC-001 through PC-054 express accepted direction. Exact interface declarations in PROVIDER_INTERFACES.py, provider configuration in PROVIDER_CONFIG_SCHEMA.json and PC-5 semantic rules are normative. No service conformance is claimed.

## PC-001: Lightweight capability-specific provider interfaces

**Status:** Accepted. **Authority:** AD-367, AD-418–422.

Use six versioned, capability-specific typed Python interfaces: SearchProvider, RetrievalProvider, BrowserProvider, ContentProcessor, OCRProvider and IntelligenceProvider. Use lightweight structural typing through Python Protocol where appropriate rather than a complex common inheritance hierarchy. A provider is not an agent, orchestration runtime or mandatory independently deployed service. Providers may communicate across isolated process boundaries as necessary. Keep browser controller and engine separable.

Common interface direction: describe() returns implementation identity and capabilities; initialize() initializes configured resources; health() reports bounded operational state; shutdown() releases resources safely. Each family defines its own execution methods. Exact types, method signatures and lifecycle details are reconciled in PC-5.

Illustrative interface:

```python
class SearchProvider(Protocol):
    async def search(
        self,
        request: SearchRequest,
        context: ProviderExecutionContext,
    ) -> SearchResult: ...
```

## PC-002: Separate implementation and configured provider identity

**Status:** Accepted. **Authority:** AD-370, AD-416, AD-418–419, AD-422.

Distinguish provider family/interface, implementation identity and operator-configured instance identity. For example SearchProvider, SearXNGProvider, searxng_local or searxng_enterprise. Multiple independently configured instances may use the same installed implementation with distinct endpoints, credentials, limits and authorization. Optional intelligence may configure several model endpoints without requiring a new adapter for each model.

## PC-003: Provider capability declarations

**Status:** Accepted. **Authority:** AD-368, AD-370–371, AD-416, AD-418, AD-429, TC-042–043.

Declare supported capabilities, categories, formats and constraints appropriate to the family. Distinguish technically supported, operator-configured, operational and consumer-authorized capabilities. The core determines effective public capability reporting; a provider declaration does not grant authority. Providers need not implement every operation in their family.

Illustrative declaration:

```json
{
  "provider_id": "searxng_local",
  "family": "search",
  "implementation": "searxng",
  "contract_version": "1.0",
  "status": "enabled",
  "capabilities": ["search.general", "search.news", "search.images"],
  "constraints": ["language", "region"]
}
```

## PC-004: Operator-controlled registration

**Status:** Accepted. **Authority:** AD-404, AD-419, AD-422, AD-425.

Ship approved reference implementations and document how operator-authorized compatible extensions can be developed and installed. Operators may configure approved installed implementations for specialized services, private repositories, government sources and other permitted capabilities. Ordinary research consumers cannot install packages, load arbitrary modules, download executable plugins, activate unapproved providers, modify endpoints/credentials or alter network policy. Configuration is not an arbitrary execution mechanism. A distributed marketplace or plugin framework is unnecessary.

## PC-005: Minimal scoped provider execution context

**Status:** Accepted. **Authority:** AD-396–405, AD-412, AD-421.

Provide only necessary authorized invocation context: request ID, applicable operation ID, effective deadline, scoped authorized resources, effective limits, cooperative cancellation, destination scope, approved credential reference where necessary, and disclosure scope. The core retains complete authenticated consumer context. Do not automatically pass application credentials, unrelated identities, conversation history, other users' data, database credentials, administrative privileges or unrestricted access. Restriction descriptions are not themselves enforcement; implement actual network, filesystem, resource and process controls. Exact context transport and typed resource access are reconciled in PC-5.

## PC-006: Deterministic provider selection and routing

**Status:** Accepted. **Authority:** AD-374, AD-416, AD-420–422, AD-429.

The service core determines eligible providers using requested capability, detected resource format, installed and configured implementations, consumer authorization, operational state, destination and disclosure constraints, remaining budget and explicit authorized provider preferences. Use operator-configured priorities rather than AI-driven selection. Provider preferences are requests, not authority. Selection should be attributable and explainable.

## PC-007: Authorization-preserving fallback

**Status:** Accepted. **Authority:** AD-378–379, AD-398–405, AD-412, AD-420–421.

Fallback only to authorized configured compatible alternatives, retaining original scope, independent-observation requirements, budgets and disclosure restrictions. Attribute the provider actually producing each result. Examples: alternative discovery when available, compatible HTML or PDF extractor, native to layout/OCR when appropriate, original artifact fallback, deterministic outputs when optional inference unavailable. Do not bypass destination/access restrictions or revoked credentials. Do not silently replace a failed browser session with another session state. Preserve distinct partial results and report failures. Retrieval and browser instances of one route fall back as TC-062 Provider fallback states: only on a provider's own failure (`provider_unavailable`, or an `internal_error` it reports), never on an answer from the source, never to reach a destination the first instance's scope refuses, under the item's one budget, and for the browser only while a session is created; the core names the producing instance in the capture (amended by the maintainer, 2026-12-19, Provider Contract revision 22).

## PC-008: Provider-independent result normalization

**Status:** Accepted. **Authority:** AD-390–394, AD-418, AD-421, AD-428–430.

Providers return typed capability-specific internal results with available source metadata, original ranking, processing methods, actual observed content and limitations. The core owns public response envelopes, source/capture identity, artifact publication, citations, access enforcement, public error normalization and request/operation attribution. Providers cannot independently publish consumer-accessible references or grant access. Raw upstream objects are not the public Tool Contract.

## PC-009: Capability-appropriate execution isolation

**Status:** Accepted. **Authority:** AD-399–403, AD-410–414, AD-421, AD-423.

Use bounded asynchronous I/O for search and direct HTTP; isolated processes for browser execution and restricted workers for untrusted parsing, image processing and OCR; authorized scoped endpoint communication for optional inference. CPU-heavy work must not indefinitely starve lightweight research. Worker reuse requires clean scoped state and safe isolation. Enforce resource, process, network and filesystem boundaries, including for work within the same primary container. No external scheduler, broker or distributed workflow engine is required. Exact enforcement mechanisms require security and implementation validation.

## PC-010: Lifecycle and health reporting

**Status:** Accepted. **Authority:** AD-410–416, AD-418, AD-423.

Use bounded internal provider states: uninitialized, initializing, ready, degraded, unavailable, disabled, stopping and stopped. Translate them to the public capability vocabulary (enabled, disabled, unavailable, unsupported) according to requested capability and authorization. Optional provider unavailability must not unnecessarily prevent core startup or unrelated research. Initialization and shutdown obey applicable budgets, cancellation and resource cleanup. A provider MAY declare a start-up allowance (`StartupBounded.startup_timeout_seconds` in PROVIDER_INTERFACES.py) derived from its operator configuration, such as the time a process it starts may take to answer; the core then bounds `initialize()` by the longer of the instance's deadline and that allowance. Health checks, shutdown and requests keep the instance's deadline. An initialization that overruns its bound leaves the instance `unavailable` with a `timeout` issue (amended by the maintainer, 2026-12-20, Provider Contract revision 24).

While the service runs, the core asks each serving instance for its health and initializes each `unavailable` instance again at the operator-configured interval `health.check_interval_ms` (60 s unless set; 0 turns these checks off), each call within its bound and at most one lifecycle call for an instance at a time. An instance that stopped serving is asked for its health once more before it is initialized again, so that a momentary failure does not restart its backend. The wait between initializations of one instance doubles after each failure, from the interval up to `health.max_retry_interval_ms`, and starts over once the instance serves; the core does not give up. `initialize()` MAY therefore be called more than once on an instance: a provider SHALL release or reuse whatever an earlier call left (processes, temporary directories, connections), and a failed call SHALL leave nothing running. `shutdown()` remains final: an instance is never initialized after it. The core ends these checks, and any call they are making, before it shuts providers down (amended by the maintainer, 2026-12-23, Provider Contract revision 25).

## PC-011: Dependency, licensing and distribution controls

**Status:** Accepted. **Authority:** AD-404, AD-419, AD-422–427.

For distributed implementations, record pinned dependency versions, licenses, applicable third-party binaries and model weights, integrity information, platform compatibility, redistribution obligations and known limitations. Include accessible applicable license notices and documentation within the container and repository documentation/README references. Validate alternative browser compatibility, sandboxing, security and licensing before enabling/distributing. Actual versions and dependency selection remain subject to validation. No unapproved executable replacement, mandatory hosted inference, proprietary browser licensing or runtime downloads are introduced.

## PC-012: Normalized search execution interface

**Status:** Accepted. **Authority:** AD-370–371, AD-390, AD-418, TC-010–015.

SearchProvider.search(request: SearchRequest, context: ProviderExecutionContext) is an asynchronous typed operation returning SearchResult. Request carries applicable query, category, language, region, date range, inclusion/exclusion domains, file types, safe-search preference, result limit and provider continuation state under effective context limits. Return available URLs, titles, snippets, provider order, publication date, author/organization, content type, identifiers, image and licensing metadata, attribution, continuation and limitations. Normalize available facts; missing metadata stays unknown. Provider-specific authentication/query translation stays internal and material transformations are attributable. Exact types are finalized in PC-5.

## PC-013: SearXNG reference and external integration

**Status:** Accepted. **Authority:** AD-370, AD-419, AD-423, AD-425.

Use SearXNG as the primary general discovery provider. Bundle a separately supervised internal SearXNG process with protected endpoint in the primary container; do not incorporate its source into Grenslan modules. Support an operator-authorized existing external instance as an alternative. Neither external consumers nor untrusted browser/document workers may access the internal endpoint. Preserve both configured Grenslan provider identity and available upstream engine attribution. Upstream engines and disclosure settings are operator-controlled. No separate mandatory search container or central hosted service.

For the bundled deployment, an operator MAY set `search.contact_url`, a value of the operator's choosing. Grenslan passes it unchanged to the bundled SearXNG, which places it in the User-Agent of requests from engines that use SearXNG's own User-Agent, including those that require a contact value, such as the Wikipedia, Wikidata and OpenStreetMap engines. Grenslan does not require the value to identify anyone or to be reachable, never supplies a default or derived value, and sends no contact value without the setting. The setting is rejected for an external deployment, whose engine settings belong to that instance's operator.

Every upstream engine configured for the bundled deployment SHALL be confirmed as loaded by the instance before the provider reports it available. A configured engine that the instance did not load, for example because it requires `search.contact_url` and none is set, SHALL be reported as unavailable, naming the engine and the reason, in the provider's capabilities and in the issues of every search that would have used it. It is never silently omitted. If no configured engine loads, the provider is unavailable.

## PC-014: Required specialized discovery adapters

**Status:** Accepted. **Authority:** AD-419, AD-422.

Implement arXiv (scientific/technical preprints), Crossref (publication/DOI), PubMed (medical/biological), OpenAlex (scholarly) and GitHub (software/technical) adapters for v0.1 through SearchProvider. Each is independently configurable and disableable. Validate actual API versions, credentials, pagination, supported constraints and rate limits during implementation. No mandatory credentials for every provider as a startup prerequisite.

## PC-015: Operator-authorized custom discovery

**Status:** Accepted. **Authority:** AD-404, AD-419, AD-422, AD-425.

Support deployment-specific government API, private repository and optional commercial discovery providers through documented SearchProvider integrations. No fixed government endpoint or mandatory repository/commercial service. An authorized operator installs/approves the adapter, configures scoped endpoint and credential reference, and enables it under applicable disclosure rules. No runtime arbitrary executable installation or public contract changes required.

## PC-016: Category and constraint disposition

**Status:** Accepted. **Authority:** AD-371, AD-429, TC-010–011.

Preserve all 14 adopted public discovery categories: general, news, images, video, academic, software, patents, government, documents, technical, local, enterprise, products and maps. Individual providers declare their supported categories and constraints. Report provider_applied, locally_applied, partially_applied and unsupported per requested constraint. No unreported substitution of category or ignored filter. Bounded local filtering of returned metadata is not a comprehensive provider search.

## PC-017: Deterministic ranking and aggregation

**Status:** Accepted. **Authority:** AD-372–373, TC-012–013.

Default to original provider order for one provider and transparent deterministic relevance aggregation for multiple providers. Evaluate reciprocal rank fusion (RRF) as the initial candidate, not a pinned algorithm or parameter choice. Preserve original rank, provider attribution and explicit consumer ranking/filter preferences. No embedding, LLM, generalized source-trust, ideological or political ranking. Ranking is not factual reliability.

## PC-018: Conservative duplicate handling

**Status:** Accepted. **Authority:** AD-373, AD-391, TC-012.

Conservatively normalize URLs without discarding query parameters that may alter content. Preserve original source/provenance and distinguish duplicate URL, redirect relationship, identical bytes, possible syndication and related content where detectable. Aggregate attribution without claiming independent corroboration. Different observations remain distinguishable even where byte storage can be deduplicated.

## PC-019: Direct HTTP retrieval interface

**Status:** Accepted. **Authority:** AD-374, AD-378–380, AD-390, AD-418–419.

HTTPX is the reference RetrievalProvider implementation. Asynchronous retrieve(request: RetrievalRequest, context: ProviderExecutionContext) returns RetrievalResult. Request carries authorized URL, freshness, applicable scoped credential reference/request profile, deadline and effective download limit. Result returns available requested/final URL, redirect history, HTTP status, capture time, reported media type, safe response metadata, bytes or scoped staged handle, retrieval conditions, completion state and limitations. No arbitrary credentials or network overrides. Suppress sensitive headers, tokens and cookies from public results. Exact signatures/types in PC-5.

An operator MAY approve private certificate authorities for a direct HTTP retrieval instance through `adapter_settings.private_ca_ref`, a protected deployment reference resolved like `endpoint.private_ca_ref`. Its certificates are trusted for that instance's connections in addition to the public roots, which they do not replace, since the instance may also reach public destinations. A reference that cannot be read, or that holds no CA certificate, fails configuration. Certificate validation is never disabled, and the setting grants no network destination: the network scope still decides where the instance may connect. Trust belongs to the instance: a fallback to another instance of the route uses that instance's own trust.

## PC-020: Separation of retrieval and processing

**Status:** Accepted. **Authority:** AD-380–381, AD-391–395, AD-420, TC-023–034.

Acquisition obtains original bytes; actual format detection and content processing are separate. The core hashes and validates retained bytes before publishing authorized references. Preserve authorized original artifact when parser/processor fails or is unavailable, with available metadata, limitations and partial results. Never present a discovery snippet as acquired evidence or a truncated download as complete.

## PC-021: Automatic and explicit retrieval routes

**Status:** Accepted (amended by the maintainer, 2026-12-07, Revision 20). **Authority:** AD-374, AD-377–378, AD-436, TC-016, TC-062–063.

Use the least resource-intensive authorized route satisfying the request. Auto prefers direct HTTP for static HTML, documents, images and structured data, and escalates to a browser only under the published auto rule of TC-062 and only for a caller permitted browser rendering. Respect explicitly requested authorized HTTP/browser routes and explicit browser interaction/screenshots. Report the actual route, the reason for any escalation and limitations. Do not escalate to bypass access controls: an HTTP result with any issue, including an access restriction, an authorization or credential requirement, a TLS failure or a rate limit, never escalates, except by the challenge escalation of TC-062: a 2xx, 403 or 503 response carrying a detected challenge marker, when the challenge policy permits proceeding and browser rendering and the request's budget allow it. A bot-detection challenge is handled only as the deployment's challenge policy permits (AD-436, TC-063).

## PC-022: Destination, credential and disclosure enforcement

**Status:** Accepted. **Authority:** AD-398–405, AD-421, AD-428.

Enforce destination policy independently of content and provider selection: scheme, hostname, resolved IP, actual connection target, redirects, DNS changes, scoped credentials and disclosure controls. Default to denying unintended host/private/management access. An approved initial URL does not authorize an unapproved redirect. Authorized outbound HTTP-only sources are permitted under policy, without relaxing consumer HTTPS-only ingress or TLS validation for HTTPS destinations.

## PC-023: Shared limits, bounded retries and failure classification

**Status:** Accepted. **Authority:** AD-378, AD-410–413.

Enforce provider rate limits across concurrent requests, honor applicable Retry-After, bound retries by deadline, cancellation and enclosing budget, and retry only appropriate operations. PC-067 states which retrieval statuses are retried and how. Fallback cannot circumvent provider limits or access restrictions. Distinguish successful empty results, provider unavailability, rate limits, access restrictions, policy denials, resource limits, interrupted network/retrieval and extraction failures. Preserve authorized partial outcomes and attribution.

## PC-024: Freshness and independent observations

**Status:** Accepted. **Authority:** AD-379, AD-391, AD-408–409, AD-413, TC-015, TC-039.

Preserve default, cache_only, revalidate and fresh_independent policies. Respect cache eligibility and authorization. Distinguish actual observation time from cached access time. Revalidation of unchanged content is not a new download of original bytes. Independent execution bypasses incompatible retained/coalesced observations. Never silently replace a requested retained capture or represent one observation as multiple independent observations.

## PC-025: Browser controller and engine separation

**Status:** Accepted. **Authority:** AD-374–375, AD-418–419.

Keep the browser controller and engine contracts separate. Playwright is the reference controller. The common BrowserProvider adapts controller and compatible engine without duplicating service session management, research tools or authorization. The core owns public resource identities and policy.

## PC-026: Reference and alternative browser implementations

**Status:** Accepted (amended by the maintainer, 2026-12-14, Revisions 32 and 33). **Authority:** AD-375, AD-419, AD-422, AD-424.

Chromium is the reference engine; Clearcote Open and Brave Origin are alternative integration targets subject to compatibility, licensing, redistribution, platform and security validation. Firefox is outside initial scope. Chromium must remain independent of alternatives. Do not automatically select a licensed Clearcote edition or require a proprietary licensing service. Report unavailable platform-specific capabilities. An operator selects an installed alternative executable for the reference browser implementation through its `adapter_settings` (`executable_path`, `executable_sha256`, `personas` and `interact`). The executable's SHA-256 is checked against the pin when the instance is created and before each launch; the launch then starts the executable by its path, so its installation SHALL NOT be writable by the service, and only the executable is pinned. While the check fails, the instance is unavailable and no launch starts. `interact: false` declares that the executable cannot act on pages: the instance then does not declare `browser.interact`, and the core refuses interaction in its sessions as unsupported. Every other launch option, sandbox check and network rule is unchanged.

## PC-027: Common typed BrowserProvider interface

**Status:** Accepted. **Authority:** AD-374–376, AD-418, TC-019–022, TC-053.

Support create_session, navigate, observe, interact, screenshot and close_session through bounded asynchronous internal Python methods and internal browser-based retrieval. Public explicit browser tools remain synchronous; independent sessions may run concurrently. The core owns authorization, public handles, resource and artifact publication. Exact typed signatures and lifecycle in PC-5.

## PC-028: Session-consistent browser identity profiles

**Status:** Accepted (amended by the maintainer, 2026-12-07, Revision 20, 2026-12-14, Revision 32, 2026-12-23, Revision 39, and 2026-12-24, Revision 41). **Authority:** AD-375, AD-399–401, AD-436, TC-019.

Use operator-defined, internally consistent, validated profiles including applicable engine, user agent, viewport and screen, device scale factor, language, locale, time zone and supported device characteristics. Default or specifically requested authorized profile; optionally select randomly from an operator-approved set of compatible profiles once at creation. Preserve the chosen profile for the session lifetime; no independent per-request randomization. Identity settings confer no authority and cannot override access restrictions or network rules. Whether a browser proceeds through a bot-detection challenge is decided by the deployment's challenge policy (AD-436, TC-063), not by identity settings, and a profile is never changed to get past a challenge. Unsupported settings are reported, not fabricated.

A profile MAY carry a persona: an engine-level identity, a seed and a platform (`windows`, `macos` or `linux`, default `linux`), that the engine applies at launch. A persona is used only on a browser instance whose operator declares persona support; each session of a persona profile launches the engine with that persona, and the profile's `locale` and `timezone` are applied by the engine. A persona profile sets no user agent, screen, device scale factor or hardware concurrency, which the persona decides. A persona profile passes when a page and a dedicated worker report the same identity, naming the claimed platform, the engine's major version, the profile's language and time zone, and no headless brand; the engine's patch version need not appear.

A profile without a persona has an `identity`, `desktop` unless the operator sets `engine`. A `desktop` profile presents the engine as a desktop Chrome of the engine's own major version on Linux x86-64: the user agent, the client hints (the engine's own brand list with its headless product named Google Chrome, and the engine's own platform values) and `navigator.webdriver` as a browser nobody automates reports it, in every page, frame and dedicated worker of the session and in the headers the browser sends. It claims no other platform, version or device; those need a persona. It sets no user agent of its own. An `engine` profile leaves the engine as it is, automation markers included, and keeps the rules for a Linux user agent at the engine's version. A `desktop` profile passes the start-up probe when a page and a dedicated worker report that identity with the profile's language and time zone and the page's request carried it; otherwise it is refused. Traits the engine does not let a profile set, such as how pages are drawn, are not changed and are reported as a limitation.

A profile MAY set `hardware_concurrency`, the number of processors its browser runs on. The limit is applied to the browser's processes, so the page and its workers report what is true of them; a host with fewer processors reports what it has. A `desktop` profile that sets none is limited to eight, so that it does not disclose the host's processor count, and one that sets no `screen` reports a screen of 1920 by 1080 when its viewport fits within one, since a desktop window is rarely as large as its screen. An `engine` profile that sets neither keeps the engine's own. A `desktop` profile whose page or worker reports more processors than its limit is refused by the start-up probe. The reference image installs the fonts pages are ordinarily drawn with, including fonts with the metrics of Arial, Times New Roman and Courier New, a color emoji font and, unless built without them, Chinese, Japanese and Korean fonts.

## PC-029: Transient and explicit browser sessions

**Status:** Accepted. **Authority:** AD-374, AD-376, AD-399, TC-016, TC-019.

Transient sessions support single authorized browser retrieval/rendering and close after capture; explicit sessions retain scoped session-local state across multiple authorized tool operations until closed, expired or revoked. No persistent profile requirement or dependence on MCP transport sessions. Retained authorized artifacts have independent lifetimes.

## PC-030: Browser isolation and private state

**Status:** Accepted. **Authority:** AD-396–405, AD-421, TC-019, TC-053.

Isolate browser cookies, authentication, storage, history, downloads, files, open pages and element handles by authorized context. Identically named agents in unrelated contexts cannot share state. Reuse engine processes only if isolation permits and prior state cannot leak. Browser contexts alone are insufficient for mutually untrusted environments; use appropriate process/OS boundaries and keep browser protections enabled.

## PC-031: Page state and element validation

**Status:** Accepted. **Authority:** AD-376, AD-397, TC-020–021, TC-053.

Identify observations by browser_session_id and page_state_id. Bind element handles to the specific session and relevant page state; reject stale or mismatched handles, never silently remap to another element. Serialize or explicitly reject conflicting concurrent actions within a session.

## PC-032: Bounded rendering completion

**Status:** Accepted. **Authority:** AD-377–378, AD-412, TC-016, TC-019.

Support dom_ready, load and approved selector readiness conditions under effective request deadlines. Continuous background activity cannot block indefinitely. Explicitly report incomplete rendering and return available authorized observations and limitations. Do not claim completeness solely because an event fired.

## PC-033: Structured browser observations

**Status:** Accepted. **Authority:** AD-376, AD-390–392, TC-020.

Return available title, current URL, rendered text, headings, links, accessibility-oriented elements, interaction handles, selected DOM representations, screenshot references, capture time, completion and limitations. Bounded output enables clients without visual model capability. Separate observation metadata and original/derived representations.

## PC-034: Typed interactions and authorization of effects

**Status:** Accepted. **Authority:** AD-376, AD-396–405, AD-412, TC-021.

Support typed scroll, click, fill, select and press actions. No arbitrary consumer-supplied script. Authorize the actual effect and data disclosure, not action name or HTTP method alone. Ordinary research may scroll, expand or perform authorized searches; authentication, purchase, publication, messaging, upload and other external state changes require distinct authority. When effect cannot reasonably be established within granted authorization, deny or request expanded authorization.

Write guard and logins (TC-059). The core classifies each action before any effect from the facts the controller recorded for the element at observation (tag, input type, autocomplete, name and ID, link target, frame origin, expanded state, whether it submits, the method and action URL of the submission the element makes, and its form's kinds of fields, number of password fields, new-password and username fields, and the controller's key for the form element; a submit button's own `formmethod` and `formaction` override its form's, and any other element of the form follows the form's first submit button), and passes the class to the controller as `InteractionRequest.authorized_effect_handle`: `read`, `navigate`, `submit` with the allowed method and action URL, `authenticate` with the login form's method and action URL and the login's origin, or `other`. A denied action never reaches the provider. The controller re-reads the element's facts before acting and answers `stale_handle` when they differ; it acts with trusted input events and never runs code in the page's own world. Every browser context, including transient rendered-retrieval contexts, blocks service workers, closes shared workers before their script runs and records each as a refusal with method `SHAREDWORKER`, refuses WebSocket, WebTransport and other uninspectable connections, and refuses every request whose method is not GET, HEAD or OPTIONS except within the running action's allowance (for `submit` and `authenticate`, one request with the allowed method to the allowed action URL; the allowance ends when the action's main frame commits a new document); refusals are kept, bounded, as method and origin only, and reported with the next result. A refusal that is a background write as TC-059 defines it (a beacon, a request to a host that is not the same site as the top-level page's host, or a request to a host in the browser settings' optional `background_write_hosts`, an operator list of exact lower-case DNS host names applied when the provider starts; during a `submit` or `authenticate` action, a beacon only) is not reported as an issue: the controller reports how many it refused since the previous result in `BrowserPage.background_writes_refused`, exactly, beyond the bound on kept refusals, and the core records that count as the condition `background_writes_refused:<n>` on each capture of the answer. For `fill_login`, the core supplies the login's value in `InteractionRequest.secret_value`, which is never part of the effect handle, never logged and never returned; the controller types it only when the page's main-frame origin and the element's frame origin both equal the handle's login origin and the element still holds focus immediately before the text is sent. While a login typed into the page is on it, the controller captures no DOM or screenshot and reports no value of an input or `textarea`. The controller assigns each form element a key in a world the page cannot reach, kept for the page state, so the core can tell which form a login was typed into; a new page state forgets what was typed. `effect` is `observed` when the page changed and nothing was refused except background writes, `none` when nothing changed, and `uncertain` otherwise; `irreversible` is false, because no irreversible effect is allowed. An action that leaves no valid page state is reported `interrupted` with an issue stating that its effect is uncertain; one that leads to a page that cannot be loaded is reported `failed` with `network_error` and keeps the session. Before a link is clicked, the core checks its destination against the session's network scope and answers `access_restricted` without reaching the provider. The service never retries an action.

## PC-035: Browser screenshots and acquired artifacts

**Status:** Accepted. **Authority:** AD-376, AD-387, AD-391–395, AD-420, TC-022.

Support viewport, bounded full page, region and element screenshots. Retain authorized capture with applicable session/page-state, time and source attribution. Cropping, OCR and visual interpretation use processing providers. Browser downloads enter the same staged, bounded validation/hash/format and artifact publication pipeline as direct retrieval. `BrowserPage.downloads` carries the action's completed downloads, each staged through `DownloadAccess.stage_download` (which `ProviderExecutionContext.resources` may implement); `BrowserDownload.complete` is always true for a returned download, because an incomplete or over-limit one is discarded and reported as an issue. `BrowserDownload.generated_by_page` is true for a `blob:` or `data:` download, whose requested and final URLs are the generating page's main-frame URL, and `filename` is the suggested name, cleaned. The browser provider's settings accept optional `max_downloads_per_action` and `max_action_bytes`. The Tool Contract states the public behavior (TC-060). Closing a session does not automatically destroy separately retained authorized artifacts.

## PC-036: Independent browser network enforcement

**Status:** Accepted. **Authority:** AD-398–403, AD-421, AD-423.

Apply destination and disclosure policy to initial navigation, redirects, embedded subresources, script traffic, frames, websockets, downloads, DNS and actual connection targets. Browser interception alone is insufficient. Underlying independent enforcement must prevent unauthorized host/private/management access and inherited privileges to internal search/inference endpoints. Fail closed if required isolation is unavailable; no browser sandbox bypass.

An operator MAY approve private certificate authorities for a browser provider through `browser.private_ca_ref`, a protected deployment reference resolved like `endpoint.private_ca_ref`. Its certificates are trusted by that provider's browser workers in addition to the browser's built-in public roots. They do not replace those roots, since the browser also reaches public destinations. A reference that cannot be read, or that holds no CA certificate, fails configuration. Certificate validation is never disabled, and the setting grants no network destination: the network scope still decides where the browser may connect.

## PC-037: Browser resource limits and lifecycle

**Status:** Accepted. **Authority:** AD-399, AD-405, AD-410–414, TC-053.

Configure concurrent sessions, per-application limits, lifetimes, navigation time, CPU, memory, page counts, download/screenshot size, temporary storage and interaction bounds. Release resources on transient completion, closure, expiry, revocation, cancellation or failure as applicable. Crash/interruption or unavailable state is explicit; do not silently recreate an active session and claim it retains state.

## PC-038: Browser compatibility, failures and fallback

**Status:** Accepted. **Authority:** AD-378, AD-419–422, AD-424.

Allow authorized configured fallback at session creation only where requested selection and policy permit, as TC-062 Provider fallback states; explicit unavailable engine reports unavailability. Do not replace crashed active session state. Disable implementations failing applicable licensing or security validation; disclose platform limits. Respect source access restrictions. Acceptance testing maps static and JS retrieval, profile consistency, isolation, stale handles, observations, limits, expiry, network enforcement, compatible engines and failure cleanup to existing T-criteria; no test claimed passed.

## PC-039: Capability-specific ContentProcessor

**Status:** Accepted. **Authority:** AD-380–389, AD-418, TC-026–032.

Declare format-specific supported operations rather than requiring every implementation to perform all operations. Support inspect, read, find, extract_tables, render, extract_media and transform at the capability-family level. The core selects bounded compatible combinations. Exact typed capability interfaces and signatures in PC-5.

## PC-040: Minimum format-specific capabilities

**Status:** Accepted. **Authority:** AD-381–388, AD-419, TC-026–034.

The following are minimum v0.1 service capabilities across approved processors, not obligations of every processor. All formats support acquisition/authorized original delivery and available metadata; unsupported sub-capabilities are explicit. Selective access, bounded inspection and fidelity apply where relevant.

| Format | Minimum processing |
|---|---|
| HTML/XHTML | Text, headings, links, lists, tables, code, metadata |
| Plain text | Inspect, read, literal find, bounded ranges |
| Markdown | Text, headings, sections, links, code, structure |
| JSON | Safe parse, inspect hierarchy, selected path access |
| XML | Restricted parse, inspect hierarchy, selected path access |
| CSV/TSV | Columns, records, tables, record ranges |
| PDF | Page inspection, native/layout-aware text, tables, render pages/regions, scan OCR |
| DOCX | Paragraphs, headings, sections, tables, images, hyperlinks, metadata |
| XLSX | Sheets/ranges/cells, types/formulas/cached values, merges, tables, metadata |
| PPTX | Slides, text, object relationships, images, tables, metadata |
| PNG/JPEG/WebP | Inspect, transform, region access, OCR |
| TIFF/GIF | Inspect, applicable frame access, transform, OCR |
| SVG | Safe inspect, restricted rendering, region access, OCR of rendered content |

Report optional Office rendering, charts, comments, speaker notes and hidden structures where supported. Audio/video and specialized engineering formats remain optional extensions.

## PC-041: Format detection and deterministic selection

**Status:** Accepted. **Authority:** AD-380, AD-389, AD-420, TC-025.

Select processing by actual signatures and validated structure, requested capability, format, provider, scope and remaining budget. Report mismatches and limitations. No filename-only assumptions. Prefer suitable deterministic extraction; format detection is distinct from acquiring original bytes.

## PC-042: Selective progressive processing

**Status:** Accepted. **Authority:** AD-384–385, AD-412, AD-420, TC-027–028.

Inspect before expensive work; select pages, sections, cells, slides, regions or frames as applicable. Use bounded find, read and continuation under stable capture/representation locators. Avoid full-document expensive processing where selective processing is supported. No mandatory embeddings or generative LLM.

## PC-043: Native, layout-aware and complex PDF processing

**Status:** Accepted. **Authority:** AD-385–386, AD-420, TC-029–030.

Support native text, layout-aware reading order/columns, tables, page/region rendering and scanned-page OCR. Select appropriate methods per page/region and request. pypdf and pypdfium2 are recommended native/render candidates; Docling is an initial layout candidate. Complex processing capability required; a specific third-party model is not. Preserve original PDF and deterministic representations separately from optional model interpretation.

## PC-044: Technical material and table fidelity

**Status:** Accepted (amended by the maintainer, 2026-12-16, Provider Contract revision 21). **Authority:** AD-383, AD-386, TC-029, TC-051.

Preserve table structure, headers, rows/columns, merged cells, units, mathematical notation, symbols, code and source locators as available. Mark uncertain/inferred structures and missing values; never invent cells. Internal table representations map to adopted public schema, which remains authoritative.

A provider marks text whose characters may not be the source's own as uncertain: `Passage.uncertain` and `Match.uncertain` are true for all text recognized by OCR, and for native text whose characters could not be established, such as text from a font with no usable character map or a region whose boundary splits characters. A provider that measures its certainty sets `confidence`, between 0 and 1, and `confidence_method`, naming how it was measured; the two are set together, and confidences from different methods are not comparable.

## PC-045: Office processing

**Status:** Accepted. **Authority:** AD-388–389, TC-026–030.

DOCX preserves headings, sections, paragraphs, tables, images, hyperlinks and metadata. XLSX preserves worksheet/cell addresses, types, formulas, cached results, merges, named tables and metadata; cached formula values are not recalculated values. PPTX preserves slides, text, shapes/object relationships, images, tables and metadata. Report notes, charts, hidden structures, comments and rendering where supported. No macro execution, automatic external references or automatic external formula recalculation.

## PC-046: Deterministic image transformations

**Status:** Accepted. **Authority:** AD-387, AD-391–394, TC-031–032.

Provide format/dimension/metadata inspection, bounded crop/resize/thumbnail/rotate/convert, region and applicable frame access. Each new image is immutable derived content with parent, geometry/orientation and transformation attribution. Preserve original image, including embedded media; separate OCR and visual interpretation.

## PC-047: Replaceable OCRProvider

**Status:** Accepted. **Authority:** AD-369, AD-385, AD-387, AD-418, TC-033.

Use asynchronous recognize(request: OCRRequest, context: ProviderExecutionContext) -> OCRResult. Request identifies authorized image/region/frame, language preferences, bounds and applicable provider selection. Return original-language recognized text, locations, reading order, applicable language, method, provider confidence and limitations. Confidence is provider-specific, not directly comparable. Tesseract is recommended; evaluate compatible alternatives.

## PC-048: Optional IntelligenceProvider

**Status:** Accepted. **Authority:** AD-369, AD-383, AD-385, AD-387, AD-418, AD-422, TC-033.

Use asynchronous interpret(request: IntelligenceRequest, context: ProviderExecutionContext) -> IntelligenceResult for optional vision, document_interpretation, summarization, model-assisted OCR and translation. Preserve source-language text and original/deterministic representations. Reconcile optional model-assisted OCR and translation invocation against exact adopted Tool Schemas in PC-5; no silent expansion of public contract.

## PC-049: Native Ollama and OpenAI-compatible adapters

**Status:** Accepted. **Authority:** AD-369, AD-421–422.

Support native Ollama and OpenAI-compatible adapters for operator-authorized endpoints (e.g. Ollama, vLLM, llama.cpp where compatible) and documented custom integrations. Configure instance endpoint, model, capabilities, credential reference, timeout and concurrency limits. Multiple endpoints optional; inference may be entirely disabled. Local or remote inference requires authorization; no hosted AI service, bundled runtime or model weights required.

## PC-050: CPU baseline and optional acceleration

**Status:** Accepted. **Authority:** AD-369, AD-418–420, AD-424.

CPU-only core, native extraction and basic OCR required. Compatible optional acceleration or external inference may use operator-managed NVIDIA, AMD, Intel or Apple Silicon hardware; Grenslan does not mandate a particular GPU vendor or runtime inside the core container. Validate platform availability and maintain deterministic operation without optional inference.

## PC-051: Intelligence attribution and disclosure

**Status:** Accepted. **Authority:** AD-369, AD-383, AD-390–392, AD-401, AD-421, TC-033.

Attribute optional generated outputs to actual model, provider, material configuration, processing method and source artifact/locator. Distinguish from original bytes, source text, native extraction, conventional OCR and deterministic tables. Only send authorized necessary content to approved destinations under disclosure policy, including local inference. Never turn model output into execution authority.

## PC-052: Untrusted processing and resource safeguards

**Status:** Accepted. **Authority:** AD-389, AD-400–403, AD-412, AD-421.

Restrict filesystem/network access, CPU, memory, deadlines, expansion, pixels, recursion, output, temporary storage and cancellation. Disable macros, automatic external references and active content; harden XML/SVG. Parser inputs cannot grant access to other files or network resources. Release resources safely and report stage-specific limitations.

## PC-053: Original-artifact fallback and partial results

**Status:** Accepted. **Authority:** AD-380, AD-389, AD-394–395, AD-420, TC-034.

On unsupported/partial extraction, OCR/inference failure, budget exhaustion or incompatible licensing, preserve available authorized valid completed portions and deliver authorized original artifact where safe and permitted. Distinguish acquisition from processing failure. Do not claim uninspected content exists. Fallback does not waive required compatible capabilities or security, access, disclosure and resource limits.

## PC-054: Processor evaluation, licensing and portability

**Status:** Accepted. **Authority:** AD-419–420, AD-422, AD-424, AD-426–427.

Reference candidates: Trafilatura and lxml for HTML; native Python text, Markdown/compatible parser, JSON, CSV/TSV; restricted lxml/defusedxml; pypdf/pypdfium2 and Docling for PDF; Pillow/restricted SVG renderer; Tesseract; python-docx/openpyxl/python-pptx. Marker, MinerU, Surya and PaddleOCR remain evaluation candidates, not distribution requirements. Validate versions, fidelity (including tables, reading order, symbols), selective processing, CPU/memory/latency, optional acceleration, licensing, redistribution, platform/security and offline compatibility before pinning. No license-incompatible dependency or mandatory startup download.

## PC-055: Canonical provider interface version and types

**Status:** Accepted. **Authority:** AD-367, AD-418–422; PC-001–003.

Use internal provider contract version 1.0, independent of public wire, product and MCP versions. The companion PROVIDER_INTERFACES.py contains declaration-only Python dataclasses, aliases and structural Protocol signatures. It is a specification, not runtime code or an instruction to introduce new dependencies. Actual implementation may use equivalent validated types, but must preserve all fields, union discrimination, signatures, invariants and behavior. Use immutable typed request/response records; no untyped upstream payload crosses the boundary. Breaking provider contract changes require explicit review/version change. Adapter registration verifies supported contract version before execution.

All provider execution methods are asynchronous internally, including worker dispatch for blocking operations. Public browser actions remain synchronous at the public contract boundary. Common lifecycle methods: synchronous describe() for static metadata, asynchronous initialize(), health(), shutdown() with bounded LifecycleContext. Registration validates implementation identity, declared family, contract version, capability-to-method compatibility, approved build/dependency manifest and platform. ProviderDescription describes an installed implementation; the registry assigns the configured provider_id and applies effective configuration/authorization separately.

## PC-056: Capability declarations, lifecycle and dispatch

**Status:** Accepted. **Authority:** AD-368, AD-370–371, AD-416, AD-418–422; PC-003–010.

Use the typed CapabilityDeclaration vocabulary. Search categories and filters are dimensions of search.query, not separately required implementation methods. Format and method dimensions qualify content/OCR capabilities; support flags and limitations identify selective work and model-assisted processing. A declared unsupported or disabled capability cannot be invoked merely through a different method. Providers implement only applicable content subprotocols; validate registry declarations against their callable methods at startup. The six family contracts and browser controller/engine component protocols are:

| Interface | Execution methods | Result types |
|---|---|---|
| SearchProvider | search | SearchResult |
| RetrievalProvider | retrieve | RetrievalResult |
| BrowserProvider | create_session, navigate, observe, interact, screenshot, close_session | BrowserSession, BrowserPage, Observation, InteractionResult, Screenshot |
| BrowserEngine (internal component) | launch, terminate | EngineHandle |
| BrowserController (internal component) | attach, navigate, observe, interact, screenshot, detach | BrowserSession, BrowserPage, Observation, InteractionResult, Screenshot |
| ContentProcessor and optional subprotocols | inspect, read, find, extract_tables, render, extract_media, transform | Inspection, ReadResult, FindResult, TableResult, DerivedResult, Derived |
| OCRProvider | recognize | OCRResult |
| IntelligenceProvider | interpret | IntelligenceResult |

Use operator-configured ordered route lists filtered for actual requested capability, format, deployed health, authorization, disclosure and budget. Explicit provider preference does not authorize an instance and unavailable explicit selection cannot be silently substituted if it would change requested observation. Core may coordinate bounded authorized fallback and deterministic composition; providers do not invoke arbitrary tools. Lifecycle state: uninitialized -> initializing -> ready/degraded/unavailable; configured disabled never admits work; operational transitions are allowed where health changes; stopping -> stopped. Reconfiguration and controlled restart are sufficient. Probe health within bounded operator-approved destinations, not arbitrary request-supplied URLs. Required failure is explicit; optional provider failure must not prevent unrelated startup or core operation. Map per-capability state to public enabled/disabled/unavailable/unsupported only for authorized consumers.

## PC-057: Scoped execution context, budgets and resource access

**Status:** Accepted. **Authority:** AD-396–405, AD-408–414, AD-421; PC-005, PC-009, PC-030, PC-036, PC-052.

ProviderExecutionContext includes only request/operation identity, configured provider identity, effective monotonic deadline, Limits, scoped budget handle, permitted input resources, ResourceAccess, cooperative Cancellation, network/disclosure scope IDs and approved credential reference when applicable. Full authenticated consumer context stays in the core. Limits is immutable but budget_handle refers to a core-enforced shared budget; copies cannot create more capacity. Nested/parallel work reserves and consumes the same enclosing allocations. Deadline is monotonic within its clock domain; when crossing process boundaries convert to remaining bounded duration using trusted runtime, not wall-clock estimates. All provider calls, IPC, subprocess work, retries, staging and transfer count toward effective budget. Cancellation is cooperative plus enforceable termination when necessary; no provider may independently extend time, permissions or allocation.

InputResource handles refer to authorized immutable byte representations with known size/digest. ResourceAccess.read streams scoped bytes; stage accepts bounded asynchronous byte chunks for a new output. Handles are not filesystem paths, URL credentials or public artifact IDs. Core enforces ownership, revocation, integrity, byte/temporary storage limits and read protection. Staging is never public; validate content, digest and authorization atomically before public reference. Close/discard failed staging safely. Provider-declared digest is not authoritative until verified. Worker-local temporary files are permissible only in isolated scoped storage, not arbitrary caller paths. Cross-process adapters serialize validated records and use scoped authenticated IPC/capability handles; do not transmit executable objects or use untrusted deserialization. Cancellation and ResourceAccess Protocols are trusted runtime interfaces, not serialized Python callables from consumers. Actual process, independent egress and filesystem protection must be demonstrated.

## PC-058: Typed results, failures and attribution

**Status:** Accepted. **Authority:** AD-378, AD-383–394, AD-408–414, AD-418–421; PC-007–008, PC-023–024, PC-053.

ProviderResult[T] has outcome, typed value (optional where failure or no-payload shutdown), and issues. Completed requires an applicable valid typed result (except explicitly no-value operations); partial requires valid partial payload and at least one issue; failed/cancelled/timed_out/interrupted require issues, may preserve valid partial payload and never claim completion. Provider-specific exceptions are contained and mapped to IssueCode; issue messages must be safe, bounded and free from secrets or unrelated state. Public status, provider attribution and request ID derive from the core, not untrusted result declarations. A provider may not publish a public source/capture/artifact/citation/operation ID or make authoritative truth/trust claims. Core validates incoming records, resource handles, coverage, artifact lineage, identity, enums, timestamps and bounded fields. Actual source and capture identity, requested/final URLs, observed UTC timestamp, actual route/cache, method and representation are assigned/preserved in public normalization. Provider state does not equal invocation outcome.

Discovery requires a valid URL for web results or an image/source-page URL for image results; source-provided snippets are not captured evidence. ScalarFields allows unique named bounded scalar metadata only, mapped to accepted public schema fields; private/unknown fields are not automatically exposed. Preserve source order and upstream attribution. SearchResult includes actual observation time and known upstream cache condition (unknown is valid); core records its own caching independently. Provider continuation tokens are scoped to the configured instance and translated to opaque core continuations; a provider lacking snapshot-stable results must report material pagination limitations, not claim immutable search snapshot. Cache-only work uses eligible core-retained data without live adapter invocation. Revalidation and independent fresh retrieval retain separate timestamps/conditions; if upstream caching is not controllable, report that limitation, never claim independent observation of origin bytes without evidence.

RetrievalResult.not_modified requires conditional validation and no new original, not a fabricated byte download. Incomplete body must not be published as a complete original; explicitly labeled partial bytes, if safe and useful, may be delivered under a distinct representation and limitations. BrowserDownload records requested/final URL and observation time separately from enclosing page. Core assigns page/capture IDs, verifies staged outputs and prevents stale element interactions. Find/quotation mismatch only with complete inspected scope. Validate selection, coordinate and locator conventions against TC-051; original/cached spreadsheet values remain distinct, uncertain values marked, model outputs separately attributed. The provider family operation and actual declared capability determine result validation; no generic arbitrary JSON return or silent source rewriting.

Output attribution (Revision 19). An Issue MAY name, in `outputs`, the requested outputs it explains; it defaults to none, and a name occurs at most once. Each provider family defines its output vocabulary; only `BrowserProvider.observe` defines one, the values of `ObservationRequest.include` (`text`, `headings`, `links`, `elements`, `dom`, `screenshot`), and every other operation has an empty vocabulary. A result with an issue naming an output outside the operation's vocabulary or not requested by the call is an invalid result. Attribution is internal: the public issue keeps its shape and the core assigns its provider attribution. For each requested observation output that is not delivered, the core chooses the explanation in this order, adding at most one issue of its own: the core's own refusal of that output at staging (a store limit, a stopping store, a context that may not fetch artifacts, a page found at another address); otherwise the provider issues naming that output; otherwise the core's own issue that the output was not produced. A provider issue whose named outputs were all refused by the core is not reported; a provider issue that names no output, or names an output that was delivered (such as a clipped screenshot), is reported unchanged. When no provider issue names an undelivered output, the core's own refusal or its own issue is the explanation for it.

## PC-059: Operator configuration schema and ownership

**Status:** Accepted. **Authority:** AD-404, AD-416, AD-422–427; PC-002–004, PC-010–011.

PROVIDER_CONFIG_SCHEMA.json defines the provider/execution portion of versioned operator YAML in JSON Schema Draft 2020-12. It is not the entire service-deployment schema (TLS ingress, consumer credentials, logging and unrelated deployment controls remain implementation/PRP specifications). Validate before admission or controlled restart, reject unknown core keys, enable URI format checks, reject duplicate YAML keys and unsafe/custom executable tags, and fail clearly on invalid mandatory configuration. Apply documented environment overrides through the same validation; never load arbitrary code or use model-retrieved content as configuration.

Required top-level fields: config_version, deployment_mode, limits, providers, routing, network_scopes, disclosure_scopes, credential_refs, browser_profiles, optional_intelligence_enabled, cache. The optional top-level `retrieval` object holds the web acquisition settings of TC-062 and TC-063 (`max_batch_urls`, `batch_concurrency`, `auto_render`, `auto_render_max_text_chars`, `auto_render_inspect_bytes`, `challenges`, `challenge_wait_ms`); each is optional and takes its documented default when absent. Each provider instance is keyed by configured ID and has family, approved implementation ID, enabled flag and limit overrides. Optional endpoint, credential reference, network/disclosure policy and family-specific settings are schema-validated. adapter_settings is additionally validated against an approved adapter-specific closed schema; unrecognized fields are rejected there. No raw secret values in ordinary configuration or schema diagnostics. Credentials refer to protected operator-managed secret sources, not arbitrary caller paths; restrict use to approved provider purpose and destination scope. A private CA reference is a protected deployment reference. Endpoint URL must not contain userinfo or secret query parameters. Numeric default and load targets remain implementation validation choices; required global limits are explicit, provider overrides can only reduce effective global/parent limits.

Cross-field checks are normative in addition to JSON Schema: provider IDs uniquely resolve approved installed implementations of matching family/version; routing entries exist, are family-compatible, and only enabled/authorized instances execute; all scope references exist; credential purpose and destination scope agree; every enabled network-capable provider has applicable approved network/disclosure policy (including bundled SearXNG upstream); local/offline modes deny prohibited egress regardless of configured route; approved external endpoints require policy match; actual network connections independently enforced; configured profile exists and is compatible with engine; default and allowed profiles agree; a persona profile sets no user agent, screen or device scale factor, and a browser instance allows one only when its `adapter_settings.personas` is true; model-assisted OCR references an enabled compatible intelligence provider with model_ocr support, plus optional-intelligence master switch; disabled optional components cannot invoke inference. Empty routing allowed in restricted/offline profiles, but connected reference distribution includes adopted required provider implementations and ordinary research capability; disabled/unavailable capabilities reported. Limits are positive where applicable, retries/redirects may be zero, with sane operator maximums and resource validation. No auto-download to fix missing providers.

## PC-060: Registration, dependency and release validation

**Status:** Accepted. **Authority:** AD-404, AD-419, AD-422–427; PC-004, PC-011, PC-054.

Use an explicit operator-controlled registry of built-in implementations and approved installed extension registrations. Configuration selects implementation IDs, not executable path/module expressions. Extension registration requires documented package/adapter entrypoint, declared provider family, contract/version and capability inventory, platform support, approved settings schema, actual integrity and license evidence, tests and operator approval; no runtime marketplace, executable download, arbitrary reflection or unreviewed replacement. Keep dependency manifest identifier in ProviderDescription; core records actual pinned versions/digests, applicable transitive notices, binaries, model weights if distributed, source/license references, allowed platforms and known limitations. Include applicable license information as accessible container documents and README/repository links. Test offline installation with approved included dependencies. Alternative browsers or processors failing applicable compatibility, licensing, sandboxing or resource validation remain unavailable; reference-required capability must be satisfied through a compatible implementation. Pin actual dependency versions in milestone-specific reproducible release records, not from speculative examples.

## PC-061: Browser runtime boundary and validation

**Status:** Accepted. **Authority:** AD-375–377, AD-399–405, AD-412, AD-419, AD-424; PC-025–038.

BrowserProvider composes a BrowserEngine and BrowserController only through registered compatible components. EngineLaunch carries approved engine, isolated worker handle and validated profile, never raw launch flags from public consumer. Controller attach establishes internal session handle. Core owns public browser_session_id/page_state_id mapping, per-context session resource scope and effect authorization handle. Interact requires validated current session/page state plus typed action and independently granted effect scope; authorized effect handle is core-generated and not consumer-controlled. Invalidate handles when relevant state changes, confirm before action and reject uncertain effect outside scope. Provider execution may not bypass sandbox, network policy, browser security or source restrictions. Transient sessions close after capture; explicit sessions have bounded state and lifetime. Separate downloads preserve source and actual bytes. Screenshots include captured page state and immutable staged image. Do not replay or silently replace failed active sessions. Validate Chromium/Playwright and Clearcote Open/Brave Origin separately by supported platform, headless behavior, isolation, license, profile consistency, dynamic rendering and bounded cleanup; no conformance claim before actual fixtures.

## PC-062: Processing capability and format conformance

**Status:** Accepted. **Authority:** AD-380–389, AD-420–421; PC-039–054.

PC-040 format matrix remains minimum service capability inventory; registry must declare the applicable inspect/read/find/table/render/media/transform and OCR operations across enabled implementations, not force each implementation to support formats it cannot process. Use validated actual format and selector; route by operation and available method. A caller requests an operation, not a parser executable. Core can implement deterministic find over available normalized bounded text rather than require every adapter to implement it. Core may compose rendering + OCR, layout + tables or native extraction + optional interpretation under a shared budget. Native methods preserve source language, structure, locators and fidelity even when optional model processing is disabled. Processing outputs must describe their actual source representation and method. Missing/unavailable content is explicit; no imaginary cells, inferred native text or claims of exact search coverage from incomplete observations. Model-assisted OCR is optional and explicitly opted in; deterministic OCR is the default and available without inference. Model-based interpretation/translation is attributed and does not overwrite original or deterministic passages. Format, operation and platform minimums are not waived by optional fallback. Original authorized bytes delivered under existing policy on failure where safe.

## PC-063: Inference and cross-contract reconciliation (TC-057 adopted)

**Status:** Accepted. **Authority:** AD-369, AD-383, AD-385, AD-387, AD-401–402, AD-421–422; PC-047–051.

The adopted architecture allows optional translation and model-assisted OCR. Review of the adopted TC-5 registry identified a narrow gap: the public interpretation option only lists vision, document_interpretation and summarization, and OCR has no explicit opt-in for model-assisted processing. Accepted TC-057 amends only the following three definitions in active TOOL_SCHEMAS.json. The original 56 decisions remain in force.

| Definition | Adopted refinement |
|---|---|
| document_read_input | Add interpretation capability translation with required nonempty target_language; add optional allow_model_assisted_ocr (default false) and ocr_provider, with explicit method=ocr required for opt-in or provider selection. |
| image_ocr_input | Add optional allow_model_assisted (default false); provider preference remains available. |
| Processing | Add optional model_assisted, target_language and bounded safe material_configuration name/value list; require provider/model/material_configuration for generated outputs or model-assisted OCR. Model-assisted OCR has kind=ocr; translations have kind=generated. |

Translation operates on the authorized selected content through document_read, returns source-language and separate attributed translated representation (bounded or referenced), and requires explicit target language and authorized enabled provider. No automatic translation or silent editing. A consumer wishing to translate text obtained from an image can submit the recognized text as an authorized supplied text artifact through the existing upload interface, then request translation of that artifact. No additional image_ocr result fields are introduced. Model-assisted OCR may be routed through an OCRProvider wrapping an approved IntelligenceProvider model_ocr operation; explicit opt-in, applicable capability, provider authorization and disclosure are required, including for local endpoints. If it is unavailable, report limitation and preserve ordinary OCR/native/original availability; no hidden model invocation.

For generated text and model-assisted OCR, material_configuration contains only actual material non-secret values, e.g. target language, model settings and documented provenance; omit secrets/endpoint internals and unrelated identities. Empty list only if no safely disclosable material settings beyond already attributed fields; restrictions disclosed as appropriate. Validate safe scalar types and bound lengths/counts. Material configuration and actual provider/model attribution preserved on every derived result. Model output untrusted data, not execution authority. Optional inference remains disabled by default in reference deployment.

No new tool or architecture decision: TC-057 is an adopted pre-implementation refinement of the initial wire contract 1.0. No released v1.0 client compatibility relied upon. All other schema definitions and 32-tool registry records remain unchanged.

## PC-064: Cross-interface mapping and mandatory validation

**Status:** Accepted. **Authority:** AD-367, AD-390–395, AD-417–421, AD-428–432.

Provider contracts are internal, not MCP tools. Each public operation invokes the core, which maps typed public request to the relevant provider operation or core composition, and validates public result schema before returning.

| Public tool(s) | Primary provider / core composition |
|---|---|
| web_search, image_search | SearchProvider.search; core constraint disposition, normalization, ranking, cursor, optional bounded retrieve composition |
| web_open | RetrievalProvider.retrieve or transient BrowserProvider; ContentProcessor as requested |
| web_read, web_find, web_links | Core on retained content; Read/Find/InspectProcessor and structured links |
| web_traverse | Core bounded traversal over retrieval/browser and link processing |
| browser_session_create/navigate/observe/interact/screenshot/session_close | BrowserProvider six methods and core authorization/lifetime/handle mapping |
| document_open, image_open | Core ingest/retrieve, actual format detection, InspectProcessor as applicable |
| document_inspect, image_inspect | InspectProcessor; image optional interpretation via IntelligenceProvider |
| document_read, document_find, document_tables | Read/Find/TableProcessor; OCR/layout/intelligence composition as explicitly allowed |
| document_render, document_media, image_transform | Render/Media/TransformProcessor |
| image_ocr | OCRProvider.recognize; optional approved model-assisted adapter |
| artifact_get, artifact_release, citation_get | Core authorized resource/citation resolution and owner release; no provider recapture |
| source_verify, quotation_verify | Core independent acquisition/integrity/deterministic quotation composition |
| capabilities_get | Core registry/configured health/effective authorized capability projection |
| operation_status/results/cancel | Core execution lifecycle |

## PC-065: Architecture traceability and provider conformance

**Status:** Accepted. **Authority:** AD-417–427.

The following review-level mapping identifies primary architecture and acceptance criteria. It does not add or renumber tests or waive cross-cutting obligations.

| PC decisions | Primary ADs | Primary existing T criteria |
|---|---|---|
| PC-001–004, PC-055–056, PC-059–060 | AD-368, AD-404, AD-416, AD-418–419, AD-422–427 | T-386, T-433, T-449, T-451–452, T-459–462, T-464 |
| PC-005–010, PC-057–058 | AD-396–405, AD-408–414, AD-421 | T-419–433, T-437–446, T-458 |
| PC-011, PC-054, PC-060 | AD-419, AD-422–427 | T-460, T-462; architecture packaging/platform/license suite |
| PC-012–018 | AD-370–373, AD-418–419, AD-423, AD-425 | T-388–391, T-397–398, T-451–452, T-461, T-485–486 |
| PC-019–024 | AD-374, AD-377–380, AD-398–401, AD-408–409, AD-412 | T-392, T-396–399, T-411–413, T-426–430, T-438, T-453 |
| PC-025–038, PC-061 | AD-375–377, AD-399–405, AD-419, AD-424 | T-392–396, T-424–428, T-432, T-444, T-454, T-462, T-472 |
| PC-039–046, PC-052–054, PC-062 | AD-380–389, AD-420 | T-400–410, T-455–456, T-463 |
| PC-047–051, PC-063 | AD-369, AD-383, AD-385, AD-387, AD-401, AD-421–422 | T-384, T-387, T-403, T-407, T-430, T-457, T-464, T-494 |
| PC-064 | AD-367, AD-390–395, AD-428–432 | T-385, T-411–418, T-450, T-481–503 |
| PC-067 | AD-376–378, AD-410–412, AD-436 | T-392, T-394, T-396–397, T-521–522 |

Provider conformance fixtures must include compatible/unsupported constraints, successful empty and unavailable results, rate limits, redirect/DNS/private-destination denial, revoked scope, independent fresh retrieval, stale browser state, process/worker isolation, format-specific representative fixtures, malicious macros/XML/SVG, decompression and resource limits, partial extraction and original fallback, optional inference disabled, disclosure restrictions, licensed alternatives and offline operation. All architecture tests remain applicable and unexecuted. Validate pinned external API versions/rate limits, actual dependencies/license notices, resource ceilings, platform availability and security mechanisms in the appropriate milestone; never claim test success from declaration/schema checks.

## PC-066: Acceptance and implementation gate

**Status:** Accepted. **Authority:** AD-417, AD-432; Master PRP.

Design checks performed: typed interface declaration file compiled and loaded under Python 3.12; six family protocols and two browser component protocols present. Provider configuration meta-schema validation passed; two structurally valid representative configurations and six invalid configurations exercised. Accepted TC-057 schema changes limited to three definitions, inventory unchanged; changed definitions validated and eleven targeted request/attribution checks passed. These are design checks, not runtime security, provider, parser or transport conformance. No production implementation, actual upstream API validation or release dependency pinning occurred. Cross-field configuration and execution enforcement remain implementation requirements, not checked merely by the JSON Schema.

PC-055 through PC-066 and TC-057 are accepted. The Provider Contract, interface declarations, config schema, amended Tool Contract and Tool Schemas are active specifications. Historical review revisions are preserved. The adopted canonical repository layout is docs/contracts/ for both contracts and companions; AGENTS.md and Master PRP point to those files. Architecture and decision register remain in docs/. This is an editorial location reconciliation, not a code change. PRP-001-FOUNDATION must be reviewed and foundation-affecting implementation choices resolved before service coding. No architecture decision ID or T criterion is newly adopted.

## PC-067: Retrieval statuses, retries and structural page facts

**Status:** Accepted (maintainer, 2026-12-08, Revision 21; amended 2026-12-08, Revision 22, 2026-12-09, Revision 23, 2026-12-10, Revision 25, 2026-12-11, Revisions 26 and 27, and 2026-12-24, Revision 42). **Authority:** AD-376–379, AD-408–412, AD-436; PC-019, PC-021, PC-023, PC-027, PC-033, PC-058; TC-062, TC-063.

Providers report facts about a response or page; the core decides what they mean. One core mapping turns a final HTTP status into an issue, as TC-062 states under HTTP statuses, for direct HTTP results, for `web_open` browser renders and for `browser_navigate`. Later consumers of these providers, such as `web_traverse` and the retrieval step of `web_search`, use the same mapping.

**Direct HTTP statuses.** A RetrievalProvider answers a 401, 403, 407 or 429 final response as a `failed` refusal with a value and one issue: 401 `unauthorized`, "the source requires authentication"; 403 `access_restricted`, "the source refused access"; 407 `access_restricted`, "the source requires proxy authentication"; 429 `rate_limited`, "the source is limiting the rate of requests", retryable, with `retry_after_ms` when the response's Retry-After is known. The 401, 403 and 407 issues are not retryable. It stages no original for them. Every other final status is a `completed` answer with the original staged and `RetrievalResult.http_status` set; the provider adds no issue for it, and the core adds the `retrieval_failed` issue for a status of 400 or above. `RetrievalResult.retry_after_ms: int | None = None` is the final response's Retry-After in milliseconds, for any status, when it is present and valid, matching `BrowserPage.retry_after_ms`; the core puts it on the status issue it builds.

**Refused-body inspection.** `RetrievalRequest.inspect_refused_bytes: int | None = None` asks the provider to keep in memory, for a 401, 403, 407 or 429 response, a prefix of the body of at most that many bytes after its content coding is removed. When it is set, it is a positive integer, and the provider returns the prefix as `RetrievalResult.inspection_prefix: bytes | None = None`; for any other status, and when the request does not set it, `inspection_prefix` is None. `web_open` sets it to `retrieval.auto_render_inspect_bytes` and passes the prefix to challenge detection (TC-063). The bytes read to produce it are charged to the download allowance through the budget handle. The prefix is never staged, published, logged or returned on the wire; the core uses it only for challenge detection and discards it.

**Retries by a retrieval provider.** A RetrievalProvider retries a final response with status 408, 425, 429, 500, 502, 503 or 504, and no other status; it never retries a TLS failure or a refusal by network policy. A connection that failed before any response arrived is retried under the same bounds and with the same reserve and backoff, and those retries count in `retried:<n>`. Its retries are bounded by `context.limits.max_retries` and the context's deadline, and no attempt starts after the deadline. A retry repeats the same request, with the same identity and headers. A retry leaves room after its pause for the attempt it starts: the reserve is the longer of `MIN_RETRY_RESERVE_S = 0.25` s and the time the attempt being repeated has taken when the retry is decided, including the read of its inspected body prefix, and the room is the time left before the context's deadline less the reserve. When the room is zero or less the provider does not retry. Without a Retry-After, the pause before retry `k` (k = 0 for the first retry) is drawn uniformly from [0, min(4 s, 250 ms · 2^k, room)); the draw never decides whether to retry. A Retry-After given as delta-seconds or an HTTP-date is honored: the provider retries only when the time it asks for is shorter than the room, and the pause is that time plus a uniform random spread of 0 to 10% of it, clipped to the room, so it is never shorter than the time asked for. When the time asked for is equal to the room or longer, the provider does not retry, and its answer carries the value as `RetrievalResult.retry_after_ms` and, for a 429, on the issue as well. A Retry-After that is in the past, unparseable or negative counts as absent. Before it retries, the provider checks the response's headers and an in-memory prefix of its body for challenge markers, with the same detector the core uses; the prefix is `inspect_refused_bytes` bytes when the request sets it and otherwise `DEFAULT_INSPECT_BYTES = 65536`, a provider default used only for this decision. A response with a detected marker is never retried and is answered as it stands. An attempt that the provider retries stages nothing: it reads only that prefix, charges the bytes read to the download allowance and the time to the deadline, and closes the response. When the retries end, the last attempt's result is the answer: when no retry is left or none fits, the current response, under the direct HTTP statuses above; a last attempt that failed before any response arrived answers that failure, one the deadline cut answers `timed_out` with a `timeout` issue, and the response of an earlier attempt is not used. When the deadline has passed by the time a retry's attempt would start, the answer is `timed_out` with a `timeout` issue. When the answer came after retries and carries a value, the result's `retrieval_conditions` include `retried:<n>`, where n ≥ 1 is the number of retries.

**Origin holds.** `ProviderExecutionContext.origin_gate: OriginGate | None = None` is the core's access to the origin holds of TC-062; the core sets it for `web_open` retrievals. A RetrievalProvider given a gate calls `admit(url, deadline_monotonic=..., reserve_s=...)` before each attempt, the first included, with the URL it is about to request, the context's deadline and the reserve above, which is `MIN_RETRY_RESERVE_S` before a first attempt. `admit` returns a `HoldAdmission`: `admitted` is true when the origin is not held, or when it was held and the gate waited until the hold ended, in which case `waited` is true; `admitted` is false when the hold does not end with the reserve left before the deadline, and `retry_after_ms` is then the time until it ends, in milliseconds rounded up and at least 1. When not admitted, the provider sends no request and answers `failed` with one issue: `rate_limited`, "the origin asked for a pause before further requests", retryable, with that `retry_after_ms`; it stages nothing, and the response of an earlier attempt is not used. When the provider's answer carries a value and one of its attempts waited, the result's `retrieval_conditions` include `origin_hold_waited`. The provider calls `hold(url, retry_after_ms)`, with the URL of the final response after redirects and the time its Retry-After asks for in milliseconds, for a 429 or 503 response that carries a usable Retry-After and that it is about to retry, which it has already found free of challenge markers; it does not call it for a response it answers, whose hold the core creates after its own challenge detection. Without a gate, the provider neither checks nor creates holds. The gate ignores a URL from which no origin can be taken, caps a hold at `retrieval.max_origin_hold_ms`, and does nothing when origin holds are turned off.

**Browser page facts.** `BrowserPage.http_status: int | None = None` is the final HTTP status of the page's own document response, when the controller can tell it and read it. The page's own document response is the latest main-frame document response, received while the navigation that produced the page loaded and until the page was ready, whose URL is the page's URL apart from its fragment; when none is, the latest from the page's origin stands in for it, and when none is from that origin there is none. A response from another origin is never reported for the page, so a page whose script moves the browser to another origin cannot have its own status, Retry-After or headers attributed to that origin. `BrowserPage.retry_after_ms: int | None = None` is that response's Retry-After in milliseconds, when it is present, valid and readable by the controller; past, unparseable or negative values count as absent. A browser provider reports a navigation's status only through these fields and adds no issue for it; the core adds the status issue under the shared mapping. A BrowserProvider never retries or reloads on its own; for `web_open`, the core reloads a transient session's page for a retried status as TC-062 states, within the browser provider instance's `limits.max_retries` and the deadline, with the reserve, backoff and Retry-After rules above, the reserve being the longer of `MIN_RETRY_RESERVE_S` and the duration of the last navigation, and never reloads a page carrying a detected challenge marker. A reload whose navigation fails, or whose page cannot be observed, answers that failure, and the page from before the reload is not used; when the deadline has passed by the end of the pause before a reload, no reload starts and the page already observed is the answer. For `web_open`, the core checks the origin holds of TC-062 before each navigation and reload of a transient session and creates holds from a page's `http_status` and `retry_after_ms`; a BrowserProvider neither checks nor creates holds. A cleared challenge drops the status issue the core built for the challenge page by its source, not by its wording.

`BrowserPage.signal_headers: tuple[tuple[str, str], ...]`, empty by default, holds (name, value) pairs for the headers named by `CHALLENGE_SIGNAL_HEADERS` in the page's own document response; `CHALLENGE_SIGNAL_HEADERS` is the set of header names challenge detection reads, published with the marker list in `grenslan.retrieval.challenges`. Names are in lower case, there is at most one pair per name, and the pairs are sorted by name. For a repeated header the provider reports the value that carries a challenge marker, otherwise the first value. A value longer than 1 024 characters or containing a control character is omitted. The pairs are empty when the page has no own document response or the controller could not read its headers. A page whose pairs have a name outside that set or not in lower case, a name more than once, pairs out of order, or a value that is not a string within that limit and free of control characters, is invalid. The core matches these headers against the challenge markers together with the DOM, and a marker found in them is a detected marker for every rule of TC-062 and TC-063: the page is never reloaded, and a challenge found only in them is answered at once as one that did not clear (TC-063).

**Error responses without a body.** A browser with error pages of its own shows one in place of an error response (a status of 400 to 599) that has no body, and reports the load as failed. A navigation that ends so is answered as the page of that response: `BrowserPage.url` is the response's address; `http_status`, `retry_after_ms`, `signal_headers`, `no_store` and `private_response` are that response's; and there is no title. The provider adds no issue for the status. Until the session is navigated again, an observation of that page is the observation of an empty document at the response's address: no text, headings, links or elements, and for `dom` the serialization of an empty document, `<html><head></head><body></body></html>`. The browser's own error page is never read, staged or reported as the page. A requested screenshot is not taken, since it would show that error page; the `unsupported_capability` issue "the response had no body, so there is no page to take a screenshot of" names the output. An action that leads to such a response is answered as an action that led to a page that could not be loaded.

**Caching directives.** The core decides from these facts whether `web_open` may reuse an answer (TC-062 Freshness); providers keep no cache of their own for it. A RetrievalProvider reports the final response's `Cache-Control` value in its safe metadata as `cache_control`: repeated header lines are joined with ", ", and a value longer than 1 024 characters or containing a control character is omitted. It sends a conditional request only when `RetrievalRequest.conditional_etag` or `conditional_modified_since` is set, and answers a 304 to such a request as `completed` with no original staged. `BrowserPage.no_store: bool = False` is true when the `Cache-Control` of the page's own document response, as defined above, contains the `no-store` directive, compared without regard to case; it is false when there is no such response or its headers could not be read. Whether a response is private to its visitor decides whether `web_open` may share an answer between contexts (TC-062 Freshness, Sharing). A RetrievalProvider adds `private_response` to its safe metadata for every final response: `false`, or `true` when the final response's `Cache-Control` contains the `private` directive, compared without regard to case, when the response carries a `Set-Cookie` header and its `Cache-Control` does not contain the `public` directive, or when its `Cache-Control` value is omitted under the bound above. The core treats a response whose provider did not report `private_response: false` as private. `BrowserPage.private_response: bool = True` is false only when none of these rules holds, and is true under the same rules for the page's own document response, and also when there is no such response or its headers could not be read. The value of `Set-Cookie` is never recorded or reported. A provider reports the directives only through these fields and adds no issue for them.

**Undetermined shadow roots.** `Observation.shadow_roots_undetermined: bool = False` is true when the provider could not determine whether the page has content in closed shadow roots. The provider reports it only through this field and adds no issue for it. The core turns it into the `unsupported_capability` issue "whether the page has content in shadow roots could not be determined" for `browser_observe`, and into the capture condition `shadow_roots_undetermined` for `web_open`. The provider reads open shadow roots and content frames as TC-020 states.

**Frames and open shadow roots.** The extraction walks the composed tree: open shadow roots, and at a slot its assigned nodes, so open shadow text, headings and links join the page's in document order; a page with no open shadow root reads exactly as before. Elements inside shadow roots and frames are not listed. The DOM representation serializes open shadow roots as declarative shadow DOM. Child frames are classified in document order to a depth of 3: a frame whose element is not rendered or does not intersect the page's scrollable area by at least 2×2 CSS pixels is skipped and not reported; a content frame whose document is the browser's own error page is counted in `Observation.frames_not_loaded` and not read; up to 16 other content frames are read, each by the same extraction in an isolated world of that frame (never the frame's own world), within the observation's deadline, into `Observation.frames` as `FrameContent` (the frame's URL, or the holding document's with `inline` true for a frame with no address of its own; and the requested text, headings and links), one entry per frame with content. With `dom` requested, each read frame's DOM is staged as a `BrowserRepresentation` of kind `frame_html` with `frame_url` and `frame_inline`. A content frame that could not be read (detached, navigated, unreachable or out of time) and content frames beyond the limits are reported with the `unsupported_capability` issue "content in frames was not observed: " followed by their origins, at most 16; open shadow content beyond the walk's node bound with "content in open shadow roots beyond the read limit was not observed". Origins of frames that did not load are logged at the service's normal level, at most 16 per answer, without paths. The core bounds frame text and items together with the page's, judges a frame link's relation against the page's URL, publishes each `frame_html` as an artifact of the answer's capture with the metadata `frame_url` and `frame_inline`, and records `frames_not_loaded:<n>` as a capture condition.

The canonical interface declarations in PROVIDER_INTERFACES.py SHALL carry these fields, with their defaults, so that existing providers remain valid, and the `HoldAdmission` record and `OriginGate` protocol; the declarations and `src/grenslan/providers/contract.py` stay identical. The configuration schema carries the `retrieval` settings `max_origin_hold_ms` and `max_origin_holds` of TC-062.

## Review plan

| Round | Scope | Status |
|---|---|---|
| PC-1 | Common interfaces, registration and execution boundaries | Accepted |
| PC-2 | Search and HTTP retrieval providers | Accepted |
| PC-3 | Browser providers and session management | Accepted |
| PC-4 | Document processing, OCR and optional intelligence | Accepted |
| PC-5 | Configuration, provider specifications and conformance | Accepted |

Architecture Revision 12, Checkpoint 011 and adopted public Tool Contract remain unchanged by these review rounds. No runtime conformance tests have been executed.

Revision 16 (Checkpoint 015, Provider Contract revision 06), approved by the maintainer on 2026-12-02, amends PC-036 and the browser settings of the configuration schema with `browser.private_ca_ref`, and adds acceptance criterion T-514. It is an internal-contract amendment: no architecture decision is added or changed, and the Tool Contract stays at revision 08.

Revision 18 (Checkpoint 017, Provider Contract revision 07), approved by the maintainer on 2026-12-03, amends PC-013 and the search settings of the configuration schema with `search.contact_url` and the reporting of configured bundled engines that the instance did not load, and adds acceptance criteria T-518 and T-519. It is an internal-contract amendment: no architecture decision is added or changed, and the Tool Contract stays at revision 08.

Provider Contract revision 09, approved by the maintainer on 2026-12-05 with Tool Contract TC-059, amends PC-034 with the core's classification of actions, the write guard, the `FillLogin` action, `ElementFacts` and `InteractionRequest.secret_value`. A further maintainer approval the same day adds to PC-034 and TC-059 that an element's method and action URL are those of the submission it makes, that shared workers are closed, that an allowance ends when the action's page commits, that a link's destination is checked against the network scope, that an action reaching a page that cannot be loaded fails with `network_error`, and that no DOM, screenshot or field value is reported while a typed login is on the page. No architecture decision or acceptance criterion is added.

A further maintainer approval on 2026-12-06 with Tool Contract TC-060 amends PC-034 and PC-035 with `BrowserPage.downloads` staged through `DownloadAccess.stage_download`, adds `generated_by_page` and `filename` to `BrowserDownload`, and adds `max_downloads_per_action` and `max_action_bytes` to the browser settings. No architecture decision or acceptance criterion is added.

Revision 19 (Checkpoint 018, Provider Contract revision 08), approved by the maintainer on 2026-12-04, amends PC-058 and the `Issue` declaration with `outputs`, the requested outputs an issue explains, so that each requested browser observation output that is not delivered is no longer reported twice by the core and a provider, and adds acceptance criterion T-520. It is an internal-contract amendment: no architecture decision is added or changed, the public issue shape is unchanged, and the Tool Contract stays at revision 08.

Revision 20 (Checkpoint 019, Provider Contract revision 10), approved by the maintainer on 2026-12-07 with Tool Contract TC-062 and TC-063, amends PC-021 so that auto escalation follows the published rule of TC-062 and never follows an HTTP result with an issue other than by its challenge escalation, and PC-028 so that identity settings do not decide whether a browser proceeds through a bot-detection challenge (AD-436). It adds the optional `retrieval` settings to the configuration schema. The architecture adds AD-436 with T-521, and T-522 for TC-062; the provider interfaces are unchanged.

Revision 21 (Checkpoint 020, Provider Contract revision 11), approved by the maintainer on 2026-12-08 with Tool Contract revision 12 (TC-062 and TC-063 amended), adds PC-067: direct HTTP providers answer 407 as a refusal like 401, 403 and 429 and every other status as a completed answer whose status the core maps to an issue; retrieval providers retry the transient statuses 408, 425, 429, 500, 502, 503 and 504 with bounded, jittered backoff and Retry-After, and never retry a challenge; `RetrievalResult.retry_after_ms` carries a response's Retry-After; `RetrievalRequest.inspect_refused_bytes` and `RetrievalResult.inspection_prefix` carry an in-memory prefix of a refused body for challenge detection only; browser providers report `BrowserPage.http_status`, `BrowserPage.retry_after_ms` and `Observation.shadow_roots_undetermined` as facts and emit no status or undetermined-shadow-root issue, which the core builds. It amends PC-023 to refer to PC-067. No architecture decision or acceptance criterion is added, and the configuration schema is unchanged.

Revision 22 (Checkpoint 021, Provider Contract revision 12), approved by the maintainer on 2026-12-08 with Tool Contract revision 13 (TC-062 amended), amends PC-067: a retry by a retrieval provider, and a reload by the core for `web_open`, leaves a reserve after its pause for the attempt it starts, the longer of `MIN_RETRY_RESERVE_S` and the duration of the attempt or navigation it repeats; the backoff is drawn below the room that reserve leaves; a Retry-After is honored only when it is shorter than that room, and its spread is clipped to it; and when the retries end, the last attempt's result is the answer. The interface declarations and the configuration schema are unchanged, and no architecture decision or acceptance criterion is added or changed.

Revision 23 (Checkpoint 022, Provider Contract revision 13), approved by the maintainer on 2026-12-09 with Tool Contract revision 14 (TC-062 and TC-063 amended), amends PC-067: `BrowserPage.signal_headers` reports the challenge headers of a page's own document response, which the core matches with the DOM, and a page's status, Retry-After and signal headers are those of its own document response, never of another origin's; `ProviderExecutionContext.origin_gate`, of the `OriginGate` protocol with its `HoldAdmission` answer, gives a retrieval provider the core's origin holds, which it checks before each attempt and to which it reports a 429 or 503 Retry-After it is about to retry, while the core creates the hold for the response an item answers and every hold on the browser route; and the configuration schema adds `retrieval.max_origin_hold_ms` and `retrieval.max_origin_holds`. No architecture decision or acceptance criterion is added or changed.

Revision 24 (Checkpoint 023, Provider Contract revision 14), approved by the maintainer on 2026-12-10 with Tool Contract revision 15 (TC-059 and TC-062 amended), amends PC-034 with background writes: the optional browser setting `background_write_hosts`, the count `BrowserPage.background_writes_refused` in PROVIDER_INTERFACES.py, the condition the core records from it, and the effect rule that background writes do not make an action's effect uncertain.

Revision 25 (Checkpoint 024, Provider Contract revision 15), approved by the maintainer on 2026-12-10 with Tool Contract revision 16 (TC-020 and TC-062 amended), amends the observation of PC-067 with frames and open shadow roots: `FrameContent`, `Observation.frames` and `Observation.frames_not_loaded`, the representation kind `frame_html` with `BrowserRepresentation.frame_url` and `frame_inline` in PROVIDER_INTERFACES.py, the content-frame and not-loaded rules, the limits, the isolated-world requirement for each frame, and the narrowed issues that replace "content in frames or shadow roots was not observed".

Revision 26 (Checkpoint 025, Provider Contract revision 16), approved by the maintainer on 2026-12-11 with Tool Contract revision 17 (TC-062 Freshness amended), amends PC-067 with caching directives: the direct provider's `cache_control` safe metadata, conditional requests and their 304 answer, and `BrowserPage.no_store` in PROVIDER_INTERFACES.py, from which the core decides whether `web_open` reuses an answer. The configuration schema adds `retrieval.reuse_ms` and `retrieval.cache_max_entries`. PC-024 is unchanged; no architecture decision or acceptance criterion is added or changed.

Revision 27 (Checkpoint 026, Provider Contract revision 17), approved by the maintainer on 2026-12-11 with Tool Contract revision 18 (TC-062 Freshness and the browser-capture record amended), amends PC-067's caching directives with whether a response is private to its visitor: the direct provider's `private_response` safe metadata and `BrowserPage.private_response` in PROVIDER_INTERFACES.py, from which the core decides whether `web_open` may share an answer between contexts. The configuration schema adds `retrieval.cache_sharing`. No architecture decision or acceptance criterion is added or changed.

Revision 28 (Checkpoint 027, Provider Contract revision 18), approved by the maintainer on 2026-12-11 with Tool Contract revision 19 (TC-018, TC-062 and TC-063 amended), adds the operator settings of bounded traversal to the configuration schema: `retrieval.robots`, `retrieval.max_traverse_pages`, `retrieval.max_traverse_depth`, `retrieval.traverse_read_bytes`, `retrieval.traverse_text_chars`, `retrieval.max_traverse_documents` and `retrieval.max_traverse_links_per_page`. Traversal reads links in the core from the artifacts providers already publish, so no provider interface changes. No architecture decision or acceptance criterion is added or changed.

Revision 32 (Checkpoint 031, Provider Contract revision 19), approved by the maintainer on 2026-12-14, amends PC-026 with an operator-selected browser executable pinned by SHA-256 in the reference implementation's `adapter_settings`, and PC-028, the browser profiles of the configuration schema and `BrowserProfile` in PROVIDER_INTERFACES.py with an optional engine-level `persona` (`BrowserPersona`: a seed and a platform), its configuration rules and its identity check, and adds acceptance criterion T-524. No architecture decision is added or changed, and the Tool Contract stays at revision 21.

Revision 33 (Checkpoint 032, Provider Contract revision 20), approved by the maintainer on 2026-12-14, amends PC-026: it states that the executable pin is checked when the instance is created and before each launch, which starts the executable by its path, so the installation must not be writable by the service and the instance is unavailable while the check fails; and it adds `interact` to the reference implementation's `adapter_settings`, with which an operator declares that an executable cannot act on pages, so that its instance does not declare `browser.interact` and the core refuses interaction in its sessions. No decision or acceptance criterion is added or changed, and the Tool Contract stays at revision 21.

Provider Contract revision 21, approved by the maintainer on 2026-12-16 with Tool Contract revision 22 (TC-051 amended with the certainty of text), amends PC-044: `Passage` and `Match` in PROVIDER_INTERFACES.py gain `uncertain`, `confidence` and `confidence_method`, and a provider marks uncertain text as TC-051 states. The configuration schema is unchanged, and no architecture decision or acceptance criterion is added or changed.

Revision 35 (Checkpoint 034, Provider Contract revision 22), approved by the maintainer on 2026-12-19 with Tool Contract revision 25 (TC-013 and TC-062 amended), amends PC-007 and PC-038 with fallback between instances of one retrieval or browser route: the core moves an item to the next serving instance in the operator's route order only when an instance fails it with a failure of its own, never on an answer from the source and never to reach a destination the first instance's scope refuses, under the item's one budget, and for the browser only while a session is created; the core names the producing instance in the capture. Provider interfaces and the configuration schema are unchanged.

Revision 36 (Checkpoint 035, Provider Contract revision 23), approved by the maintainer on 2026-12-20, amends PC-019 with `adapter_settings.private_ca_ref` of the direct-http implementation: a private certificate authority a direct HTTP retrieval instance trusts in addition to the public roots. The adopted configuration schema, provider interfaces and Tool Contract are unchanged; no architecture decision or acceptance criterion is added; T-473 covers it.

Revision 37 (Checkpoint 036, Provider Contract revision 24), approved by the maintainer on 2026-12-20, amends PC-010 and PROVIDER_INTERFACES.py with the optional `StartupBounded` protocol: a provider may declare a start-up allowance from its operator configuration, and the core bounds its initialization by the longer of the instance's deadline and that allowance; health checks, shutdown and requests keep the instance's deadline. The bundled SearXNG declares its `startup_timeout_ms` with a margin for the checks that follow its start. The configuration schema and Tool Contract are unchanged; no architecture decision or acceptance criterion is added or changed.

Revision 38 (Checkpoint 037, Provider Contract revision 25), approved by the maintainer on 2026-12-23, amends PC-010 and PROVIDER_CONFIG_SCHEMA.json with the optional `health` settings: the core re-checks the health of serving instances and initializes unavailable instances again at `health.check_interval_ms`, with a wait between one instance's initializations that doubles up to `health.max_retry_interval_ms`, so `initialize()` may be called more than once on an instance and never after `shutdown()`. The reference browser implementation's `adapter_settings` gain `startup_timeout_ms`, the longest a browser worker may take to start (30 s unless set), from which the implementation declares its start-up allowance. PROVIDER_INTERFACES.py states the repeated call on `Provider`. Acceptance criterion T-525 is added; the Tool Contract is unchanged and no architecture decision is added or changed.

Revision 39 (Checkpoint 038, Provider Contract revision 26), approved by the maintainer on 2026-12-23, amends PC-028, the browser profiles of PROVIDER_CONFIG_SCHEMA.json and `BrowserProfile` in PROVIDER_INTERFACES.py with `identity` (`desktop` by default, or `engine`): a profile without a persona presents the engine as a desktop Chrome of its own version unless the operator keeps the engine's own identity. It adds acceptance criterion T-526 and adopts no new architecture decision.

Revision 41 (Checkpoint 040, Provider Contract revision 27), approved by the maintainer on 2026-12-24, amends PC-028, the browser profiles of PROVIDER_CONFIG_SCHEMA.json and `BrowserProfile` in PROVIDER_INTERFACES.py with `hardware_concurrency`: a profile may name the number of processors its browser runs on and reports; a `desktop` profile that names none is limited to eight and, where it sets no screen, reports a desktop screen larger than its window; and the reference image installs the fonts pages are ordinarily drawn with. It adds acceptance criterion T-529 and adopts no new architecture decision.

Revision 42 (Checkpoint 041, Provider Contract revision 28), approved by the maintainer on 2026-12-24, amends PC-067 with error responses without a body: a browser navigation that ends in an error response with no body, in place of which the browser shows an error page of its own, is answered as the page of that response, with its status, Retry-After and headers, and observed as an empty document; the browser's error page is never read or published. It changes no interface type and no configuration. Acceptance criterion T-530 covers it.
