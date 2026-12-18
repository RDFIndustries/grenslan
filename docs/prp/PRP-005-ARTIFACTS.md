# Grenslan v0.1: Artifact Lifecycle, Verification and Optional Intelligence PRP

| Attribute | Value |
|---|---|
| PRP | PRP-005-ARTIFACTS |
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Product target | v0.1, milestone 5 of 6 |
| Architecture | v0.1, Revision 33, Documentation Checkpoint 032 |
| Architecture decisions | AD-365 through AD-437 (73) |
| Architecture acceptance criteria | T-384 through T-524 (141) |
| Tool Contract | Revision 22; wire 1.0; TC-001 through TC-063 |
| Provider Contract | Revision 21; internal 1.0; PC-001 through PC-067 |
| Prerequisite | PRP-004 documents milestone demonstrated (`DOCUMENTS-GATES-2026-12-18.md`, D-G01 to D-G08) and its handoff, `DOCUMENTS-HANDOFF.md` |
| Status | Adopted by maintainer, 2026-12-17 |
| Scope | Completion of the artifact lifecycle and cache; `citation_get`, `source_verify` and `quotation_verify`; optional intelligence through Ollama and OpenAI-compatible adapters |
| Date | 2026-12-17 (Pacific) |

## 1. Objective and exit deliverable

Let an authorized consumer rely on what Grenslan returns: resolve a citation to the capture, representation and locator it came from, check a quotation against the text actually held, observe a source again independently and compare, and check retained bytes against their digests, all without Grenslan judging truth. Complete the lifecycle of every artifact the earlier milestones produce, under concurrency, exhaustion and restart. Add optional, operator-authorized model processing (translation, model-assisted OCR, vision, document interpretation and summarization) that is attributed, disclosure-checked and never mixed into source content, while originals and deterministic outputs stay available without it.

**Definition of done:** An authorized MCP client and REST client resolve citations for web, PDF, image and Office locators while their artifacts are available and receive explicit unavailable outcomes after expiry or release; verify quotations as exact match, normalized match, mismatch, inconclusive or unavailable; run `source_verify` in fresh, compare and integrity modes against controlled changing, unchanged, corrupt and missing fixtures; and see cache hits, revalidations, offline answers and independent captures distinguished. With an intelligence endpoint configured and authorized, `document_read` and the image tools return translated, interpreted, summarized and model-assisted OCR output as separate attributed representations; with it disabled, unavailable or not permitted to receive the content, the same calls return originals and deterministic output with explicit limitations, and no content leaves the service. Storage exhaustion, interrupted writes, concurrent cleanup, restart and guessed references produce explicit bounded outcomes. Regression and milestone gate evidence is recorded.

## 2. Required reading and prerequisite gate

Before any source modification, read `AGENTS.md`, the Architecture and Decision Register, both contracts with their schemas and interfaces, `PRP-000-MASTER.md`, this PRP, and the PRP-004 records: `DOCUMENTS-HANDOFF.md` (§8 lists what this milestone may build on and must not assume), `DOCUMENTS-VALIDATION.md`, `ACCEPTANCE-STATUS.md` and `SERVICE-CONFIGURATION.md`, and the artifact sections of `RETRIEVAL-HANDOFF.md`.

**Primary architecture authority:** AD-369, AD-379, AD-390–395, AD-397–398, AD-401–405, AD-406–414, AD-420–422, AD-430–431 and AD-435. All other adopted requirements remain in force, including AD-437 for anything a confined worker returns.

**Primary contract authority:** TC-009, TC-015, TC-033–041, TC-051–052, TC-055 and TC-057–058; the retrieval cache rules of TC-062. PC-048–051, PC-058, PC-063 and PC-067, and the `intelligence` provider type and `disclosure_scopes` of the configuration schema.

**Acceptance criteria (PRP-000 §5):** T-387, T-399, T-403, T-412–417, T-421–422, T-430, T-437–440, T-446, T-457–458, T-463–464, T-487, T-490, T-497–498 and T-508–513. Most are partial from PRPs 001 to 004; `ACCEPTANCE-STATUS.md` names what each still needs.

### 2.1 Baseline from PRP-004

