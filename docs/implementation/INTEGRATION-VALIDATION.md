# Integration validation

Validation record for the integration milestone (PRP-006): the checks run for each work package, their commands, environment and outcomes. Authority: PRP-006 §3, §5 and §7. Gate outcomes are recorded here as they are obtained; a criterion is marked in `ACCEPTANCE-STATUS.md` only from executed evidence.

## 1. Ledger reconciliation and earlier gaps (I01, gate I-G02)

Criteria: the partial rows of `ACCEPTANCE-STATUS.md` that predate PRP-006, as PRP-006 §3.3 and §5 I01 name them. Decisions: Revision 35 (provider fallback, PC-007, PC-038, TC-062; result relationships, TC-013). Gate manifest: `tests/integration-gates.toml`.

### 1.1 What was added

- **Fallback between route instances** (Revision 35, T-397, T-423, T-458; `service/fallback.py`, `service/web_open.py`, `service/browser_tools.py`). `web_open` tries the configured instances of its route in order and moves to the next only when the instance itself failed: `provider_unavailable`, or an `internal_error` it reports. An answer of the source (an HTTP status, a challenge, a refused redirect, a TLS failure, a refused or reset connection, a timeout, an empty page) is never retried on another instance. Only instances under the same named network scope as the first are tried, so fallback never widens what may be reached. One budget, one deadline and the shared retry count cover every attempt. The browser route falls back only while its transient session is created; a render that failed after its session opened is not moved. `browser_session_create` falls back the same way, except when the caller named the instance. The capture names the instance that answered (`provider`); a fallback adds the condition `provider_fallback:<n>` and one `informational` issue for each instance that failed. When every instance failed, the item carries the last failure and an issue for each instance.
- **Concurrency of retrieval instances** (PC-023, T-398; `retrieval/invoke.py`). A retrieval instance's `limits.max_concurrency` is held by a capacity limiter around each `retrieve`.
- **Relationships of retrieved search results** (TC-013, T-390; `search/retrieval.py`). Retrieved results whose originals have the same SHA-256 are marked `identical_bytes`; otherwise those with the same final URL are marked `duplicate_url`; each names the others in `related_source_ids`. A result that was not retrieved, or whose retrieval failed, is never marked. `possible_syndication` and `related` are not set.
- **Integration gate manifest.** `tests/integration-gates.toml` lists I-G01 to I-G08 from PRP-006 §7; `scripts/gate-evidence.sh --milestone integration` runs them, and `scripts/browser-gates.sh` runs I-G02's browser-lab tests with the retrieval gates.
- **Live challenge-marker check through the browser provider** (T-521; `scripts/challenge_render.py`). The renderer of `scripts/challenge_markers_live.py` now drives the registered browser provider (transient session, navigate, settle, observe the DOM) instead of a removed worker interface.
- **Browser worker minors**. A worker reply is refused before it is decoded when it holds more than 100,000 JSON arrays and objects outside its strings; the fullest observation holds about 20,000 (`browser/protocol.py`). The downloads backstop counts files in subdirectories too, without following links. A loss recorded on a call's reply after its waiter gave up is read, so it is no longer logged as an exception never retrieved. The shutdown `settle`, which ran after every worker was terminated, and the unused `RemoteController.forget` were removed.
- **Earlier minors** (`64b9bf9`). A page's text share is measured as the output limit counts it, JSON escapes included, so its text is cut rather than the item dropped; a refused download charge is judged per attempt, so it no longer ends a later walk with stop reason `budget`.
- **Private CA references at configuration load** (PC-036, T-514; `server/runner.py`). An enabled provider's `endpoint.private_ca_ref` or `browser.private_ca_ref` that cannot be read, or holds no CA certificate, fails configuration.
- **Host names in their browser form**. With the maintainer's approval of 2026-12-20, `idna` 3.20 (BSD-3-Clause, already installed with the HTTP stack) is a direct dependency. `normalize_host` (`src/grenslan/network/policy.py`), through which every URL host and scope entry passes, now applies UTS #46 nontransitional mapping and IDNA 2008 A-labels as WHATWG URL host parsing does: `straße.de` is `xn--strae-oqa.de` and `σοφος.gr` keeps its final sigma, where Python's IDNA 2003 codec gave `strasse.de` and `xn--0xaakcn.gr`. ASCII labels are kept as they are, so names with underscores still work; names over 1024 characters are refused before mapping, and a name that holds a WHATWG forbidden domain code point after mapping (a fullwidth solidus becomes `/`, for one) is refused, which the IDNA 2003 codec let through. Tests: `tests/unit/network/test_host_names.py` (I-G02).

### 1.2 Tests added for open portions

| Criterion | What is shown | Tests |
|---|---|---|
| T-397, T-423, T-458 | Fallback on the instance's own failure only; never on a source answer; never to another network scope; browser fallback only at session creation; the capture names the instance; all-failed reports each | `tests/unit/service/test_provider_fallback.py`, `tests/unit/service/test_browser_tools.py` (fallback tests) |
| T-398 | `max_concurrency` bounds concurrent `retrieve` calls of one instance | `tests/unit/retrieval/test_invoke.py` |
| T-390 | `identical_bytes` and `duplicate_url` with `related_source_ids`; unretrieved results unmarked | `tests/unit/search/test_search_retrieval.py` |
| T-426 | A fresh `source_verify` through the real direct provider never contacts `127.0.0.1`, `169.254.169.254`, `[::ffff:127.0.0.1]` or a private address; sentinels on each see nothing, in a private network namespace | `tests/unit/service/test_source_verify.py::test_fresh_verification_never_reaches_a_prohibited_address` |
| T-426, T-504–507 | A model endpoint at a loopback, metadata, private or mapped address is refused unless its scope allows private addresses, with no contact; the same endpoint is contacted once the scope allows it. Model endpoints resolve through the configured resolver and hold the resolver boundaries (DoT sentinel, route down, identity failure, private answer) like the client and egress proxy | `tests/unit/intelligence/test_transport_boundaries.py`, `tests/unit/network/test_resolver_boundaries.py` (`model_endpoint`), `tests/unit/network/test_resolver_wiring.py::test_inference_providers_use_the_given_resolver` |
| T-428, T-472 | The browser cannot reach the deployment's model endpoint, which the inference scope admits | `tests/unit/service/test_browser_tools.py::test_a_configured_model_endpoint_is_refused_to_the_browser` |
| T-431 | An uploaded document written as commands to the service is answered as text; permissions, artifacts and the protected tool's refusal are unchanged | `tests/integration/ingress/test_evidence_tools_http.py::test_a_document_that_reads_as_instructions_is_data_and_grants_nothing` |
| T-438 | With two PDF instances, a render is reused only when the instance that made it serves again | `tests/unit/service/test_document_render.py::test_two_instances_of_one_format_never_reuse_each_others_renders` |
| T-439 | `web_open`, `document_render`, `document_media` and `image_transform` publish in one seeded concurrent schedule with releases, cancellations and expiry; the store's budget, shares and files stay consistent and end empty | `tests/unit/service/test_tool_producers_schedule.py` |
| T-386 | Document and image tools are `unavailable` while their processor cannot serve, `disabled` without one | `tests/unit/service/test_capabilities.py::test_document_and_image_tools_are_unavailable_while_their_processor_cannot_serve` |
| T-481 (gate I-G05, run with I04) | With every permission, MCP lists exactly the tools not reported disabled; the eight tools no other MCP test called answer over MCP with REST's outcome. The browser-lab listing test now compares against reported statuses instead of a list of deferred tools | `tests/integration/ingress/test_evidence_tools_http.py::test_mcp_lists_every_permitted_tool_and_answers_as_rest_does`, `tests/integration/browser/test_independent_retrieval.py::test_only_configured_and_permitted_tools_are_listed` |
| T-521 | A 503 with a challenge header escalates under `allow_passive` and is not retried as an outage; marked 401, 407 and 429 never escalate | `tests/integration/browser/test_web_open_gates.py::test_a_marked_503_challenge_escalates_under_allow_passive`, `::test_marked_401_407_and_429_and_a_plain_407_never_escalate` |
| T-522 | A plain 407 is refused `access_restricted` naming proxy authentication, over REST and MCP, without escalation | the second test above |
| T-520 | Through the real session store, each output the store refuses gets exactly one core issue | `tests/integration/browser/test_real_browser_sessions.py::test_outputs_the_store_refuses_each_get_one_issue_of_the_core` |
| T-504–507 | The browser provider's instance resolver reaches each worker's egress proxy | `tests/unit/network/test_resolver_wiring.py::test_the_browser_provider_gives_its_workers_the_given_resolver` (browser image) |
| T-423 | A failing instance's own text, which may hold a credential, never reaches the caller through fallback | `tests/unit/service/test_provider_fallback.py::test_a_failed_instances_own_text_never_reaches_the_caller` |
| T-441, T-470, T-475 | Existing tests of browser session caps, configuration validation of the service, retrieval, resolver and download sections, and the fallback from a failed layout provider, which no gate ran before, now run under I-G02 | `tests/unit/service/test_browser_sessions.py`, `tests/unit/config/test_service_config.py`, `test_retrieval_settings.py`, `test_resolver_config.py`, `test_browser_download_config.py`, `tests/unit/service/test_pdf_routing.py` |

