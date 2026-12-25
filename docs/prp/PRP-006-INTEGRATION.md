# Grenslan v0.1: Reference Distribution, Clients and Conformance PRP

| Attribute | Value |
|---|---|
| PRP | PRP-006-INTEGRATION |
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Product target | v0.1, milestone 6 of 6 |
| Architecture | v0.1, Revision 42, Documentation Checkpoint 041 |
| Architecture decisions | AD-365 through AD-438 (74) |
| Architecture acceptance criteria | T-384 through T-530 (147) |
| Tool Contract | Revision 26; wire 1.0; TC-001 through TC-064 |
| Provider Contract | Revision 22; internal 1.0; PC-001 through PC-067 |
| Prerequisite | PRP-005 artifacts milestone demonstrated (`ARTIFACTS-GATES-2026-12-19.md`, A-G01 to A-G08) and its handoff, `ARTIFACTS-HANDOFF.md` |
| Status | Adopted by maintainer, 2026-12-19 |
| Scope | The single reference image with everything a client needs; the Python SDK and CLI; transport and interoperability; the open portions of every criterion earlier milestones left partial; full conformance on the evidence host |
| Date | 2026-12-19 (Pacific) |

## 1. Objective and exit deliverable

Deliver Grenslan v0.1 as one Docker image, built by the operator from this repository, that contains everything client software, agents or people, needs to connect to it and use it: the service with bundled SearXNG, its workers and processors, the Python SDK and the CLI. Close every acceptance criterion the earlier milestones left partial, and demonstrate the full active conformance suite on the evidence host.

**Definition of done:** An operator builds the image from the repository and runs it with bundled SearXNG or an authorized external one, in connected, restricted, internal-only and offline profiles, replaces its certificates without a rebuild, backs up and restores its configuration and replaces the container without losing authorization. Independent clients in this repository (the official MCP SDK client, plain HTTPS REST, the Grenslan SDK and the CLI) search, open, find, read and download as three applications with identically named users and agents, and each receives only its own results, status and artifacts. Every consumer endpoint refuses plaintext and deprecated transports. Every active criterion has executed evidence in `ACCEPTANCE-STATUS.md`, except the platform criteria §3.2 records as missing, and the integration milestone gate run is recorded.

## 2. Required reading and prerequisite gate

Before any source modification, read `AGENTS.md`, the Architecture and Decision Register, both contracts with their schemas and interfaces, `PRP-000-MASTER.md`, this PRP, `ARTIFACTS-HANDOFF.md` (§8 lists what this milestone may build on and must not assume), `ACCEPTANCE-STATUS.md`, `SERVICE-CONFIGURATION.md`, `docker/README.md`, `DEPENDENCIES.md` and the handoffs of PRPs 002 to 004.

**Primary architecture authority:** AD-365–369, AD-396–433 and the amendments AD-434–437. All other adopted requirements remain in force.

**Primary contract authority:** TC-001, TC-003, TC-006, TC-009, TC-036, TC-042, TC-046 and TC-048; PC-002, PC-007, PC-011, PC-013, PC-026, PC-038, PC-053 and PC-059.

**Acceptance criteria (PRP-000 §5):** T-384–385, T-420, T-433, T-435–436, T-445, T-447–450, T-460, T-465–469, T-471–480, T-482–483, T-491–492, T-494–495, T-499–503 and T-517 as primary owner; and, under the ruling of §3.3, the open portions of every criterion earlier milestones left partial.

### 2.1 Baseline from PRP-005

| Item | State |
|---|---|
| Gate run | A-G01 to A-G08 passed at commit `df306b8`, 2026-12-19 (UTC), on the WSL2 x86-64 host; the documents, extraction, retrieval and foundation gates passed again under A-G01. The REST 404 mapping of `web_read`, `web_find` and `web_links` was added after the run (`d8732b1`) and checked by focused tests |
| Acceptance ledger | 77 verified, 58 partial, 6 unverified, of 141 |
| Enabled tools | All 33, behind common dispatch, profiles and capability discovery |
| Image | The foundation image: service, supervised namespace-confined SearXNG, confined browser and parser workers, offline installation test, certificate replacement and container replacement tests (`docker/`) |
| Clients | None: the `grenslan` command is operator-only (`check-config`, `serve`, `credential new`, `tls new`, `tracker-rules`); `examples/clients/` holds provider examples, not consumers |
| Persistence | Nothing survives a restart except configuration (maintainer ruling 2026-12-17, PRP-005 §3.3) |
| Not to assume | That a model is available; that a reference outlives its artifact; that the evidence of one WSL2 host covers other platforms |

Confirm the maintainer's review of the artifacts handoff, the gate report and the acceptance ledger before implementation.

## 3. Scope and rulings

### 3.1 One image, built by the operator (maintainer rulings 2026-12-16 and 2026-12-19)