| Item | State |
|---|---|
| Gate run | D-G01 to D-G08 passed at commit `d97c82e`, 2026-12-18 (UTC), on the WSL2 x86-64 host; the extraction, retrieval and foundation gates passed again under D-G01 |
| Acceptance ledger | 49 verified, 79 partial, 13 unverified, of 141 |
| Enabled tools | 30 of 33: PRP-003's 19, the seven `document_*` tools and the four `image_*` tools; `citation_get`, `source_verify` and `quotation_verify` answer unsupported |
| Artifact store | Owner-scoped, immutable bytes, verified reads, expiry with delivery grace, revocation, active-reader protection, budget reclamation, explicit release across the tool, HTTPS and MCP resource paths (PRP-002) |
| Retrieval cache | `web_open` cache with `default`, `cache_only`, `revalidate` and `fresh_independent`, operator sharing modes `owner`, `application` and `all_applications`, and coalescing of identical `default` requests (TC-062, PRP-002) |
| Representations | Derived artifacts name parent, method and processing; page, region, sheet, slide, paragraph, path and record locators resolve back through the stored representation; uncertain text is marked item by item (TC-051 revision 22) |
| Interpretation | `interpretation`, `allow_model_assisted_ocr`, `ocr_provider` and `allow_model_assisted` are refused as unsupported: no intelligence provider exists |
| Not to assume | That representations, tokens or failure memory persist across a restart; that an Office file has page numbers or a rendered page; that OCR or layout output is exact |

Confirm the maintainer's review of the documents handoff, the gate reports and the acceptance recheck before implementation. Rerun the PRP-004 regressions named in A-G01.

## 3. Scope and sequencing

### 3.1 In scope

- The remaining artifact lifecycle: derived artifacts retained and cleaned up with their parents, restart behavior, and concurrency, exhaustion and corruption at document volumes.
- Closing the cache and independent-observation gaps `ACCEPTANCE-STATUS.md` records for T-399, T-412, T-437, T-438 and T-446.
- `citation_get` (TC-038), `source_verify` (TC-039, TC-040) and `quotation_verify` (TC-041) through common dispatch, profiles, capability discovery and the result envelope, with consistent findings (TC-055).
- An `IntelligenceProvider` (PC-048) with native Ollama and OpenAI-compatible adapters (PC-049), offering the five capabilities of the configuration schema: `translation`, `model_ocr`, `vision`, `document_interpretation` and `summarization`.
- Controlled and hostile fixtures, a stand-in model server for deterministic tests, gate evidence, documentation and the handoff to PRP-006.

### 3.2 Optional intelligence (maintainer ruling, 2026-12-17)

All five capabilities and both adapters are in scope, as the contracts adopt them for v0.1. Intelligence is disabled unless the operator configures an `intelligence` provider. Each instance declares its endpoint, model, capabilities, material configuration, credential reference, timeout and concurrency, a `network_scope` naming the endpoint and a `disclosure_scope` stating what may be sent to it; a loopback or private endpoint is reachable only as that instance's scoped exception (AD-400, AD-421). Before content is sent, on the first attempt, a retry or a fallback alike, the core checks the caller's permission, the instance's capability and its disclosure scope (`allow_document_content` for text, `allow_images` for images, `allow_external` for a non-local endpoint); a refusal sends nothing and answers with originals and deterministic output and an explicit limitation (AD-401, PC-051).

Model output is untrusted data: it never becomes instructions, execution authority or source text. Every generated output is a separate derived representation of kind `generated` (or `ocr` with `model_assisted` for model-assisted OCR) naming the provider, model, material configuration, method, target language where applicable, and the source artifact and locator it was made from (TC-057, PC-051). Original-language content is always returned alongside a translation.

### 3.3 Persistence (maintainer ruling, 2026-12-17)

Nothing survives a restart. Artifacts, representations, cache entries, continuation tokens and citation records live in the bounded temporary store; after a restart their references answer as unavailable, never as a different artifact, and work in flight is reported as interrupted (AD-406, AD-411, AD-414). No database is introduced. A persistence choice under AD-406 and AD-407 is proposed for approval only if an acceptance criterion or a consumer requirement turns out to need one.

### 3.4 Out of scope

| Subsequent milestone | Work |
|---|---|
| PRP-006-INTEGRATION | Distribution, SDK, CLI, packaging of inference configuration, full conformance, T-428's measurement in the distributed image |

No bundled inference runtime or model weights; no hosted AI service; no claim, custody or corroboration database; no truth, reliability or trust scores; no permanent evidence archive; no semantic search or embeddings.

## 4. Implementation-specific preflight

Record results in a new `docs/implementation/ARTIFACTS-VALIDATION.md` as they are obtained. Pin versions only after verification against primary documentation, the lock and tests.

