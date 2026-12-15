# Retrieval handoff (PRP-002)

This is the handoff for the retrieval milestone (PRP-002 §9). It summarizes what was built, how each part was validated, what remains open and what the next milestone needs. The details are in [`RETRIEVAL-VALIDATION.md`](RETRIEVAL-VALIDATION.md); the executed gate evidence is in [`evidence/RETRIEVAL-GATES-2026-12-14.md`](evidence/RETRIEVAL-GATES-2026-12-14.md), with the foundation rerun in [`evidence/FOUNDATION-GATES-2026-12-14.md`](evidence/FOUNDATION-GATES-2026-12-14.md); the status of every architecture acceptance criterion is in [`ACCEPTANCE-STATUS.md`](ACCEPTANCE-STATUS.md).

## 1. Outcome

One run of `scripts/browser-gates.sh` on 2026-12-14 (UTC), at commit `400e406` with a clean tree, on this WSL2 host (x86-64, Docker Engine 29.8.2, Python 3.15.2), ran every retrieval gate R-G01 to R-G25. 24 gates passed and R-G23 is NOT RUN. The browser gates ran in the browser test image with no network, a read-only root and Grenslan's seccomp profile (1 153 passed, 1 skipped), and the no-browser-sandbox variant failed closed as required (1 passed). R-G01 reran the foundation milestone, which is demonstrated again with all 20 gates passing, including the container smoke test, certificate replacement and the offline installation. R-G22 includes the new container replacement check.

A second run on 2026-12-14, with the alternative browsers (`evidence/RETRIEVAL-GATES-2026-12-14-2.md`, RETRIEVAL-VALIDATION §38), again passed 24 gates, with R-G23 NOT RUN on T-460 alone.

**Milestone gate demonstrated: no.** The one reason is R-G23, which stays NOT RUN:

- T-454, T-462 and T-524, the alternative browsers and personas, were evaluated on 2026-12-14 (R01.4, RETRIEVAL-VALIDATION §37 and §38): Brave Origin and Clearcote's open build run through the registered provider, sandboxed and egress-confined, and their R-G23 tests pass, except that Clearcote's pages cannot be acted on (§38). R-G23 holds none of them.
- T-460 needs the browser redistribution review, gap G11 (RETRIEVAL-VALIDATION §5, DEPENDENCIES.md), which the maintainer chose on 2026-12-13 to keep open. Until it is resolved, the release image contains neither Playwright nor a browser.

Every other gate's tests and container checks passed in the same run. The reference half of R-G23 (the reference browser against the common browser contract) passes; only its open criteria hold it at NOT RUN.

Architecture acceptance: no retrieval criterion is marked verified, because the milestone gate is not demonstrated. ACCEPTANCE-STATUS.md records what each criterion's passing gates show and what remains.

The work is on branch `r10`, not merged, pushed or released.

## 2. Changes by work package