The product is one Docker image that carries everything a client needs to connect and run Grenslan. Grenslan publishes no pre-built image: the operator builds it from the repository, which downloads its third-party parts at build time and never at run time. The SDK and the CLI are part of the same `grenslan` distribution and the same image, not a separate client package; a client can run the CLI from the image or install the distribution from the repository. Licensing is still reviewed and recorded for every bundled part (AGENTS.md §8), and the build records what the built image contains.

### 3.2 Platforms (maintainer ruling 2026-12-19)

Evidence is gathered on the evidence host only (WSL2, x86-64). ARM64 Linux (T-468) and Windows and macOS Docker (T-469) are not validated in v0.1: their criteria stay unverified, and the README, the operator documentation and the release notes state that those platforms are unvalidated and that their validation belongs to a later version. AppArmor-dependent checks stay unverified (maintainer decision 2026-11-29); the `grenslan` AppArmor profile ships for research, and the documentation says so.

### 3.3 Open portions of earlier criteria (maintainer ruling 2026-12-19)

Every criterion PRPs 001 to 005 left partial is completed here, capabilities included, not recorded as a limitation. I01 first reconciles each row with the code, since several rows name work as later that later milestones have since done, and then builds and tests what is still missing. Where completing a criterion needs a contract or architecture change, the change is proposed for approval before it is implemented.

### 3.4 Consumers (maintainer ruling 2026-12-19)

The integration gate uses independent clients in this repository: the official MCP Python SDK client, plain HTTPS REST, the Grenslan SDK and the CLI, acting as the QOR-like, Mnemosyne-like and Zygos-like clients of T-450 and the third-party consumer of T-495. A QOR integration run is recorded if the QOR side supplies one; it does not block the gate.

### 3.5 Out of scope

Publication of an image or release without the maintainer's authorization; ARM64, Windows and macOS validation (§3.2); a hosted service, telemetry or remote licensing; bundled model weights other than the layout models PRP-004 selected; ad and tracker blocking and operator user-agent profiles, which the maintainer parked.

### 3.6 Certificates of a local deployment (Revision 34)

Grenslan is not a hosted service reached over the internet: it runs locally in Docker, and clients connect to it directly over MCP or REST. Its consumer certificates are therefore privately trusted, issued by the operator's CA or by `grenslan tls new`. Revision 34 amends AD-365, AD-428 and T-501 to say so; T-501 is shown with a private or enterprise CA and a locally generated certificate.

## 4. Implementation-specific preflight

Record results in a new `docs/implementation/INTEGRATION-VALIDATION.md` as they are obtained. Pin versions only after verification against primary documentation, the lock and tests.

| Choice | Initial direction | Required proof before dependent enablement |
|---|---|---|
| SDK transport | The SDK calls REST over HTTPS with the outbound TLS stack's trust rules; MCP clients use the official MCP SDK | Certificate validation and hybrid offer as `OutboundClient`; no option disables validation or allows plaintext (T-502) |
| CLI | Consumer subcommands of `grenslan`, built on the SDK, beside the operator commands | Credentials only from a file, environment or prompt, never echoed; the same authorization as any client (T-385, T-483) |
| Retrieval provider fallback | Instances of one route tried in configured order on a provider's own failure (TC-062 Provider fallback, Revision 35) | Never on a source's answer, never to a destination the first instance refuses; one budget; the producing instance named in the capture (T-397, T-423, T-458) |
| Clearcote interaction | Investigate the renderer hang on a trusted click (RETRIEVAL-VALIDATION §38) within a bounded time | Cause found and fixed, or recorded; Clearcote stays `interact: false` until its pages can be acted on (T-454 is met by Brave Origin) |
| Outbound key exchange in the image | Measure Chromium's and the bundled SearXNG's upstream TLS groups against hybrid and classical test servers; set them where Grenslan can | Hybrid offered and negotiated where supported, classical completion otherwise (T-517) |
| MCP revision | Pinned 2026-07-28 with `mcp` 2.3.0 | Revalidated against the current stable revision before release |

## 5. Work packages and execution order

Each package follows the established workflow: a specification and plan, any needed contract or Revision wording stopped for maintainer approval, implementation with focused tests, and one full validation and review at the end of the package.

### I01. Ledger reconciliation and earlier gaps

- Recheck every partial row against the code and the gate reports; correct rows whose remaining work was since done, with their evidence.
- Build and test what remains, including: fallback between instances of a retrieval or browser route (T-397, T-423, T-458) and the relationships of retrieved search results (T-390), as Revision 35 adopts them; the cause of Clearcote's renderer hang on a trusted click, investigated within a bounded time (T-454 itself is met by Brave Origin); `limits.max_concurrency` for retrieval instances (PC-023, T-398); a live check of the Cloudflare, Akamai and Imperva challenge markers (T-521); the outbound paths of verification and inference under the network rules and resolvers (T-426, T-428, T-504–507); derived-result reuse across two provider instances of one format and one concurrent schedule of the tool-level producers (T-438, T-439); and each further open portion the reconciliation finds (T-431, T-432, T-441, T-449, T-452–453, T-470, T-481, T-493, T-514, T-520–522).
- Fix the minors deferred from earlier reviews.

### I02. Reference image and operator distribution