| Choice | Initial direction | Required proof before dependent enablement |
|---|---|---|
| Inference adapters | Plain HTTPS/HTTP clients on the existing outbound stack for Ollama's native API and the OpenAI-compatible chat API; no vendor SDK unless the evaluation shows a need | Request and response shapes against the primary API documentation; bounded response size, time and tokens; malformed, truncated, oversized and hostile replies refused; the outbound connection is enforced by the instance's network scope like any other provider's |
| Stand-in model server | A test-only local server speaking both APIs with scripted replies | Exercises success, refusal, timeout, error statuses, malformed output and slow streaming without a real model, so every gate is reproducible offline |
| Live check | The maintainer's Ollama (0.34.0, port 11434) with `qwen3.5:9b`, which declares vision | Each capability runs end to end once and is recorded as platform evidence, opt-in like the browser tests; it is not a gate prerequisite |
| Long input | Bounded selection only; inputs over the instance's limit are refused or split by locator | No silent truncation: covered and uncovered locators are reported |
| Quotation matching | Exact by default over the stored representation; `whitespace`, `line_breaks` and `unicode_nfc` normalization only when requested and reported | A mismatch is answered only after the whole requested scope is read; uncertain (OCR, layout) text makes an otherwise matching result `inconclusive` rather than exact |
| Source comparison | `fresh` and `compare` acquire through the `web_open` path with `fresh_independent`; `integrity` re-hashes retained bytes | Never answered from a cache entry or a coalesced acquisition; differences reported per representation hash; contradictions never suppressed |

Reference host and platform risks are unchanged from PRP-004: the WSL2 x86-64 host is the evidence host.

## 5. Work packages and execution order

Each package follows the established workflow: a specification and plan, any needed Revision wording stopped for maintainer approval, implementation with focused tests, and one full validation and review at the end of the package.

### A01. Lifecycle completion

- Derived artifacts of PRPs 003 and 004 retained and expired with their parents; releasing or expiring an original makes its derivations unavailable, not orphaned.
- Restart: every reference made before it answers as unavailable; interrupted operations are reported as interrupted (§3.3).
- Concurrent publication, reads, release, expiry and cleanup at document volumes; storage exhaustion, interrupted staging, missing and corrupt bytes give explicit outcomes (T-439, T-440, T-490); guessed identifiers and hashes grant nothing (T-421); scoped revocation stops only affected work (T-422).

### A02. Cache and independent observations

- Close the recorded gaps: cache keys over credentials, representation, freshness and processing settings (T-438); private and personalized content never reused across contexts or exposed by diagnostics (T-437); hit, live, revalidation and offline answers distinguished and independent requests bypassing caches and coalescing (T-399, T-446); two live observations of identical bytes kept distinct (T-412).

### A03. Evidence tools

- `citation_get`: resolve a citation identity, or an artifact URI and locator, to source identity, capture time, representation, locator, bounded excerpt, extraction attribution and availability (T-414). How results carry citation identities is settled in A03's specification within the adopted schemas.
- `quotation_verify`: deterministic matching over the stored representation (T-415), as §4 states.
- `source_verify`: `fresh`, `compare` and `integrity` modes (T-413, T-416), as §4 states; integrity is never presented as truth.
- Capability discovery reports the three tools and their modes; 33 of 33 tools are enabled where configuration permits.

### A04. Optional intelligence

- `IntelligenceProvider` and the Ollama and OpenAI-compatible adapters, configured as §3.2 states; operators replace or disable endpoints by configuration alone (T-457, T-464).
- `document_read`'s `interpretation` (all four of its capabilities), `allow_model_assisted_ocr` and `ocr_provider`; `image_inspect`'s `interpretation`; `image_ocr`'s `allow_model_assisted` (TC-057).
- Attribution, disclosure, fallback and unavailability as §3.2 states (T-387, T-403, T-430, T-458, T-463).

### A05. Integration, regression and handoff

- `scripts/gate-evidence.sh` gains an `artifacts` milestone with `tests/artifacts-gates.toml`, A-G01 nesting the documents run.
- Large-document delivery demonstrated URI-first with metadata and excerpts (T-417, T-487, T-497, T-498).
- Documentation: intelligence configuration, disclosure scopes, cache modes, expiry, release and restart behavior, evidence limits.
- `ARTIFACTS-HANDOFF.md` with PRP-006's prerequisites.

## 6. Public tool enablement

| Tool or interface | PRP-005 disposition |
|---|---|
| `citation_get`, `source_verify`, `quotation_verify` | Enabled in A03 |
| `document_read`, `image_inspect`, `image_ocr` | Gain their optional intelligence inputs in A04 where an authorized provider is configured; otherwise those inputs keep answering unsupported |
| `capabilities_get` | Reports the evidence tools, their modes, and each intelligence capability as available, disabled or unavailable truthfully |
| `artifact_get`, `artifact_release`, HTTPS GET and MCP resource reads | Unchanged semantics, extended to generated representations |

All 33 public tools are enabled at the exit gate. No public schema change is expected; the inputs and the `Processing` record this milestone needs are already adopted (TC-057). If a package finds a change is needed, it is proposed as a Revision for maintainer approval before implementation.