The eight tools `test_mcp_lists_every_permitted_tool_and_answers_as_rest_does` calls answered: `document_media` completed; `web_read`, `web_find` and `web_links` `provider_unavailable` (the deployment has no HTML processor); `image_transform` and `image_ocr` `unsupported_capability` (the upload is a workbook); `browser_screenshot` and `operation_cancel` `not_found`. The test shows the MCP path and its parity with REST, not each tool's success.

### 1.3 Clearcote

PRP-006 allowed a bounded investigation of Clearcote's renderer hang on a trusted click (RETRIEVAL-VALIDATION §38). That record found that the same mouse events sent on a fresh CDP session never hung in 13 runs. The controller was changed to dispatch every action's input on a CDP session of its own, and the image rebuilt. The registered drive test (`tests/integration/browser/test_registered_alternatives.py::test_a_registered_alternative_drives_a_page`, Clearcote with interaction declared), run ten times in `grenslan:browser-alt` with the container flags of `scripts/alternative-browsers.sh`, passed 5 times. Three runs failed when the download action reported "the page the action led to could not be loaded". Two failed when the observation after the action ended at the reply deadline with "the browser session has ended", the earlier hang. The change does not make Clearcote drivable, so it was not kept. Clearcote stays configured not to declare `browser.interact`. T-454 is met by Brave Origin.

### 1.4 Live challenge markers (T-521)

Run from this host (residential connection) on 2026-12-19 with `scripts/challenge_markers_live.py`, one request per target, user agent naming Grenslan, under the procedure of RETRIEVAL-VALIDATION §26 (maintainer authorization 2026-12-19). Pages fetched are not kept in the repository.

