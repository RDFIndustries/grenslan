# Foundation handoff (PRP-001)

This is the handoff for the foundation milestone (PRP-001 §10). It summarizes what was built, how each part was validated, what remains open and what the next milestone needs. The details are in [`FOUNDATION-VALIDATION.md`](FOUNDATION-VALIDATION.md); the executed gate evidence is in [`evidence/FOUNDATION-GATES-2026-11-29.md`](evidence/FOUNDATION-GATES-2026-11-29.md); the status of every architecture acceptance criterion is in [`ACCEPTANCE-STATUS.md`](ACCEPTANCE-STATUS.md).

## 1. Outcome

All 20 foundation gates (F-G01 to F-G20) passed in one run of `scripts/gate-evidence.sh` on 2026-11-29 (UTC) at commit `fc62e93`, on the selected foundation environment: this WSL2 host, x86_64, Docker Engine 29.8.2. This includes the container portions: the isolation smoke test, certificate replacement without a rebuild, and the offline installation. F-G09's live smoke against the five hosted APIs is cited from its recorded run on 2026-11-28 (FOUNDATION-VALIDATION §6.5) and was not repeated.

The milestone gate is demonstrated on that host only. The maintainer selected it as the foundation environment on 2026-11-28, with these hosts recorded as open risks rather than F08 work: Ubuntu 23.10 and later, arm64, and rootless Docker (§5).

Architecture acceptance: 12 criteria verified, 58 partial (foundation portion), 50 unverified, of 120. Most criteria span later milestones. A criterion is verified only when nothing a later milestone adds falls within it, and none is counted as passed from a partial test.

Nothing has been pushed or released.

## 2. Changes by work package

| Package | What it delivered | Record |
|---|---|---|
| F01 | Bootstrap: Python package, locked dependencies, `scripts/check.sh`, the validation record | FOUNDATION-VALIDATION §1–5 |
| F02 | Canonical contracts: the 32 adopted tool schemas, envelopes, strict JSON input, common dispatch | §6.1 |
| F03 | HTTPS ingress over MCP (Streamable HTTP, revision 2026-07-28) and REST; static credentials and OAuth access tokens; trusted context and delegation; revocation; security events | §6.2 |
| F04 | Service and provider configuration with closed schemas; operator-only provider registration with dependency manifests; provider lifecycle | §6.3, EXTENSIONS.md, PROVIDER-REGISTRATION.md |
| F05 | Outbound enforcement (destination scopes, DNS and redirect checks, credential origins); bundled SearXNG confined behind an egress proxy; external SearXNG | §6.4, SEARXNG-EGRESS.md |
| F06 | Specialized discovery (arXiv, Crossref, PubMed, OpenAlex, GitHub); normalized `web_search` and `image_search`; ranking, URL cleaning, cursors and the discovery cache | §6.5 |
| F07 | Bounded execution: admission, shared invocation budgets, cancellation, asynchronous operations, `SIGTERM` drain | §6.6, EXECUTION-DESIGN.md |
| F08 | Gate markers and the evidence runner; an independent client and MCP/REST equivalence; an operator-installed extension; a clean-environment install; credentials and a private CA for an external SearXNG instance; container certificate replacement; this handoff | §6.7 |

## 3. Enabled tools and providers

Tools enabled where the credential permits them (PRP-001 §7): `web_search`, `image_search`, `capabilities_get`, `operation_status`, `operation_results`, `operation_cancel`. The other 26 adopted tools have schemas but are not advertised as available; calling one gives an explicit `unsupported` outcome. MCP `resources/read` and REST artifact and upload routes are declared but serve nothing.

Providers shipped:
- `searxng`: bundled (internal, confined) or an approved external instance, optionally with a bearer credential and a private CA;
- `arxiv`, `crossref`, `pubmed`, `openalex`, `github`: hosted APIs, disabled in the sample configuration until an operator enables them.

An operator can add further providers through the launcher pattern in EXTENSIONS.md; nothing is discovered or installed at run time.

## 4. Reproducing the build and the evidence

| What | Command |
|---|---|
| Everyday checks (lock, lint, format, types, tests) | `scripts/check.sh` |
| Slow tests too (clean-environment install) | `scripts/check.sh --run-slow` |
| One gate's tests | `uv run pytest --gate F-G05` |
| All gate evidence, with a dated report | `scripts/gate-evidence.sh` |
| Container image | `docker build --network=host -f docker/Dockerfile -t grenslan:dev .` |
| Container checks | `docker/smoke-test.sh IMAGE`, `docker/certificate-restart-test.sh IMAGE`, `docker/offline-install-test.sh` |