## 7. Controlled fixtures and milestone acceptance gates

Use controlled fixtures: sources served locally that change, stay identical or disappear between observations; artifacts of every format family with known locators and quotations, including uncertain OCR text; corrupt, truncated and missing bytes; cross-application, user, agent and instance contexts; and a stand-in model server with scripted correct, malformed, hostile, slow and failing replies. The A-G labels are milestone evidence labels, not new acceptance criteria, as in PRP-002 §7.

| Gate | Fixture and measured assertion | Primary T references |
|---|---|---|
| A-G01 | Documents handoff verified; the documents gates re-run, nesting the extraction, retrieval and foundation gates | PRP-001 to PRP-004 regressions |
| A-G02 | Guessed and expired references, scoped revocation, concurrent publication, release and cleanup, storage exhaustion, interrupted writes, restart | T-421, T-422, T-439, T-440, T-490 |
| A-G03 | Cache hit, live, revalidation, offline and independent captures distinguished; cache-key variation; private-cache isolation; coalescing attribution, cancellation and independence | T-399, T-412, T-437, T-438, T-446 |
| A-G04 | Citations resolve while available and answer unavailable after expiry or release; quotations exact, normalized, mismatched, inconclusive and unavailable; fresh, compare and integrity verification against changed, unchanged, corrupt and missing fixtures | T-413, T-414, T-415, T-416 |
| A-G05 | Large binaries delivered by reference out of model context with decision-useful metadata, excerpts, scoped access and integrity; originals delivered with explicit limitations when processing is unavailable | T-417, T-463, T-487, T-497, T-498 |
| A-G06 | Each intelligence capability through the stand-in server: separate attributed representations, original language preserved, inference disabled or replaced by configuration with deterministic work unaffected, provider failure falling back with explicit limitations | T-387, T-403, T-457, T-464 |
| A-G07 | Release permissions, indistinguishable unknown answers, transfers in progress, repeated release, budget reclamation and inline availability re-run with generated and document artifacts | T-508–513 |
| A-G08 | Disclosure scopes refuse content before any byte is sent, on retry and fallback too; endpoints outside the instance's network scope unreachable; model output treated as data; another consumer's content never sent | T-430, T-458 |

Exercise wrong-context access to every new tool, cancellation and deadlines during inference and verification, and resource exhaustion. The live Ollama check is recorded in `ARTIFACTS-VALIDATION.md` beside the gates.

**Gate policy:** every gate passes on the evidence host for milestone completion. Criteria owned by PRP-006 stay partial, naming their owner. Do not mark a criterion verified from a partial gate.

### 7.1 Evidence record

As in PRP-003 §7.1: gate and mapped AD, T, TC and PC references; commit and clean-tree state; versions; exact command, time and result as PASS, FAIL, BLOCKED or NOT RUN; negative assertions with the observed evidence; scope measured and what remains. Report acceptance counts only from executed evidence.

## 8. Security stop conditions

Do not enable or claim the dependent capability if:

- Content reaches an intelligence endpoint without the caller's permission, the instance's capability and its disclosure scope, or a retry or fallback sends what the first attempt could not.
- An intelligence endpoint is reachable outside its instance's network scope, or its exception opens that address to browsers, parser workers or other providers.
- Model output is merged into source text, presented as deterministic or source-supplied, unattributed, or acted on as an instruction.
- A citation, quotation or verification result is answered from a different context's material, from a cache entry or coalesced acquisition where independence was requested, or reports truth, reliability or authenticity.
- A quotation mismatch is reported without reading the whole scope, or uncertain text is reported as an exact match.
- A reference made before a restart, an expiry or a release resolves to any bytes, or a guessed identifier or hash discloses whether a private resource exists.
- Cleanup deletes bytes an authorized reader is still transferring, or incomplete bytes are published.
- A dependency is unrecorded or unvalidated, or core processing needs an inference service, GPU, runtime download or model weights.

Report the blocker, keep valid independent progress, and propose compliant alternatives for review.

## 9. Handoff and next milestone

At completion provide reviewable changes, the dependency records, gate and regression evidence with the acceptance ledger, the live inference check, configuration documentation, and `ARTIFACTS-VALIDATION.md` and `ARTIFACTS-HANDOFF.md` with PRP-006's prerequisites. Do not start PRP-006 implementation until this milestone's gate is demonstrated and PRP-006 is reviewed.

## 10. Review points

Confirm the persistence direction (§3.3), the disclosure defaults for intelligence instances, the cache reuse and retention defaults, the evidence boundaries of independent verification, and the treatment of uncertain text in quotation matching.