- **Direct HTTP, candidates.** indeed.com answered 403 with `cf-mitigated: challenge` (Cloudflare's header found; the page was a customized one whose challenge platform is loaded by inline script, with none of the standard interstitial elements), and 200 later. g2.com and zoro.com answered 403 with DataDome's captcha page (`datadome.captcha`). homedepot.com, macys.com and kohls.com answered 403 with Akamai "Access Denied" block pages, correctly not marked: a block is not a challenge. The others answered 200 or 404.
- **Committed target list, both routes** (at `515bbfc`, 2026-12-19T22:08:47Z): over direct HTTP 7 targets matched their expected markers; zillow.com and indeed.com were not challenged at that time. The browser route could not run: the renderer used a removed worker interface, which `c136740` replaced.
- **Browser route after the rewrite.** zillow.com: the document answered 403 with PerimeterX's header (`perimeterx.header`) and the DOM showed `perimeterx.captcha` and the header, both expected. indeed.com: 403 "Blocked" (a Cloudflare block without `cf-mitigated`), not marked. macys.com and kohls.com 403 Access Denied, consumerreports.org 403 "Service Unavailable", not marked; homedepot.com and whitepages.com 200.
- **Not seen live.** No Akamai interstitial (Bot Manager challenge) and no Imperva challenge resource was met on any target, and Cloudflare's standard interstitial body markers were not met (only its header). Those markers remain shown by captured fixtures only (`tests/unit/retrieval/test_challenge_pages.py`).

### 1.5 Results

Branch `prp006-i01`, Python 3.15.2, this host (WSL2 on Windows, residential connection).

| Check | Command | Environment | Outcome |
|---|---|---|---|
| Browser gates and retrieval regression | `scripts/browser-gates.sh` at `393731b` (I-G02 added to its gates) | `grenslan:browser-test`, `--network none`, read-only, seccomp `docker/seccomp.json`; host for the retrieval and foundation gates | container 1254 passed, 1 skipped (runs only under the no-browser-sandbox profile), 37 min 40 s; fail-closed variant 1 passed. Reports `evidence/RETRIEVAL-GATES-2026-12-20.md` (R-G01 to R-G25 PASS except R-G24 FAIL: all 19 tests passed, but its manifest named a test this package renamed) and `evidence/FOUNDATION-GATES-2026-12-20.md` (F-G01 to F-G20 PASS) |
| R-G24 again, with its manifest corrected | `scripts/gate-evidence.sh --milestone retrieval --gate R-G24` with the container results imported | host and the same container results | PASS, 19 / 0 / 0, `evidence/RETRIEVAL-GATES-2026-12-20-partial.md` |
| I-G02 | `scripts/gate-evidence.sh --milestone integration --gate I-G02` with the container results imported, at `b79fdaa`, tree clean | host and the same container results | PASS, 168 / 0 / 0, `evidence/INTEGRATION-GATES-2026-12-20-partial-2.md` |
| I-G02 again, with the host name tests | the same, at `7cf6260`, tree clean | host and the same container results | PASS, 188 / 0 / 0, `evidence/INTEGRATION-GATES-2026-12-20-partial-3.md` |
| Clearcote drive with input on its own CDP session | the drive test ten times with interaction declared (§1.3) | `grenslan:browser-alt` | 5 passed, 5 failed; change not kept |
| Repository check | `scripts/check.sh -q` (lint, format, types, contract checks, unit and integration tests) | host | exit 0; 6800 passed, 415 skipped (browser runtime, live and slow tests run elsewhere), 26 min 21 s |
| Repository check after the host name change | `scripts/check.sh -q` at `7cf6260` | host | exit 0; 6820 passed, 415 skipped, 25 min 28 s |

The first container run stopped at collection: `tests/unit/service/test_dispatch.py` read `docs/contracts/TOOL_SCHEMAS.json` when imported, and the browser image mounts only the tests. It now reads the byte-identical packaged copy.

**Reconciled rows.** 28 rows moved from partial to verified (105 verified, 30 partial, 6 unverified of 141). Besides the rows of §1.2, rows whose remaining work later milestones had done were checked against the passing gate reports: T-432 (parser, OCR and layout workers, E-G08 and D-G08), T-449, T-452, T-453 (R-G16, R-G17), T-473 and T-493 (TC-062's mapping of error statuses, R-G03). T-470 cited `test_service_config.py` under F-G15, a file no gate ran; it now runs under I-G02. Still partial from I01's list: T-441 (no test shows the `max_concurrency` slots of the Tesseract OCR and PDF layout providers), T-481 (gate I-G05) and T-521 (§1.4). T-482, T-491, T-492 and T-495 belong to I05.

### 1.6 Limitations

- Fallback is per item of one call: an instance that failed is tried again by the next call. No instance health is learned from a fallback.
- Relationships are found only among the results one `web_search` retrieved; `possible_syndication` and `related` are never set.
- The live marker check depends on what the vendors served this host on one day; a later change of their pages is found only by running it again.
- Clearcote cannot be acted on through the controller (§1.3).
- The `max_concurrency` slots of the Tesseract OCR and PDF layout providers have no test (T-441).
- A cached search item keeps the short-text `extraction_failed` issue it was answered with, so a change of `retrieval.auto_render_max_text_chars` shows only on items fetched after it.

## 2. Reference image and operator distribution (I02, gate I-G03)

Criteria: T-384, T-435, T-436, T-445, T-447, T-448, T-449, T-465, T-466, T-473, T-474, T-477, T-478, T-503 (PRP-006 §5 I02). Decisions: AD-414 (packaging and operation), Revision 36 (PC-019: a private CA for direct retrieval), maintainer ruling of 2026-12-20 (encrypted configuration backup). Gate manifest: `tests/integration-gates.toml`, I-G03.

### 2.1 What was added

- **Configuration backup, restore and upgrade check** (T-447; `config/backup.py`, `grenslan config backup|restore`; SERVICE-CONFIGURATION D10). One archive holds both configuration files and every file they name, the secrets directory included, encrypted with AES-256-GCM under an scrypt key from the operator's passphrase; a damaged archive or a wrong passphrase is reported and writes nothing. `check-config` and `serve` name each file whose `config_version` the release does not read, before any other problem, which is the upgrade check.
- **A private CA for direct retrieval** (Revision 36, PC-019; `retrieval/http.py`). `adapter_settings.private_ca_ref` names a CA bundle in the secrets directory, trusted beside the public roots; the instance reads it when it initializes and is `unavailable`, retrieving nothing, if it cannot. It grants no destination.
- **Deployment profiles** (T-473, T-474; `examples/profiles/`): offline, connected, restricted and internal-only provider files, each validated by `tests/unit/config/test_example_profiles.py` and run in the image by `docker/profiles-test.sh`.
- **Offline image build** (T-473, T-474; `scripts/offline-bundle.sh`, `scripts/offline-build.sh`). Every download the build makes can come from a bundle fetched in advance; the image then builds with `--network none` and the base images by local tag, and every lock, hash, commit and digest is checked again.
- **Image tests**: `docker/profiles-test.sh`, `docker/operations-test.sh` (backup and restore, upgrade check, damaged configuration, graceful shutdown, no database server) and `docker/offline-build-test.sh`, beside the earlier `smoke-test.sh`, `container-replacement-test.sh`, `certificate-restart-test.sh` and `offline-install-test.sh`, which I-G03 now runs against the release image.
- **Operator documentation**: `docker/README.md` (profiles, building offline, backup, upgrade, rollback, shutdown, platforms).

### 2.2 No database (T-435)

The image includes no database server: no PostgreSQL, MySQL or MariaDB package or executable and no PostgreSQL driver (`docker/operations-test.sh`). Configuration is the only state a deployment keeps, so T-435's condition, a reference PostgreSQL included, does not arise.

### 2.3 Results

Branch `prp006-i02`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64).

| Check | Command | Environment | Outcome |
|---|---|---|---|
| Profiles in the image | `docker/profiles-test.sh grenslan:gate` | image built from the working tree with the private CA change | 13 / 13 PASS. The first runs found the internal-only retrieval failing TLS verification, which led to Revision 36, and two client mistakes (the scope refusal's code, the text representation) |
| Operations in the image | `docker/operations-test.sh grenslan:gate` | same image | 17 / 17 PASS after two test fixes: a passphrase file whose name collided with a work directory, and a fixed sleep replaced by `docker wait` |
| Offline image build | `docker/offline-build-test.sh grenslan:gate` | bundle fetched here (1.3 GB), build with `--network none` | 4 / 4 PASS, 38 min 38 s: the offline image installs exactly the connected build's Debian packages, Python packages, SearXNG commit and model files |
| I-G03 | `scripts/gate-evidence.sh --milestone integration --gate I-G03` at `5fbfcea`, tree clean | host and `grenslan:gate` built by the run | PASS, 41 / 0 / 0, all 7 image tests PASS, 58 min, `evidence/INTEGRATION-GATES-2026-12-20-partial-4.md` |
| Repository check | `scripts/check.sh -q` with the ledger rows applied | host | exit 1: 6860 passed, 1 failed, 415 skipped, 26 min 45 s. The failure was `tests/unit/test_acceptance_status.py`: three rows cited only docker scripts, and each row must name a test path; they now cite the I-G03 manifest that runs them, and that file passes (3 passed). Nothing else changed after the run |

**Reconciled rows.** Twelve rows became verified (117 verified, 21 partial, 3 unverified of 141): T-384, T-435, T-436, T-445, T-447, T-448, T-465, T-466, T-474, T-477, T-478 and T-503. T-449 and T-473 were already verified.

### 2.4 Limitations

- Validated only on Docker Engine 29.8.2 under WSL2, x86-64. Linux arm64 (T-468), Docker Desktop on Windows and macOS (T-469), rootless Docker and AppArmor enforcement are not validated (maintainer ruling 2026-12-19).
- The internal-only profile was run against stand-ins for an organization's SearXNG and site (`docker/internal_stub.py`), not a real deployment of either.
- The bundle's integrity in transit is detected by its `SHA256SUMS` files; its authenticity rests on the channel that carries it, as the source tree's does.
- The connected and restricted profiles were checked for registration and refusal of unlisted destinations on an internal network; their public engines were not queried.

## 3. Python SDK and consumer CLI (I03, gate I-G04)

Criteria: T-385, T-483, T-502 (PRP-006 §5 I03). Decisions: AD-367, AD-428, TC-002; maintainer ruling of 2026-12-19 (one image, no separate client package). Specification: `docs/implementation/CLIENTS.md`. Gate manifest: `tests/integration-gates.toml`, I-G04.

### 3.1 What was added

- **The SDK** (`src/grenslan/client/`). `Client` and `AsyncClient` call any tool, wait for asynchronous operations, upload files, download artifacts into place only when their length and both digests match, and release them. Each call answers with the envelope as the service sent it; only a missing answer raises (connection, certificate, refused credential, an answer that is not Grenslan's). The client imports nothing from the service.
- **Transport.** HTTPS only, TLS 1.3 with the hybrid groups, verified against the profile's CA or the system store, with no way to turn verification off and no fallback. No redirects or proxy settings from the environment; artifact downloads only from the service's own origin.
- **Profiles.** A TOML client file, arguments or `GRENSLAN_URL`, `GRENSLAN_TOKEN`, `GRENSLAN_TOKEN_FILE` and `GRENSLAN_CA_FILE`. A token comes from an owner-only file or a variable and is refused in the client file. The service ignores these client variables.
- **Consumer CLI.** `grenslan call`, `tools`, `upload`, `artifact get|release` and `operation status|results|cancel|wait`, printing the envelope as JSON; exit 0 for completed or partial, 1 for another outcome, 2 for usage, 3 when no answer came.
- **Dependency.** `httpx2` 2.16.2 (BSD-3-Clause), installed with the MCP SDK already, is now declared directly.
- **Documentation.** README, `docs/guides/CLIENT-INTEGRATION.md` §13 and `docker/README.md` (client test).

### 3.2 Results

Branch `prp006-i03`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64).

| Check | Command | Environment | Outcome |
|---|---|---|---|
| SDK and CLI tests | `pytest tests/unit/client tests/integration/clients/test_sdk.py tests/unit/test_cli.py tests/unit/config` | host | 390 passed |
| Consumer CLI in the image | `docker/client-test.sh grenslan:gate` | image built from the working tree | 8 / 8 PASS after one test fix: the downloaded file is owner-only for the probe's uid, so it is now compared as that uid |
| I-G04 | `scripts/gate-evidence.sh --milestone integration --gate I-G04` at `d2ba05c`, tree clean | host and `grenslan:gate` built by the run | PASS, 26 / 0 / 0, image client test PASS, 11 min 25 s, `evidence/INTEGRATION-GATES-2026-12-20-partial-5.md` |
| Repository check | `scripts/check.sh -q` with the ledger rows applied | host | exit 0; 6887 passed, 415 skipped, 27 min 10 s |

A review before the gate found that a client file without a `default` profile stopped a client given its URL and token as arguments; it now does so only when a profile is named (`d2ba05c`).

**Reconciled rows.** T-483 and T-502 became verified (119 verified, 20 partial, 2 unverified of 141). T-385 stays partial (§3.3).

### 3.3 Limitations

- The SDK does not retry; retryable issues and 429 or 503 refusals are the caller's to retry.
- MCP is not wrapped; an MCP host uses its own MCP client.
- T-385 stays partial until the four interfaces are compared against the built image (I05).

## 4. Transport and interoperability (I04, gate I-G05)

Criteria: T-481, T-499, T-500, T-501, T-517 (PRP-006 §5 I04, §3.6). Decisions: AD-365, AD-428 (Revision 34), the hybrid TLS decisions of AGENTS.md §5. Gate manifest: `tests/integration-gates.toml`, I-G05.

### 4.1 What was added

- **Image test** `docker/transport-test.sh` with `docker/transport_client.py`, run by I-G05 as an external check. Inbound, once with an enterprise-style CA chain and once with `grenslan tls new`: MCP discovery and calls, REST, uploads, the artifact route and `resources/read` over TLS 1.3 with X25519MLKEM768; plaintext to each path, TLS 1.2, a classical-only client, an untrusting client and the HTTP+SSE transport get no answer. Outbound: `docker/internal_stub.py` now takes the groups to offer and logs the group of each connection.
- **In-process tests** that the artifact route and MCP `resources/read` answer nothing over plaintext HTTP.
- **Client requirements** for MCP clients and privately trusted certificates in `docs/guides/CLIENT-INTEGRATION.md` §1.
- No service code changed: every path already behaved as required, and Chromium and SearXNG's client already offer the hybrid group, so Grenslan sets nothing for them.

### 4.2 Outbound key exchange in the image

| Client | Server supporting X25519MLKEM768 | Server with classical groups only |
|---|---|---|
| Direct retrieval (`OutboundClient`) | X25519MLKEM768 | x25519 |
| Browser (confined Chromium) | X25519MLKEM768 | x25519 |
| SearXNG's outbound client (curl_cffi, Chrome client identity) | X25519MLKEM768 | x25519 |

Groups as the servers logged them. SearXNG is measured through `searx.network.client.new_client`, built as the settings Grenslan generates build it (HTTPS only, HTTP/1.1, verification on, default client identity), rather than a live search: its engines reach fixed public hosts the test network cannot route to, and the proxy between SearXNG and those hosts tunnels TLS without terminating it.

### 4.3 MCP revision

Checked on 2026-12-20: **2026-07-28** is still the current stable MCP revision (https://modelcontextprotocol.io/specification/2026-07-28; https://blog.modelcontextprotocol.io/posts/2026-07-28/). The Python SDK's latest release is **2.4.0** (2026-12-18), which adds an OAuth client, provisional Agent Skills and extension points and Python 3.15 support; its release notes name no fix to anything Grenslan uses. Grenslan stays on `mcp` 2.3.0, which implements the revision.

### 4.4 Results

Branch `prp006-i04`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64), image built from the branch.

| Check | Command | Outcome |
|---|---|---|
| Transport test | `docker/transport-test.sh grenslan:gate` | 13 / 13 PASS after test fixes only: two path collisions in the script, the capability list holding features beside tools, and OpenSSL naming the classical group `x25519` |
| Plaintext tests | `pytest tests/integration/ingress/test_artifacts_http.py tests/integration/ingress/test_artifacts_mcp.py -k plaintext` | 2 passed |
| Profiles regression | `docker/profiles-test.sh grenslan:gate` (the internal server's log line gained the group) | 13 / 13 PASS |
| I-G05 | `scripts/gate-evidence.sh --milestone integration --gate I-G05` at `d0fe1f6`, tree clean | PASS, 10 / 0 / 0, image transport test PASS, 5 min 54 s, `evidence/INTEGRATION-GATES-2026-12-20-partial-6.md` |
| Repository check | `scripts/check.sh -q` with the ledger rows applied | exit 0; 6889 passed, 415 skipped, 27 min 15 s |

**Reconciled rows.** T-481, T-499, T-500, T-501 and T-517 became verified (124 verified, 15 partial, 2 unverified of 141).

### 4.5 Limitations

- The bundled SearXNG's live engine traffic is not measured (§4.2); I06's network inspection of SearXNG's outbound traffic (T-479) observes it.
- Measured on this host only (Docker on WSL2, x86-64).

## 5. Independent consumers and isolation (I05, gate I-G06)

Criteria: T-385, T-420, T-450, T-475, T-482, T-491, T-492, T-494, T-495 (PRP-006 §5 I05, §3.4). Decisions: AD-367, AD-428, AD-435, TC-048. Gate manifest: `tests/integration-gates.toml`, I-G06.

### 5.1 What was added

- **Image test** `docker/consumers-test.sh` with `docker/consumers_client.py`, run by I-G06 as an external check. The service runs with the internal-only profile beside an internal SearXNG and site, and three application credentials (qor, mnemosyne, zygos, standing for the QOR-like, Mnemosyne-like and Zygos-like clients of §3.4) that name their users.
  - *Equivalence:* `capabilities_get`, `web_search`, `web_open`, `web_find`, `document_read`, `document_find`, `image_inspect`, `image_ocr` and `artifact_get` over MCP (official SDK), plain REST, the Grenslan SDK and the `grenslan` CLI give the same envelopes, apart from request and operation IDs, times, cursors and artifact IDs; an upload comes back byte for byte through the HTTPS route, `resources/read`, the SDK and the CLI.
  - *Isolation:* users alice and bob of each application, all with agent `researcher` and instance `1`, search, open a result, find text in it, download its original, upload a document and read it asynchronously, concurrently, with no inference configured. Each then tries all five other contexts' operations (status, results, cancel) and artifacts (download, `resources/read`, release) and gets exactly what an unknown one gets; its own results and artifacts stay readable until it releases them.
- **In-process test** `tests/integration/ingress/test_oauth_artifacts.py`: access tokens from two applications' identity providers, for users of the same name, keep artifact downloads, `resources/read` and releases to the token's application and user.
- No service code changed.

### 5.2 Results

Branch `prp006-i05`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64), image built from the branch.

| Check | Command | Outcome |
|---|---|---|
| Consumers test | `docker/consumers-test.sh grenslan:gate` | 6 / 6 PASS (45 equivalence and 349 isolation assertions) after one comparison fix: a search constraint names the time of its live observation inside its text |
| OAuth artifacts | `pytest tests/integration/ingress/test_oauth_artifacts.py` | 1 passed |
| I-G06 | `scripts/gate-evidence.sh --milestone integration --gate I-G06` at `2d282be`, tree clean | PASS, 1 / 0 / 0, image consumers test PASS, 3 min 52 s, `evidence/INTEGRATION-GATES-2026-12-20-partial-7.md` |
| Repository check | `scripts/check.sh -q` with the ledger rows applied | exit 0; 6890 passed, 415 skipped, 25 min 19 s |

**Reconciled rows.** T-385, T-420, T-450, T-482, T-491, T-492, T-494 and T-495 became verified (132 verified, 7 partial, 2 unverified of 141). T-475 was already verified (I-G02).

### 5.3 Limitations

- The applications are this repository's independent clients (§3.4); no QOR integration run was supplied.
- The browser route is not part of the concurrent isolation run; browser session isolation is covered by R-G06, R-G07 and R-G11.

## 6. Platform, licensing and conformance (I06, gates I-G07 and I-G08)

Criteria: T-441, T-460, T-467, T-468, T-469, T-476, T-479, T-480, and the full ledger for I-G08 (PRP-006 §3.2, §5 I06, §7). Decisions: AD-414, AD-428, AD-433, and the licensing guardrails of the decision register. Gate manifest: `tests/integration-gates.toml`, I-G07 and I-G08.

### 6.1 What was added

- **Component inventory** (`packaging/inventory.py`, run by `docker/Dockerfile`). The build writes `/usr/share/doc/grenslan/INVENTORY.md`: every Python distribution of the service and SearXNG environments with its version and license, SearXNG's commit, every layout model file with its repository, path, revision, SHA-256 and license, and every Debian package with its version and source package. The build fails if a model file does not match its pin in `src/grenslan/extraction/layout_models.json` or a Debian package has no `/usr/share/doc/PACKAGE/copyright`. `docker/NOTICE.md` lists the inventory.
- **Notices test** `docker/notices-test.sh` with `docker/notices_check.py`, run as root inside the image with no network. It checks the inventory against the installed Python and Debian packages and their license and copyright files, the browser and Tesseract packages, every model file against its pin and NOTICE.md's naming of its license, SearXNG's source at the inventory's commit, and NOTICE.md's statement of where every component's source is; then that the repository README links the license, the notices, the dependency inventory, the release notes and both `fetch-sources.sh` tools.
- **SearXNG traffic inspection** `docker/searxng-traffic-test.sh`. The service runs with the connected profile on Docker's default bridge; a throwaway capture image (Debian's tcpdump and tshark) shares its network namespace and records every packet while two web searches go to the bundled SearXNG from inside the service container over loopback. The capture is then checked: DNS questions and TLS server names name only the hosts of SearXNG's network scope (`html.duckduckgo.com`, `search.brave.com`), and each was reached; every connection is to port 443 of an address those names resolved to; no plaintext HTTP and no UDP but DNS; the query's words appear nowhere in clear text. The engines may refuse a host that searches often; the search check accepts an engine's own refusal reported by Grenslan, since what is inspected is the traffic.
- **Core run on the evidence host** `docker/core-test.sh`: the smoke, profiles, operations, container replacement, certificate restart, client, transport and consumers tests of one image, in sequence, with the host and image ID.
- **Concurrency of the OCR and layout providers** (T-441): `tests/unit/extraction/test_tesseract_provider.py` and a test in `tests/unit/extraction/test_layout_provider.py` start six requests on a provider whose `max_concurrency` is two and observe at most two at once.
- **Conformance checks** (I-G08) in `tests/unit/test_acceptance_status.py`: besides one row per adopted criterion with its text and evidence for every verified or partial row, the only open rows are the recorded conditions (T-468, T-469 under PRP-006 §3.2; T-521's challenges never met live), and every test, script and gate report the ledger cites exists (595 paths and 217 report citations at the time of writing).
- **Release notes** `RELEASE-NOTES.md` (prepared, not released) with the support limits and the unvalidated platforms; README status, licensing links and platform statement; `INTEGRATION-HANDOFF.md`.
- **Provider start-up allowance** (Revision 37, PC-010). `ProviderSet` bounds an instance's initialization by the longer of its operation deadline and a start-up allowance the provider declares (`StartupBounded` in `src/grenslan/providers/contract.py`); health checks keep the instance's deadline. The bundled SearXNG declares its `startup_timeout_ms` plus 15 s (`src/grenslan/searxng/bundled.py`); an external instance declares none. Tests: `tests/unit/providers/test_provider_lifecycle.py`, `tests/unit/searxng/test_searxng_provider.py`.
- **Browser update.** Debian's security archive replaced the pinned `chromium-headless-shell` 156.0.8078.149-1~deb13u1 with 156.0.8078.159-1~deb13u1 while this package was validated, which broke the online image build. The Dockerfile pin, the browser manifest's SHA-256, `packaging/debian/packages.lock` and `sources.lock` follow it (`DEPENDENCIES.md`).
- **Gate evidence detail.** An external portion's detail in a gate report names every check it printed as failed, not only its last line (`scripts/gate_evidence.py`, `tests/unit/test_gate_evidence.py`).


### 6.2 Results

Branch `prp006-i06`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64), image built from the branch.

| Check | Command | Outcome |
|---|---|---|
| Notices test | `docker/notices-test.sh grenslan:gate` | PASS: 43 checks in the image, and the README links |
| SearXNG traffic | `docker/searxng-traffic-test.sh grenslan:gate` | PASS after two fixes to the test itself: the service file's operation lifetime was below the configuration's minimum, and tcpdump in the capture container needed `-Z root` to write its file. Both engines refused the searches (Brave: rate limit; DuckDuckGo: CAPTCHA), and Grenslan answered `failed` naming each refusal; 131 packets captured, DNS and TLS only for the two engine hosts |
| Concurrency tests | `pytest tests/unit/extraction/test_tesseract_provider.py tests/unit/extraction/test_layout_provider.py` | 16 passed |
| I-G07 | `scripts/gate-evidence.sh --milestone integration --gate I-G07` at `3387b94`, tree clean | PASS, 2 / 0 / 0, notices, core (all 8 tests) and traffic PASS, 39 min, `evidence/INTEGRATION-GATES-2026-12-20-partial-8.md` |
| Ledger checks | `pytest tests/unit/test_acceptance_status.py` | 5 passed |
| Repository check | `scripts/check.sh -q` with the ledger rows applied | exit 0; 6894 passed, 415 skipped, 28 min 12 s |

**Full integration run.** `scripts/gate-evidence.sh --milestone integration` at `8845d2d`, tree clean, 231 min, `evidence/INTEGRATION-GATES-2026-12-20.md`: I-G01, I-G04, I-G05, I-G06 and I-G08 PASS; I-G02 NOT RUN, since the browser-lab results are imported by `scripts/browser-gates.sh`; I-G03 and I-G07 FAIL. The causes:

- *Offline image build* (I-G03): the pinned browser package had left Debian's archive. Fixed by the browser update above.
- *SearXNG traffic* (I-G07): under host load the bundled SearXNG did not finish starting within its instance's 10 s operation deadline, and the provider stayed `unavailable (timeout)` until a restart. Reproduced with the service container limited to 0.3 CPU. Fixed by Revision 37; with the same limit the traffic test then passed (190 packets, DNS and TLS only for the two engine hosts).
- *Deployment profiles and container replacement* (I-G03) failed in that run and passed when run alone.

**Re-run at the fixed code.**

| Check | Command | Outcome |
|---|---|---|
| Browser lab, retrieval and foundation gates | `scripts/browser-gates.sh` at `619f928` | PASS: 1396 passed, 1 skipped in the container, the no-browser-sandbox run passed; R-G01 to R-G25 and F-G01 to F-G20 PASS, 103 min, `evidence/RETRIEVAL-GATES-2026-12-21.md`, `evidence/FOUNDATION-GATES-2026-12-21.md` |
| I-G02 to I-G08 | `scripts/gate-evidence.sh --milestone integration --gate I-G02 … --gate I-G08` with the browser-lab results imported, at `2f34903` (the code of `619f928`) | I-G02, I-G04, I-G05, I-G06, I-G07 and I-G08 PASS; I-G03 FAIL on one check of the deployment profiles, every other portion PASS (the offline build included); 124 min, `evidence/INTEGRATION-GATES-2026-12-21-partial.md` |
| I-G03 | `scripts/gate-evidence.sh --milestone integration --gate I-G03` at `60a9d92` | PASS, 41 / 0 / 0, every portion PASS, 36 min, `evidence/INTEGRATION-GATES-2026-12-21-partial-2.md` |

I-G01 stands on the run at `8845d2d`; the code it covers did not change after it except for the provider start-up allowance and the browser package, which the retrieval, foundation and I-G02 to I-G08 runs above cover.

The profiles test's failing check was not named in its report (the cause of the gate evidence change above). Run alone it passed, and it passed with each service container limited to 0.4 CPU. At 0.15 CPU the browser worker of the connected and restricted profiles did not start within its 30 s start-up bound, and `browser_session_create` was `unavailable`; the offline profile's PDF read then exceeded its request deadline. Both are the configured bounds acting under starvation; the host's load average was between 5 and 8 on 16 processors during the gate run, partly from work outside this validation.

**Reconciled rows.** T-441, T-460, T-467, T-476, T-479 and T-480 became verified. T-468 and T-469 stay unverified under PRP-006 §3.2, and T-521 stays partial for the challenges not met live (138 verified, 1 partial, 2 unverified of 141).

### 6.3 Limitations

- The live traffic inspection shows where SearXNG's traffic goes, not that the engines answer: both refused this host on the day.
- The core run covers the built image's own tests on one host; it repeats no gate already recorded.
- When this package was validated, a provider that did not finish initializing within its bounds stayed `unavailable` until the service restarted, and health was checked at start-up only. Revision 38 adds recurring checks that initialize such an instance again (§7).
- On a heavily loaded host the browser worker's start can exceed its 30 s start-up bound, which was fixed in `WorkerSettings` (`src/grenslan/browser/worker.py`) and not an operator setting, leaving the browser instance `unavailable` until a restart. Revision 38 makes it the adapter setting `startup_timeout_ms` (§7).

## 7. Provider recovery (Revision 38, gates F-G15, R-G06 and I-G03)

Criterion: T-525. Contract: PC-010 as amended by Provider Contract revision 25. Proposal: `PROPOSAL-PROVIDER-RECOVERY.md` (not in this repository, [`README.md`](README.md)), approved by the maintainer on 2026-12-23. Gate manifest: `tests/integration-gates.toml`, I-G03.

### 7.1 What was added

- **Recurring provider checks** (`ProviderSet.check` and `keep_checking` in `src/grenslan/providers/runtime.py`, started by `src/grenslan/server/runner.py`). Every `health.check_interval_ms` (default 60 s; 0 turns the checks off) each enabled instance gets one lifecycle call: a serving instance is asked for its health; an instance that stopped serving gets one more health check and is then initialized again; an instance whose initialization failed is initialized again, at a wait that doubles from the interval up to `health.max_retry_interval_ms` (default 10 min) and starts over once it has served. Retries never stop. Each call keeps the bound it has at start-up, an instance never has two calls at once, a failure that repeats with the same reason is logged at debug level, and a recovery is logged. The checks are canceled before providers shut down.
- **Configuration** `health` in `docs/contracts/PROVIDER_CONFIG_SCHEMA.json` and `src/grenslan/config/provider_config.py`; operator documentation in `SERVICE-CONFIGURATION.md` §7n, `examples/providers.yaml` and `docker/README.md`.
- **Repeatable initialization.** The Provider Contract states that `initialize()` may be called again before `shutdown()`. The bundled SearXNG stops a process left by an earlier start before starting one; the SearXNG transports, the discovery fetcher and the intelligence transport close an earlier client first; the browser provider removes an earlier copy of its private CA.
- **Browser start-up limit.** The browser adapter setting `startup_timeout_ms` (default 30000, 1000 to 600000) replaces the fixed 30 s, and the provider declares a start-up allowance derived from it and the number of probe workers (`src/grenslan/browser/provider.py`).
- **Recovery test of the image** `docker/recovery-test.sh`: the connected profile with a 5 s check interval; every SearXNG process in the container is killed; the test waits for the provider to be reported unavailable and then for it to serve again, and checks that the container was never restarted.

### 7.2 Results

Branch `provider-recovery`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64), image built from the branch.