| Package | What it delivered | Record |
|---|---|---|
| R01 | Foundation checkpoint (R-G01), controlled fixtures, the browser runtime and its records; R01.4, the alternative browsers (Clearcote's open build, Brave Origin) selected by `adapter_settings`, with engine-level personas (Revision 32) | RETRIEVAL-VALIDATION §1–5, §37, §38 |
| R02 | Core acquisition and the direct HTTP(S) retrieval provider | §3, §6 |
| R03 | The service-wide resolver (AD-434) and the confined browser worker: private root, PID namespace, loopback-only network, an egress relay enforcing the scope | §7 |
| R04 | The reference browser provider (Playwright with Debian's `chromium-headless-shell`, §39), its profiles and private CA | §8 |
| R05 | Browser sessions in the core; `browser_navigate` and `browser_observe` with core-issued page-state and element IDs | §9, §13, §15 |
| R06 | `browser_interact` with the write guard and user logins over REST; `browser_screenshot`; browser downloads | §19–21 |
| R07 | Capture provenance, the artifact store, `artifact_get` and `artifact_release` | §10, §12, §20 (TC-058), §22 |
| R08 | `web_open` routing, rendering and challenge handling; HTTP statuses, bounded retries and origin holds; the retrieval cache and its sharing; frames and shadow roots; background writes; `web_traverse`; `web_search` with `retrieve` | §23–33 |
| AD-437 | The browser automation client runs inside the confined worker; the service exchanges only bounded messages with it (Revision 31) | §34 |
| R09 | Heavy and light admission, one retry budget per call, cleanup after a service that died | §35 |
| R10 | The full gate run, the closed gate holds, container replacement (T-436), independent consumers (R-G24), this handoff | §36 |

Contract and architecture revisions adopted during the milestone, each approved by the maintainer: Revisions 13 to 31, Tool Contract revisions 08 to 21 and Provider Contract revisions 06 to 18; the wire contract stays 1.0. `docs/ARCHITECTURE.md` lists each one.

Merges to `main`, latest first: `3c7b72f` (R09 review fixes), `8941190` (R09), `587c75c` (AD-437), `bee8df3` (R08 cleanup, Revision 30), `d66785e` (R08.4), `64a99e0` (R08.3), `865872c` and `e3ef8f6` (shared cache, Revision 27), `3d225d0` (retrieval cache, Revision 26), `f92596e` (frames, Revision 25), `cf3b831` (background writes, Revision 24), `320cc20` (local browser image), `58b9805` and `c0c50ee` (R08.1c), `4460ed2` (R08.1d). Earlier packages were committed to `main` directly; RETRIEVAL-VALIDATION names their commits.

## 3. Enabled tools and providers

Tools enabled where the configuration and the credential permit them (PRP-002 §6), 16 in all: `web_search` (with optional `retrieve`), `image_search`, `capabilities_get`, `operation_status`, `operation_results`, `operation_cancel`, `web_open`, `web_traverse`, `browser_session_create`, `browser_navigate`, `browser_observe`, `browser_interact`, `browser_screenshot`, `browser_session_close`, `artifact_get` and `artifact_release`. The other 17 adopted tools are not listed by MCP, and calling one gives an explicit `unsupported` outcome. `capabilities_get` reports each tool's state for the calling credential.

Permissions beyond each tool's own: `browser_render` for `route: browser`, `render: true` and `auto` escalation; `browser_challenge` to proceed through a bot-detection challenge, which the deployment's challenge policy must also allow (`refuse` by default, AD-436); `browser_authenticate` for logins; `artifact_get` for any tool whose results are delivered as artifacts.

Providers added:

- `direct-http`: the direct HTTP(S) retrieval provider;
- `browser`: the reference browser provider (Playwright 1.65.2 with Debian's `chromium-headless-shell` 156), in a confined worker. The release image installs it (RETRIEVAL-VALIDATION §39).

## 4. Reproducing the build and the evidence

| What | Command |
|---|---|
| Everyday checks (lock, lint, format, types, tests) | `scripts/check.sh` |
| With the slow tests | `scripts/check.sh --run-slow` |
| Release image | `docker build -f docker/Dockerfile -t grenslan:dev .` |
| Browser test image with alternative browsers | `docker build -f docker/Dockerfile.browser-test --target local --build-arg BASE_IMAGE=grenslan:dev --build-arg INSTALL_BRAVE_ORIGIN=1 -t grenslan:local-browser .` |
| Every retrieval gate, with the browser runs and the foundation rerun, and a dated report | `scripts/browser-gates.sh` |
| One host gate's tests | `uv run --locked pytest --gate R-G04 --run-slow` |
| Container checks | `docker/smoke-test.sh IMAGE`, `docker/certificate-restart-test.sh IMAGE`, `docker/container-replacement-test.sh IMAGE`, `docker/offline-install-test.sh` |

`scripts/browser-gates.sh` builds `grenslan:gate` and the browser test image, runs the browser gates in the test image with no network, read-only and with Grenslan's seccomp profile, runs the no-browser-sandbox variant to show that a worker without Chromium's sandbox fails closed, and then runs `scripts/gate-evidence.sh --milestone retrieval --require-demonstrated` on the host with those results imported. The gate run makes no live calls. Versions are in the report's environment table.

Operator setup: [`SERVICE-CONFIGURATION.md`](SERVICE-CONFIGURATION.md) (§7c covers the artifact store, browser downloads and `retrieval` settings), [`docker/README.md`](../../docker/README.md) (the container, the seccomp profile, the local browser image), [`docs/guides/CLIENT-INTEGRATION.md`](../guides/CLIENT-INTEGRATION.md) for consumers. Dependency inventory and notices: [`DEPENDENCIES.md`](DEPENDENCIES.md) and `packaging/notices/`.

## 5. Security decisions and runtime constraints

- Every consumer endpoint, including artifact downloads and MCP resource reads, is HTTPS only, TLS 1.3 with a hybrid post-quantum key exchange; there is no plaintext listener and no legacy MCP transport.
- Every protected call and every artifact access is authorized against the authenticated application and its trusted user, agent and instance context. An artifact URI, session ID, page-state ID or element ID is not authorization: another application's, another context's or another session's is answered as not found or stale.
- Outbound requests on both routes are checked on the actual connection, every redirect and every DNS answer (AD-434). Browser workers reach the network only through an egress relay that enforces the same scope, for a page's own requests and its frames'.
- Browser workers run confined: their own user, PID, mount and network namespaces, a private root with no service files, secrets, sockets or other workers' data, loopback only, Chromium's own sandbox (they fail closed without it), and since AD-437 the automation client inside the worker, with the service re-validating every bounded message it returns.
- Read-only research permissions grant no state-changing interaction. The write guard refuses every data-changing request outside the action that allows it; logins need `browser_authenticate` and are supplied over REST, never through a model. A site that changes data through a plain GET is the accepted risk of TC-059.
- Bot-detection challenges follow the deployment's policy (AD-436); CAPTCHA puzzles are never solved, and logins, paywalls and explicit denials are never circumvented.
- Each call has one budget, one deadline and one retry budget; batches and traversals cannot multiply them. Heavy work leaves reserved slots to light calls. Operations are interrupted, never replayed, on shutdown; temporary directories of a service that died are removed by the next one.
- Retrieved content is data: it cannot change configuration or grant authority.

## 6. Open risks and limitations

- **Alternative browsers** are operator-installed and pinned by the executable's SHA-256 only, not their whole installation. Clearcote's open build cannot act on pages through `browser_interact` (RETRIEVAL-VALIDATION §38, cause not found); Brave Origin needs a Chrome user agent in its profiles.
- **Browser updates** (G11, RETRIEVAL-VALIDATION §39): the browser and its 104 Debian packages are pinned to exact versions, so a rebuild fails once Debian publishes a security update, until the pins are updated. Whoever publishes a built image must offer the Debian packages' source (`packaging/debian/fetch-sources.sh`).
- **AppArmor hosts** (Ubuntu 23.10 and later): bundled SearXNG and browser workers are expected to fail closed. The AppArmor profile compiles but has never been loaded on an AppArmor host.
- **Untested hosts:** arm64, rootless Docker, and Windows and macOS Docker. Everything is validated on Docker Engine 29.8.2 on WSL2, x86-64.
- **Render readiness:** content that arrives after the chosen readiness point is answered `partial` with `complete: false`.
- **Origin holds** from Retry-After are process-local and forgotten on restart.
- **R-G20's "lightweight search progresses"** is shown at admission level, not by an end-to-end load test with real renders.
- **Challenge markers** are checked against live pages for some vendors only (T-521); a 407 response is exercised by unit tests only (T-522).
- **Formats:** pages and files are kept as originals and as page text; structured extraction and document, image and Office processing are later milestones.

## 7. Deferred work

- Clearcote's interaction failure (RETRIEVAL-VALIDATION §38).
- Deferred review findings: Archon 57feeec9 and bff18576.
- Parked by the maintainer: user-agent profiles beyond the engine's own (Archon 4b5a03bf), ad blocking (dffd5715), testing on an AppArmor host (f903475c).
- Later milestones, per PRP-000: structured extraction, progressive access and supplied files (PRP-003); PDF, image, OCR, table and Office processing and parser workers (PRP-004); expiring references, independent verification and optional intelligence (PRP-005); packaging, SDK, CLI and conformance across platforms (PRP-006). ACCEPTANCE-STATUS.md names what each partial or unverified criterion still needs.

## 8. PRP-003 prerequisites

PRP-002 §9 says not to start PRP-003 implementation until the retrieval milestone gate is demonstrated and PRP-003 is reviewed. Before then:

1. Maintainer review of this handoff, the gate report and ACCEPTANCE-STATUS.md, and of the branch `r10`.
2. G11 resolved, or a maintainer decision on how R-G23 is closed without it; that is what stands between this run and a demonstrated milestone gate.
3. A drafted and reviewed PRP-003.

What PRP-003 can rely on:

- Captures with recorded provenance (requested and final URL, method, time, media type, digest, route, browser session and page state where rendered), and originals, rendered DOMs, frame DOMs, screenshots and downloads published as owner-scoped artifacts with exact bytes and digests, fetched by `artifact_get` over MCP and HTTPS and released by `artifact_release`.
- `web_open`'s routing, retry, cache and challenge behavior as Tool Contract revision 21 states it, and `web_traverse` and `web_search` with `retrieve` composed from it.
- Bounded execution: one budget, deadline and retry budget per call, heavy and light admission, cancellation and interruption.

What PRP-003 must not assume:

- A browser in the release image, or any browser other than the reference Chromium.
- Extracted structure: today a page's text, headings and links come from the browser observation or a direct page's text only; there is no extraction pipeline, no format detection beyond the media type, and no parser workers.
- Persistence: artifacts, the retrieval cache and origin holds are bounded and in memory or temporary storage, and do not survive a restart.