The gate run makes no live provider calls. The offline-install test's preparation step downloads the hash-locked packages and SearXNG's pinned commit before installing with no network. Verified versions are recorded in the report's environment table: Python 3.12.3, uv 0.13.10, mcp 2.3.0, Starlette 1.10.0, uvicorn 0.54.0, AnyIO 4.16.0, httpx2 2.16.2 and SearXNG 2026.9.21+df67eb6c2.

Operator setup: [`SERVICE-CONFIGURATION.md`](SERVICE-CONFIGURATION.md) covers the service file, TLS (`grenslan tls new` or an operator's own certificates), credentials (`grenslan credential new`), the secrets directory and reloading. [`docker/README.md`](../../docker/README.md) covers the container, its seccomp profile and the tracker-rules update. The dependency inventory and notices are in [`DEPENDENCIES.md`](DEPENDENCIES.md) and `packaging/notices/`.

## 5. Security decisions and runtime constraints

- HTTPS only for every consumer endpoint, TLS 1.2 minimum; there is no plaintext listener. Outbound TLS is always verified, against the system store or an approved private CA.
- MCP Streamable HTTP at the pinned revision only; other revisions and the legacy transport are refused.
- Every protected call is authorized against the authenticated application and its trusted user, agent and instance context. Caller-supplied identity arguments are refused.
- Outbound requests are limited to configured destination scopes, checked on the actual connection, every redirect and every DNS answer. Private, loopback, link-local and metadata addresses are denied unless a scope explicitly approves them.
- Credentials come from files in an operator-controlled secrets directory. A credential is attached only to its origin and never follows a redirect. Messages name a reference, never its content.
- Bundled SearXNG runs confined, with loopback only, and reaches upstream engines only through an egress proxy that enforces the scope. Without Grenslan's seccomp profile it fails closed.
- Work is bounded by admission limits, one invocation budget and a deadline per call. Operations are in memory, owner-scoped and bounded, and are interrupted, never replayed, on shutdown.
- Provider text is returned as data; it cannot change configuration or grant authority.

## 6. Open risks and limitations

- **Ubuntu 23.10 and later:** the AppArmor user-namespace restriction is expected to make bundled SearXNG unavailable (it fails closed) until an AppArmor workaround is tested on an Ubuntu 24.04 host (FOUNDATION-VALIDATION §6.4). An external SearXNG instance is not affected.
- **Untested hosts:** arm64, rootless Docker, and Windows and macOS Docker.
- **Admission fairness** is per application only. Many users of one application share its limit, so a busy application can delay its own users' searches (EXECUTION-DESIGN E1, "Fairness", with sizing guidance).
- **Execution and cache defaults** are illustrative values in the sample configuration, not measured recommendations.
- **The host's `docker0` bridge is missing** (a host fault, not Grenslan's). Builds use `--network=host`; the container tests use their own internal networks and are unaffected.
- **Live checks** of the hosted APIs were anonymous only; keyed behaviour is unverified (`preflight/PROVIDER-APIS.md`).

## 7. Deferred work

Later milestones, per PRP-000: direct HTTP and browser retrieval and worker isolation (PRP-002); structured extraction, provenance and artifact delivery (PRP-003); PDF, image, OCR, table and Office processing (PRP-004); expiring references, cache, independent verification and optional intelligence (PRP-005); packaging, SDK, CLI and conformance across platforms (PRP-006). The 108 acceptance criteria that are partial or unverified name what remains in ACCEPTANCE-STATUS.md.

## 8. PRP-002 prerequisites

1. Maintainer review of this handoff, the gate report and ACCEPTANCE-STATUS.md, and acceptance of the F01–F08 work currently in review.
2. A drafted and reviewed PRP-002 (no PRP-002 document exists yet). PRP-001 §10 says not to start PRP-002 implementation before then.
3. A decision on the Ubuntu 23.10+ AppArmor workaround, or confirmation that it stays an open risk. PRP-002's browser workers will meet the same user-namespace restriction.
4. Technical preflight for the PRP-002 choices: the browser build and its licence, Playwright, the worker sandbox design (a container alone is not sufficient, AGENTS.md §5), and the direct HTTP retrieval stack on top of the existing outbound client.
5. Where browser and retrieval workers get their network scope and credentials: they must not inherit the internal SearXNG or inference endpoints (T-428, T-472).