| Check | Command | Outcome |
|---|---|---|
| Browser lab, retrieval and foundation gates | `scripts/browser-gates.sh` at `6d47251`, tree clean | PASS: 1403 passed, 1 skipped in the container, the no-browser-sandbox run passed; R-G01 to R-G25 and F-G01 to F-G20 PASS, `evidence/RETRIEVAL-GATES-2026-12-23.md`, `evidence/FOUNDATION-GATES-2026-12-23.md` |
| I-G03 | `scripts/gate-evidence.sh --milestone integration --gate I-G02 --gate I-G03` at `186ef8d` (the code of `6d47251`), tree clean | I-G03 PASS, 54 / 0 / 0, every portion PASS, provider recovery and the offline build included; I-G02 NOT RUN there, since the browser-lab results were not imported; `evidence/INTEGRATION-GATES-2026-12-23-partial.md` |
| I-G02 | `scripts/gate-evidence.sh --milestone integration --gate I-G02` with the browser-lab results imported, at `ef5328f` (the same code), tree clean | PASS, 194 / 0 / 0, `evidence/INTEGRATION-GATES-2026-12-23-partial-2.md` |
| Repository check | `scripts/check.sh -q` at `44d201a` | exit 0; 6933 passed, 416 skipped, 25 min 5 s |
| AppArmor profile | `python3 docker/apparmor.py --check` | exit 0: the shipped profile matches its generator (the profile itself has never been loaded or enforced, §2.4) |
| I-G08 | `scripts/gate-evidence.sh --milestone integration --gate I-G08` at `44d201a`, tree clean | PASS, `evidence/INTEGRATION-GATES-2026-12-23-partial-3.md` |

