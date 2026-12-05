# Grenslan v0.1 · PRP-005 Artifact lifecycle and verification

**Status:** Draft for maintainer review.  
**Baseline:** Architecture Revision 19, Documentation Checkpoint 018.

## 1. Objective and scope

Complete authorized artifact access, bounded caching, integrity, evidence verification and optional processing. Extend the retained-resource path built in PRP-002 and the representation producers from PRPs 003 and 004. Preserve independent original and deterministic access when optional providers are unavailable.

## 2. Authority and prerequisites

Require the retrieval, extraction and document gates and their handoffs, plus a reviewed persistence choice and applicable resource contracts. Use AD-369, AD-379, AD-390–395, AD-397–398, AD-401–405, AD-406–414, AD-420–422, AD-430–431 and AD-435. Apply TC-009, TC-015, TC-033–041, TC-051–052, TC-055 and TC-057–058.

## 3. Implementation sequence

1. **A01 · Lifecycle.** PRP-002 (R07.1 and its follow-ups) already built the owner-scoped artifact store with immutable bytes, verified reads, expiry, delivery grace, revocation, active-reader coordination, budget reclamation after the last reader, and explicit release across the tool, HTTPS download and MCP resource paths. Complete what remains for the representations of PRPs 003 and 004: retention and cleanup of derived artifacts with their parents, and the lifecycle under concurrent readers and writers at their volumes. On restart, unrecoverable temporary references are invalidated or reported as interrupted, as the decision register requires; there is no recovery of artifacts across a restart unless a persistence choice under AD-406 is reviewed and approved first. Validate any such choice against actual durability and operational needs.
2. **A02 · Cache and independent observations.** Key reuse by relevant authorization, source, request and processing scope. Permit public reuse only under the adopted policy. Distinguish fresh retrieval, cache hit, revalidation, offline use and independent capture. Keep distinct live observations even when byte digests match. Test interrupted writes, concurrency, storage exhaustion, corruption and missing bytes.
3. **A03 · Evidence tools.** Implement `citation_get`, `source_verify` and `quotation_verify` through authorized dispatch. Resolve citations to an actual capture, representation and locator. Use contract-authorized fresh acquisition for independent source verification. Report exact quotation match, mismatch or unavailable, including applicable coverage. Verify bytes with independent digests and make no factual-truth determination from integrity or duplication.
4. **A04 · Optional processing.** Implement reviewed provider interfaces and explicit authorization for translation and model-assisted OCR. Preserve originals and deterministic outputs and attribute provider, method, source representation and processing limitations. Enforce disclosure before sending content, including retry and fallback. Record dependency/weight licensing, compatibility and offline behavior.
5. **A05 · Integration handoff.** Demonstrate URI-first independent delivery of large documents with useful metadata and relevant excerpts. Hand off supported cache modes, expiry/reference behavior, optional capability configuration and evidence limits for PRP-006.

## 4. Acceptance and exit gate

The A-G labels are milestone evidence labels, not new acceptance criteria, as in PRP-002 §7; `scripts/gate-evidence.sh` gains an `artifacts` milestone.

| Gate | Criteria | Required evidence |
|---|---|---|
| A-G01 | PRP-001 to 004 regressions | Retrieval, extraction and document handoffs verified; artifact store, release and resource tests re-run. |
| A-G02 | T-387, T-403, T-430 | Provider unavailable, denied disclosure, and authorized optional processing show deterministic fallback, source-language preservation and distinct attribution. |
| A-G03 | T-399, T-412–417 | Show cache/freshness distinctions, independent captures, integrity and source/quotation verification using controlled changes and unavailable fixtures. |
| A-G04 | T-421–422, T-437–440, T-490 | Test guessed and expired references, scoped credential revocation, private-cache isolation, cache-key variation, concurrent cleanup and storage exhaustion. |
| A-G05 | T-446, T-457–458, T-463–464 | If coalescing is enabled, test attribution, cancellation and independence. Disable and replace inference via configuration, check fallback disclosure, and retrieve originals with explicit limitations. |
| A-G06 | T-487, T-497–498 | Fetch large binaries out of model context. Verify resolvable references, decision-useful metadata, scoped access and integrity when consumers inspect or import resources independently. |
| A-G07 | T-508–513 | Regress release permissions, indistinguishable unknown responses, in-progress transfers, repeated release, budget reclamation and inline availability. |

Include cross-application, user, agent and instance fixtures. Test release, expiry and revocation under concurrent reads and writes. Demonstrate authorized originals without optional providers and explicit outcomes for failed or interrupted work. Record the exact revisions, commands, outcomes and remaining cross-milestone criteria.

## 5. Review points

Confirm persistence, cache reuse and retention defaults, optional provider disclosure policy and the evidence boundaries for independent verification.
