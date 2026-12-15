# Grenslan v0.1 · PRP-004 Documents, images and OCR

**Status:** Draft for maintainer review.  
**Baseline:** Architecture Revision 19, Documentation Checkpoint 018.

## 1. Objective and scope

Deliver authorized deterministic processing for PDF, images and supported Office formats, the supplied-file upload interface, and the `document_*` tools for every adopted format, including the native text formats whose processors PRP-003 builds (PRP-003 §3.3). Expose selective inspection and reading, exact find, tables, rendering, media extraction, image transforms and OCR as provided by the adopted contracts. Preserve original bytes, language, technical content and locator fidelity. Optional model-assisted OCR and translation are PRP-005 work.

## 2. Authority and prerequisites

Require the PRP-003 gate and handoff, authorized capture and artifact delivery, PRP-003's `ContentProcessor` layer and confined parser worker, immutable provenance and a reviewed worker boundary. Use Architecture, Decision Register and canonical schemas. Primary decisions include AD-369, AD-380–395, AD-397, AD-402–403, AD-412, AD-419–420 and AD-430. Apply TC-023–037 and TC-049–052, with TC-058 release regressions.

## 3. Implementation sequence

1. **D01 · Format and worker preflight.** Build the T-400 matrix with distinct support for inspect/read/find/tables/render/media/OCR as applicable. Evaluate actual library and binary versions, licensing, supported platforms, fidelity and offline use. Extend PRP-003's confined parser worker to these processors: isolated storage, no network access, bounded resources and cancellation. Keep authorization and artifact publication in the trusted service.
2. **D01a · Uploads.** Implement `POST /api/v1/uploads` (TC-024, TC-052): authenticated HTTPS `application/octet-stream`, limits enforced while streaming, observed media type and byte count validated, SHA-256 computed, staged bytes published atomically only after validation, interrupted, rejected and over-budget transfers cleaned up, supplied origin recorded distinctly from a live capture. Reuse the artifact store and authorization boundary.
3. **D02 · PDF and technical content.** Separate native text from OCR. Implement page and region locators, reading order, columns, tables, bounded rendering and scanned or mixed-page processing. Preserve units, symbols and cell coordinates. Report ambiguity and coverage explicitly; deliver eligible original bytes when processing fails.
4. **D03 · Images.** Resolve authorized originals and implement image inspection, bounded crop and thumbnail and applicable OCR. Validate configurable size, pixel and frame limits. Preserve origin and media metadata. Publish each transformation as an immutable derived artifact with its actual parent and method, through the derived-representation support PRP-003 adds to the artifact store.
5. **D04 · Office.** Support DOCX structure, XLSX cells/formulas/cached values and PPTX slide objects with stable locators and explicit support limits. Preserve formulas as data and distinguish absent cached values. Keep macros, external links, XML entities and embedded active content inert. Enforce expansion and recursion limits.
6. **D05 · Public tools and handoff.** Wire current document and image schemas, including the `document_*` tools over PRP-003's native text processors, through common dispatch, capability checks, budgets and result envelopes. Provide progressive selection and explicit partial results. Use authorized URI-first delivery for large originals and derivatives. Record representation identities, processing methods and unsupported cases for PRP-005.

## 4. Acceptance and exit gate

The D-G labels are milestone evidence labels, not new acceptance criteria, as in PRP-002 §7; `scripts/gate-evidence.sh` gains a `documents` milestone.

| Gate | Criteria | Required evidence |
|---|---|---|
| D-G01 | PRP-003 regressions | Extraction handoff verified; provenance, derived artifacts, upload and resource tests re-run. |
| D-G02 | T-400 | Enumerate every adopted format and its supported and unsupported sub-capabilities. |
| D-G03 | T-405–406 | Validate native, scanned, mixed, multicolumn and tabular PDF fixtures, region rendering, OCR and technical-symbol fidelity. |
| D-G04 | T-407–408 | Trace image discovery through processing and verify Office structure, formulas, cached results and slide objects against fixtures. |
| D-G05 | T-409–410 | Verify inert active content, denied external access, bounded expansion, memory and time, and truthful partial output. |
| D-G06 | T-418, T-442 | Process an authorized upload offline and deny arbitrary host paths. Run large document workloads alongside ordinary searches and check that searches make progress. |
| D-G07 | T-455–456, T-488 | Measure selective page/region work where supported, preserve originals after complex processing failures, and validate suitable outputs for image-capable and text-oriented clients. |

Exercise wrong-context input and output access, worker cancellation, resource exhaustion and format mismatch. Demonstrate authorized original fallback with extraction unavailable. Re-run affected PRP-003 provenance, upload and resource tests. Record the exact source revision, runtime, dependencies, commands and outcomes.

## 5. Review points

Confirm processor selections, OCR language data and licensing, locator conventions, fidelity thresholds and offline installation method. Record residual format limits and any approval needed before packaging.