In the recovery test the provider went from `ready` to `unavailable` about 8 s after its processes were killed and was serving again about 12 s later.

**Reconciled rows.** T-525 is verified (139 verified, 1 partial, 2 unverified of 142). T-468, T-469 and T-521 are unchanged.

### 7.3 Limitations

- I-G01 and I-G04 to I-G07 stand on the runs of §6.2; they were not repeated at this code.
- The image test covers the bundled SearXNG. Recovery of the browser, intelligence and discovery providers is shown by repeated initialization in tests, not by stopping their backends in the image.
- The live engines refused this host's searches during the recovery test, as in the traffic test (§6.3); an answer naming the refusal counts there as the provider serving.
- A provider whose cause of failure lasts is retried for as long as the service runs; the operator sees it in the capabilities report and the log, not through an alert.

## 8. Live search engines and browser identity (Revision 39, gates R-G05 and I-G07)

Criterion: T-526. Contract: PC-028 as amended by Provider Contract revision 26. Proposal: `PROPOSAL-BROWSER-IDENTITY.md` (not in this repository, [`README.md`](README.md)), approved by the maintainer on 2026-12-23. Gate manifests: `tests/retrieval-gates.toml`, R-G05; `tests/integration-gates.toml`, I-G07.

### 8.1 What was found

