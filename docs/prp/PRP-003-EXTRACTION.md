# Grenslan v0.1 · PRP-003 Structured extraction and provenance

**Status:** Draft for maintainer review.  
**Baseline:** Architecture Revision 19, Documentation Checkpoint 018. Refresh against the accepted PRP-002 handoff before implementation.

## 1. Objective and scope

Turn authorized web captures and supplied files into bounded, source-addressable deterministic representations. Cover HTML/XHTML, plain text, Markdown, JSON, XML, CSV and TSV. Preserve the original, distinguish it from derived output and search metadata, and support progressive reading, exact finding and link enumeration. PDF, image and Office processing belongs to PRP-004. Comprehensive cache, evidence verification and optional intelligence belong to PRP-005.

## 2. Authority and prerequisites

Use the active Architecture, Decision Register, Tool and Provider Contracts and canonical schemas. Reuse PRP-002 capture, artifact and operation facilities, including explicit release. Apply TC-016–017, TC-023–028, TC-034–037, TC-049–052 and TC-058 where applicable. Primary decisions are AD-380–384, AD-389–392, AD-394–395, AD-397, AD-402–403, AD-408–412, AD-418–421 and AD-430. Record exact AD/TC/PC mappings by work package before implementation.

Implementation requires a demonstrated PRP-002 gate, its retrieval handoff and maintainer review of this PRP. Confirm acquisition returns sufficient source and capture identity and that worker isolation, retention and upload semantics are enforceable with existing contracts.

## 3. Implementation sequence

1. **E01 · Input resolution.** Resolve authorized capture and artifact references and implement authenticated upload through the adopted interface. Enforce limits during streaming, validate observed media and byte count, compute SHA-256, and commit staged originals only after successful validation. Clean up interrupted, rejected and over-budget transfers. Reuse the reference store and authorization boundary.
2. **E02 · Format and parser boundary.** Preflight Trafilatura and native-format parsers against fidelity, dependency licensing and isolation requirements. Detect mislabeled inputs within bounded inspection limits. Route malformed, ambiguous and unsupported inputs to explicit outcomes. Disable active content and parser-originated network access. Bound bytes, nesting, expansion, CPU, memory and elapsed time.
3. **E03 · Deterministic representations.** Preserve headings, links, code, lists and tables where supported. Preserve original language. Capture requested and final URL, method, capture time, media type, cache disposition and genuine parent identity. Generate stable locators within immutable representations. Distinguish duplicate URL, identical bytes and related or syndicated sources without inferring corroboration.
4. **E04 · Progressive tools.** Implement `web_read`, `web_find` and `web_links` through common dispatch and capability discovery. Bind continuation to the authorized context, capture, representation and query or selection, as prescribed by the contract. Return bounded parts and explicit coverage or limitation information. Keep capture inspection scoped to the selected capture.
5. **E05 · Delivery and handoff.** Make authorized originals and representations available through existing resource interfaces, with contract-permitted inline results. Ensure revocation, expiry, explicit release and active transfers retain their adopted semantics. Document the parser interface, provenance and locator contract for PRP-004.

## 4. Acceptance and exit gate

| Criteria | Required evidence |
|---|---|
| T-391 | Fixtures distinguish canonical URL duplication, byte identity and syndicated or related sources. |
| T-401–402 | Golden HTML preserves structures and attribution. Mislabeled, malformed and unsupported fixtures produce explicit, bounded dispositions. |
| T-404 | Exact finding returns stable locators, surrounding text and bounded continuation without embeddings. |
| T-411 | Public results distinguish discovery snippets from captures and carry the required acquisition metadata. |
| T-489 | Cap a multi-section result, verify omitted content is identified, then resume and verify source attribution is preserved. |

Also exercise cross-context access, malformed continuations, interrupted uploads, parser isolation, unavailable representations and artifact integrity. Run relevant PRP-001/002 regressions, including release and resource reads. Gate on executed evidence and a reviewed handoff. Record criterion, fixture, command, revision, runtime, observed outcome and remaining scope.

## 5. Review points

Confirm format and parser support, hostile-input containment, locator stability across processing revisions, and which later document capabilities stay disabled. Record library pins and actual limitations before enablement.