- The image as §3.1 states: bundled SearXNG supervised and internal, an authorized external SearXNG by configuration, protected configuration, only configured consumer ingress exposed (T-448, T-465–466, T-477–478).
- Connected, restricted, internal-only and offline profiles, with the layout models and every other build-time download provisioned for offline building (T-473–474).
- Configuration backup, restore, schema upgrade and corruption reporting; container replacement and graceful shutdown (T-436, T-445, T-447); certificate replacement without a rebuild (T-503).
- No database: T-435's condition (no PostgreSQL included) is recorded.

### I03. SDK and CLI

- The Python SDK in the `grenslan` distribution: identity, profiles, synchronous and asynchronous operations, uploads, artifact streaming and release, outcomes and errors, over the public REST interface only (T-483).
- CLI consumer commands on the SDK, in the image and the distribution (T-385, T-502).
- Client documentation, carrying forward the PRP-002 client examples; the originating context fetches, saves and releases an artifact.

### I04. Transport and interoperability

- MCP Streamable HTTP and REST, resource and artifact paths, over TLS 1.3 with the hybrid exchange; plaintext and deprecated transports refused on every consumer endpoint, the artifact route and MCP resource reads included (T-481, T-499–500).
- Privately trusted certificates, from a private or enterprise CA and generated locally, on every consumer path (T-501, §3.6); outbound hybrid negotiation measured in the image (T-517).
- The pinned MCP revision revalidated and the client requirements documented.

### I05. Independent consumers and isolation

- The in-repo independent clients of §3.4 against the built image: equivalent results across MCP, REST, SDK and CLI (T-385, T-482); three applications with identically named users and agents concurrently, over operations, artifact reads and releases (T-420, T-450, T-491–492, T-495); ordinary research without optional inference (T-384, T-475, T-494).

### I06. Platform, licensing and handoff

- The evidence host run of the core functional and isolation tests in the built image (T-467); T-468 and T-469 recorded as §3.2 states.
- Inventory, licenses, notices and source availability for every bundled part, SearXNG and the models included, in the repository and the built image (T-460, T-476, T-480); network inspection of SearXNG's outbound traffic (T-479).
- `INTEGRATION-HANDOFF.md`, release notes with support limits, and the full conformance record. No external publication without the maintainer's authorization.

## 6. Public interface enablement

| Interface | PRP-006 disposition |
|---|---|
| All 33 tools over MCP and REST | Unchanged semantics; batches and provider fallback added where I01 completes them |
| Python SDK, `grenslan` consumer CLI | Added in I03, in the distribution and the image |
| Operator CLI | Gains backup, restore and upgrade checks of configuration in I02 |

## 7. Acceptance and exit gate

`scripts/gate-evidence.sh` gains an `integration` milestone with `tests/integration-gates.toml`. The I-G labels are milestone evidence labels, not new acceptance criteria, as in PRP-002 §7.

| Gate | Fixture and measured assertion | Primary T references |
|---|---|---|
| I-G01 | Artifacts handoff verified; the artifacts gates re-run, nesting every earlier milestone's | PRP-001 to PRP-005 regressions |
| I-G02 | Each open portion I01 completes, with its negative paths | The rows I01 reconciles |
| I-G03 | Built image: profiles, bundled and external SearXNG, offline processing, nonprivileged ingress only, backup and restore, upgrade, replacement, shutdown, certificate replacement, provider recovery | T-384, T-435, T-436, T-445, T-447–449, T-465–466, T-473–474, T-477–478, T-503, T-525, T-527, T-528 |
| I-G04 | SDK and CLI through public interfaces only, refusing untrusted certificates | T-385, T-483, T-502 |
| I-G05 | Transport: HTTPS only on every consumer path, deprecated transports refused, private trust, outbound hybrid in the image | T-481, T-499–501, T-517 |
| I-G06 | Independent consumers and multi-application isolation against the built image | T-420, T-450, T-482, T-491–492, T-494–495, T-475 |
| I-G07 | Platform and licensing: the evidence host run, inventory and notices in the repository and the image, SearXNG traffic inspection | T-460, T-467, T-476, T-479–480 |
| I-G08 | Full conformance: every active criterion has a ledger row with executed evidence or a recorded condition | T-384 to T-530 |

**Gate policy:** every gate passes on the evidence host for milestone completion. T-468 and T-469 stay unverified under §3.2 and do not block the gate; nothing else may be marked verified from a partial gate. Conformance is claimed only for what was executed, and the release notes name the unvalidated platforms.

## 8. Risks and review points

- **Outbound groups:** Chromium's and SearXNG's upstream TLS groups may not be settable from Grenslan; T-517 then needs a decision.
- **Scope:** I01 may find more open work than listed; it is reported before it is built where it changes a contract.

## 9. Completion

At completion provide reviewable changes, the dependency and license records, gate and regression evidence with the acceptance ledger, operator and client documentation, `INTEGRATION-VALIDATION.md` and `INTEGRATION-HANDOFF.md`. Do not publish an image or release without the maintainer's authorization.