Searches from the evidence host, the host a deployment would run on, came back empty. The address itself was not refused: an ordinary Chrome on the host received 10 results from DuckDuckGo and 20 from Brave. Two clients were refused.

- **SearXNG's client.** DuckDuckGo answered it with a CAPTCHA page and Brave with HTTP 429. Bing and Yahoo answered it every time; Google answered some requests and refused others with HTTP 429, with HTTP/2 on and off alike.
- **The browser provider.** The reference engine named itself `HeadlessChrome` in its user agent and client-hint brands and reported `navigator.webdriver` true, and the start-up probe refused any profile that set a Chrome user agent. With that identity DuckDuckGo returned its refusal page (HTTP 418), Brave HTTP 429 and Google HTTP 429; Bing answered.

### 8.2 What was added

- **Engines of the example profiles.** `examples/providers.yaml` and the connected and restricted profiles list `bing`, `yahoo` and `google` and allow `www.bing.com`, `search.yahoo.com` and `www.google.com`. `docker/smoke-test.sh` and `docker/searxng-traffic-test.sh` check those engines and hosts.
- **HTTP/2 for SearXNG's outgoing requests** (`src/grenslan/searxng/settings.py`). SearXNG presents a browser's TLS fingerprint; HTTP/1.1 alone is inconsistent with it.
- **Desktop identity** (`BrowserProfile.identity`, `desktop` by default, `engine` to opt out; `src/grenslan/browser/profiles.py`, `controller.py`, `provider.py`). A desktop profile presents the engine as a desktop Chrome of the engine's own major version on Linux: the user agent, the client-hint brands and platform, `navigator.webdriver` false, and the matching request headers, in the page, its frames and its dedicated workers. An engine that names no headless product keeps its own brands. The start-up probe refuses a profile whose observed identity differs. The direct HTTP route keeps `grenslan/<version>`. The challenge policy (AD-436) is unchanged: `refuse` is the default and CAPTCHA puzzles are never solved.
- **Operator documentation** in `SERVICE-CONFIGURATION.md` ("Browser identity"), `examples/providers.yaml` and `RELEASE-NOTES.md`.

### 8.3 Results

Branch `search-engines`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64), images built from the branch.

| Check | Command | Outcome |
|---|---|---|
| Live searches through the image | `docker/searxng-traffic-test.sh` on an image built from `b3458eb` | PASS; two live searches completed with 10 results each; SearXNG's traffic went only to the three listed hosts |
| Live pages through the confined browser provider | the provider with a default (desktop) profile, run by hand against three search engines | DuckDuckGo 10 results, Brave 18; Google HTTP 429 in that run after answering with 10 results earlier the same day |
| Browser lab, retrieval and foundation gates | `scripts/browser-gates.sh` at `4cacf54`, tree clean | 1440 passed, 1 skipped in the container, the no-browser-sandbox run passed; R-G02 to R-G25 PASS, R-G05 43 / 0 / 0. **R-G01 FAIL**: F-G01 and F-G17 failed because `docker/smoke-test.sh` still named the engines and host the example profile no longer lists; `evidence/RETRIEVAL-GATES-2026-12-23-2.md`, `evidence/FOUNDATION-GATES-2026-12-23-2.md` |
| R-G01 after the smoke test named the listed engines and host | `scripts/gate-evidence.sh --milestone retrieval --gate R-G01` at `0a1bae5`, tree clean | PASS; F-G01 to F-G20 PASS; `evidence/RETRIEVAL-GATES-2026-12-23-partial.md`, `evidence/FOUNDATION-GATES-2026-12-23-3.md` |
| I-G02, I-G03, I-G07 | `scripts/gate-evidence.sh --milestone integration --gate I-G02 --gate I-G03 --gate I-G07` with the browser-lab results imported, at `4511c80`, tree clean | I-G02 PASS, 194 / 0 / 0; I-G03 PASS, 54 / 0 / 0, every portion PASS; I-G07 PASS, 2 / 0 / 0, the inspection of SearXNG's live traffic included; `evidence/INTEGRATION-GATES-2026-12-23-partial-4.md` |
| Repository check | `scripts/check.sh -q` on the code of `4511c80` | exit 0; 6968 passed, 419 skipped, 25 min 16 s |
| AppArmor profile | `python3 docker/apparmor.py --check` | exit 0: the shipped profile matches its generator (the profile itself has never been loaded or enforced, §2.4) |
| I-G08 | `scripts/gate-evidence.sh --milestone integration --gate I-G08` at `a478267`, tree clean | PASS, `evidence/INTEGRATION-GATES-2026-12-24-partial.md` |

The only change between `4cacf54` and `0a1bae5` outside evidence files is `docker/smoke-test.sh`; R-G02 to R-G25 were not repeated after it.

**Version 0.1.0.** The package version, the lock file and the provider manifests were then changed from `0.1.0.dev0` to `0.1.0`, with the release wording of the README, the release notes and the handoff. At that change `scripts/check.sh -q` exited 0 (6968 passed, 419 skipped, 25 min 25 s) and I-G08 was run again (`evidence/INTEGRATION-GATES-2026-12-24-partial-2.md`). The browser-lab, retrieval, foundation and other integration gates were not repeated at the changed version.

**Reconciled rows.** T-526 is verified (140 verified, 1 partial, 2 unverified of 143). T-468, T-469 and T-521 are unchanged.

### 8.4 Limitations

- Whether a live engine answers depends on the engine and on how many requests the address has sent. Google refused some requests from this host in every configuration tried. An engine's refusal is reported as an unresponsive engine, not as an empty result.
- The desktop identity covers what the browser states about itself. Canvas, graphics and font fingerprints, and the absence of a GPU, are the engine's own; a site that examines them can still tell the engine from a desktop browser. No change to them was built.
- The live checks were made from one address on one day and are not repeated by any gate except the traffic inspection of I-G07.
- I-G01 and I-G04 to I-G06 stand on the runs of §6.2; they were not repeated at this code.

## 9. Service health and credential output (Revision 40, gate I-G03)

Criteria: T-527 and T-528. Decision: AD-438. Contract: TC-064 of Tool Contract revision 26. Gate manifest: `tests/integration-gates.toml`, I-G03.

### 9.1 What was added

- **Health path** (`src/grenslan/server/health.py`, `app.py`, `runner.py`). `GET /health` on the consumer-facing HTTPS listener answers without a credential, after the ingress host and origin checks, with a status (`serving`, `starting` or `unavailable`) and whether search is served. A caller whose credential holds the `health` permission also receives each provider instance's name and state. An invalid credential is refused, never answered as healthy.
- **The `health` permission** (`src/grenslan/service/profiles.py`, `server/deployment.py`). It belongs to no tool profile and is held only by a credential that lists it.
- **`grenslan health`** (`src/grenslan/cli.py`). The command asks the running service over TLS 1.3 with a hybrid key exchange, accepts only the certificate the service file names, and exits 0 only when the status is `serving`.
- **Image health check** (`docker/Dockerfile`), which runs that command.
- **`grenslan credential new --json`**, which prints one JSON object with `token` and `token_sha256`.
- **Operator documentation** in `SERVICE-CONFIGURATION.md` (§4 and §4a), `docker/README.md` ("Health check") and `RELEASE-NOTES.md`.

### 9.2 Results

Branch `readiness`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64), image built from the branch.

| Check | Command | Outcome |
|---|---|---|
| R-G01 | `scripts/gate-evidence.sh --milestone retrieval --gate R-G01` at `075d6fb`, tree clean | PASS; `evidence/RETRIEVAL-GATES-2026-12-24-partial.md` |
| I-G02, I-G03 | `scripts/gate-evidence.sh --milestone integration --gate I-G02 --gate I-G03` with the browser-lab results imported, at `5356589`, tree clean | I-G02 PASS, 194 / 0 / 0; I-G03 PASS, 73 / 0 / 0, every portion PASS; `evidence/INTEGRATION-GATES-2026-12-24-partial-3.md` |
| Image smoke test (a portion of I-G03) | `docker/smoke-test.sh grenslan:gate` | PASS; inside the running container `grenslan health --json` printed `{"status":"serving","search":true}`, Docker reported the container `healthy`, and `credential new --json` printed one object whose digest matched its token |
| Repository check | `scripts/check.sh -q` on the code of `588abe0` | exit 0; 6987 passed, 419 skipped, 26 min 18 s |
| AppArmor profile | `python3 docker/apparmor.py --check` | exit 0: the shipped profile matches its generator (the profile itself has never been loaded or enforced, §2.4) |
| I-G08 | `scripts/gate-evidence.sh --milestone integration --gate I-G08` on the commit that records the rows above, tree clean | PASS, `evidence/INTEGRATION-GATES-2026-12-24-partial-4.md` |

The browser-lab results imported into the integration run are those of §8.3; the browser lab, R-G02 to R-G25, I-G01 and I-G04 to I-G07 were not repeated at this code.

**Publication.** The tree was then prepared for publication: development documents and superseded gate reports were removed, the README was rewritten and `SECURITY.md`, `CONTRIBUTING.md` and `NOTICE` were added ([`README.md`](README.md)). No code changed except two test docstrings. On that tree `scripts/check.sh -q` exited 0 (6987 passed, 419 skipped, 25 min 48 s) and I-G08 passed (`evidence/INTEGRATION-GATES-2026-12-24-partial-5.md`). No other gate was repeated.

**Reconciled rows.** T-527 and T-528 are verified (142 verified, 1 partial, 2 unverified of 145). T-468, T-469 and T-521 are unchanged.

### 9.3 Limitations

- The image health check was observed under Docker Engine on one host. No orchestrator's use of it was tested.
- `starting` is reported only while no instance serves and at least one has not finished its first initialization. The listener opens after that first initialization, so a caller normally meets a refused connection before it, not `starting`.
- The health answer says whether providers serve. It does not perform a search or a retrieval, so it does not show that a live engine or destination answers.

## 10. Browser traits, the full Chromium and error responses without a body (Revisions 41 and 42, gates R-G03, R-G05 and R-G06)

Criteria: T-529 and T-530. Contract: PC-028 as amended by Provider Contract revision 27 and PC-067 as amended by revision 28. Gate manifest: `tests/retrieval-gates.toml`, R-G05 and R-G06.

### 10.1 What was added

- **Fonts, screen and processor count** (Revision 41; `docker/Dockerfile`, `src/grenslan/browser/`). The image ships ordinary desktop fonts. A profile without a persona and without `identity: engine` reports a screen of 1920 by 1080 where its viewport fits within one and runs on at most eight processors, or on the number its `hardware_concurrency` names. Nothing is injected into pages.
- **The full Chromium** (`docker/Dockerfile`, `src/grenslan/browser/worker.py`). Debian's `chromium` 156.0.8078.159 replaces `chromium-headless-shell`. The worker's confinement and `docker/seccomp.json` are unchanged. The browser starts with a desktop user agent, with its component updater pointed at a closed loopback port so that it makes no update requests, and with `--disable-site-isolation-trials` so that frames of other sites stay readable through the page's session (`SERVICE-CONFIGURATION.md`, "Frames of other sites"). `RETRIEVAL-VALIDATION.md` records the earlier browser selection and is not rewritten.
- **Error responses without a body** (Revision 42; `src/grenslan/browser/controller.py`). The full browser shows an error page of its own for an error response that has no body. Such a navigation is answered with the response's address, status and Retry-After; the observation and the render that follow are of an empty document, and nothing of the browser's error page is returned, staged or published.
- **Lab pages** (`tests/integration/browser/`). Pages whose requests a test counts carry an empty icon link, since the full browser asks each site for a favicon.

### 10.2 Results

Branch `browser-traits`, Python 3.15.2, Docker Engine 29.8.2 on this host (WSL2 on Windows, x86-64), images built from the branch. Every network request of the browser lab went to a page served inside the lab container, which runs with `--network none`; no live search engine was contacted.

| Check | Command | Outcome |
|---|---|---|
| Browser lab | `scripts/browser-gates.sh` at `2963de7`, tree clean | 1452 passed, 0 failed, 1 skipped, 46 min 56 s |
| R-G01 to R-G25 | the same run | all PASS, R-G01 including the foundation gate run; R-G03 PASS, R-G05 PASS 52 / 0 / 0, R-G06 PASS 183 / 0 / 0; `evidence/RETRIEVAL-GATES-2026-12-25.md`, `evidence/FOUNDATION-GATES-2026-12-25.md` |
| I-G02, I-G03 | `scripts/gate-evidence.sh --milestone integration --gate I-G02 --gate I-G03` with the browser-lab results imported, at `7ddda70`, tree clean | I-G02 PASS, 194 / 0 / 0; I-G03 PASS, 73 / 0 / 0, every portion PASS; `evidence/INTEGRATION-GATES-2026-12-25-partial.md` |
| Repository check | `scripts/check.sh -q` on the code of `2963de7` | exit 0; 7009 passed, 422 skipped, 24 min 22 s |
| AppArmor profile | `python3 docker/apparmor.py --check` | exit 0: the shipped profile matches its generator (the profile itself has never been loaded or enforced, §2.4) |
| I-G08 | `scripts/gate-evidence.sh --milestone integration --gate I-G08` at `ac7be18`, the commit that records the rows above, tree clean | PASS, `evidence/INTEGRATION-GATES-2026-12-25-partial-2.md` |

**Measured in the lab run.** A default profile measured Arial, Times New Roman, Courier New, Liberation Sans, Noto Sans, Noto Sans CJK JP and DejaVu Sans, colored emoji, a screen of 1920 by 1080 and eight processors in a page and in a dedicated worker. A session of the full browser with one blank page took 1.3 s to create (median of five; 1.34 s at most) and held 1.02 GB of resident memory summed over 14 processes; the provider's start-up probe took 3.0 s. The image is 3.68 GB.

**Earlier run.** The gates were first run at Revision 41 with the headless shell (`evidence/RETRIEVAL-GATES-2026-12-24.md`). R-G01 failed there because one foundation test timed out while other work loaded the host; the run above supersedes it and R-G01 passes in it.

**Reconciled rows.** T-529 and T-530 are verified (144 verified, 1 partial, 2 unverified of 147). T-468, T-469 and T-521 are unchanged.

### 10.3 Limitations

- I-G01 and I-G04 to I-G07 were not repeated at this code. I-G07 exercised live search engines with the headless shell (§8); no live engine has been queried with the full browser.
- Lab tests that carry no gate marker, among them the tests of frames of other sites, are not part of the gate evidence. They were run apart from the gates on this code: 337 passed, 5 failed, 4 skipped. Two of the failures were start-up timeouts under load, and both tests passed when run alone. The other three were tests that could not write their measurement files in that helper run, and they passed in the gate run above.
- `--disable-site-isolation-trials` places frames of other sites in the page's renderer process. The worker's confinement, one browser per session and the egress proxy are what separate sessions; process separation between the sites of one page is not relied on.
- What a site concludes from the traits above was not tested. The renderer still reports software rendering (SwiftShader).

## 11. Version 0.1.1: the browser start-up allowance

Contract: PC-010 (`StartupBounded`), unchanged. The first launch of a desktop profile starts a browser only to read its version and its own identity, before the probe's browser. The start-up allowance the browser provider declares now counts that start (`src/grenslan/browser/provider.py`). Beyond that, 0.1.1 is the code of §10 with the version set and comments corrected.

Run at `108c330`, tree clean, Python 3.15.2, Docker Engine 29.8.2 (WSL2, x86-64):

| Check | Command | Outcome |
|---|---|---|
| Image | `docker build -f docker/Dockerfile -t grenslan:0.1.1 .` | built; reports version 0.1.1 |
| Container smoke test | `docker/smoke-test.sh grenslan:0.1.1` | all checks passed |
| Deployment profiles | `docker/profiles-test.sh grenslan:0.1.1` | all checks passed |
| Repository check | `scripts/check.sh -q` | exit 0; 7010 passed, 422 skipped, 25 min 2 s |

The browser lab (`scripts/browser-gates.sh`) and the milestone gates were not repeated for 0.1.1; their evidence is that of §10. The allowance is covered by unit tests and was not exercised on a host slow enough to need it.
