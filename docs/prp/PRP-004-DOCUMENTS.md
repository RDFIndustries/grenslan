# Grenslan v0.1: Documents, Images and OCR PRP

| Attribute | Value |
|---|---|
| PRP | PRP-004-DOCUMENTS |
| Project | Grenslan |
| Owner | RDF Industries, Inc. |
| Product target | v0.1, milestone 4 of 6 |
| Architecture | v0.1, Revision 33, Documentation Checkpoint 032 |
| Architecture decisions | AD-365 through AD-438 (74) |
| Architecture acceptance criteria | T-384 through T-528 (145) |
| Tool Contract | Revision 21; wire 1.0; TC-001 through TC-064 |
| Provider Contract | Revision 20; internal 1.0; PC-001 through PC-067 |
| Prerequisite | PRP-003 extraction milestone demonstrated (`EXTRACTION-GATES-2026-12-16.md`, E-G01 to E-G08) and its handoff, `EXTRACTION-HANDOFF.md` |
| Status | Adopted by maintainer, 2026-12-16 |
| Scope | Supplied-file uploads; the `document_*` and `image_*` tools for every adopted format; PDF, image, OCR and Office processing in confined parser workers |
| Date | 2026-12-16 (Pacific) |

## 1. Objective and exit deliverable

Let an authorized consumer bring a document or image into Grenslan, by URL, by an artifact it already holds or by direct upload, and inspect, read, search, tabulate, render and transform it selectively with stable locators, provenance and explicit limits. Processing is deterministic and runs in confined parser workers extended from PRP-003's. Where processing is impossible, the authorized original stays deliverable.

Grenslan presents what a document contains. It does not summarize, translate, judge truth or depend on an LLM, GPU or embeddings. Model-assisted OCR and translation (TC-057) belong to PRP-005.

**Definition of done:** An authorized MCP client and REST client upload a controlled PDF, image and Office fixture over HTTPS, and open the same formats from URLs and existing artifacts. `document_open` reports format, size, digest, counts, origin and capabilities without full extraction. `document_inspect`, `document_read`, `document_find`, `document_tables`, `document_render` and `document_media` work selectively by page, region, section, sheet, slide or record, and the `image_*` tools inspect, crop, thumbnail and OCR images. The native text formats from PRP-003 work through the `document_*` tools too. Native, scanned, mixed, multicolumn, tabular, technical and hostile fixtures give truthful results: preserved symbols and cells or marked uncertainty, explicit partial and unsupported outcomes, inert active content, enforced limits. Derived output names its parent and method. Large binaries are delivered by authorized reference. Another context's uploads and artifacts are not disclosed. Regression and milestone gate evidence is recorded.

## 2. Required reading and prerequisite gate

Before any source modification, read `AGENTS.md`, the Architecture and Decision Register, both contracts with their schemas and interfaces, `PRP-000-MASTER.md`, this PRP, and the PRP-003 records: `EXTRACTION-HANDOFF.md` (§8 lists what this milestone may build on and must not assume), `EXTRACTION-VALIDATION.md`, `ACCEPTANCE-STATUS.md` and `SERVICE-CONFIGURATION.md`.

**Primary architecture authority:** AD-369, AD-380–395, AD-397, AD-402–403, AD-412, AD-419–420, AD-430 and AD-437 (the service re-validates what a confined worker returns). All other adopted requirements remain in force.

**Primary contract authority:** TC-023–037, TC-049–052 and TC-058 (release regressions). PC-039–047, PC-050, PC-052–054, PC-056–058 and PC-062.

**Acceptance criteria (PRP-000 §5):** T-400, T-405–410, T-418, T-442, T-455–456 and T-488. T-409 and T-410 are partial from PRP-003 with their text-format portions.

### 2.1 Baseline from PRP-003

| Item | State |
|---|---|
| Gate run | E-G01 to E-G08 passed at commit `942a031`, 2026-12-16, on the WSL2 x86-64 host (Python 3.15.2); retrieval and foundation gates passed again under E-G01 |
| Acceptance ledger | 36 verified, 85 partial, 20 unverified, of 141 |
| Enabled tools | 19: PRP-002's 16 plus `web_read`, `web_find` and `web_links` |
| Content layer | `native-text` content provider implementing `InspectProcessor`, `ReadProcessor` and `FindProcessor` for HTML/XHTML, plain text, Markdown, JSON, XML, CSV and TSV, selected by `routing.content` |
| Parser worker | `grenslan.extraction.worker.run_extraction`: one confined short-lived worker per extraction, protocol v3, no network, 1 MiB tmpfs, data-segment and CPU limits, replies checked by `replies.parse_reply` |
| Representations | `Derivations` derives `text` and `structured` once per original; derived artifacts name parent, processing and capture and end with the original |
| Detection | PDF, images, ZIP-based and other binary signatures are reported as unsupported |
| Not to assume | An upload ingress; binary formats, native libraries or OCR in the worker; persistence of representations, tokens or reuse records across a restart |

Confirm the maintainer's review of the handoff, the gate report and the acceptance recheck before implementation. Rerun the PRP-003 regressions named in D-G01.

## 3. Scope and sequencing

### 3.1 In scope

- `POST /api/v1/uploads` (TC-024, TC-052) with supplied-origin captures.
- `document_open`, `document_inspect`, `document_read`, `document_find`, `document_tables`, `document_render`, `document_media`, `image_open`, `image_inspect`, `image_transform` and `image_ocr` through common dispatch, profiles, capability discovery and the result envelope.
- Processors meeting PC-040 for PDF, DOCX, XLSX, PPTX, PNG, JPEG, WebP, TIFF, GIF and SVG, and the existing native text processor through the `document_*` tools.
- A replaceable `OCRProvider` (PC-047).
- Parser worker profiles for formats that need native code, more memory or scratch space.
- Admission of document work so that it cannot starve ordinary searches (T-442).
- Controlled and hostile fixtures, dependency and license records, gate evidence, documentation and the handoff to PRP-005.

### 3.2 Upload ownership (maintainer ruling A, 2026-12-16)

An uploaded artifact belongs to the exact context that uploaded it, application, user, agent and instance, like every other artifact (AD-397). TC-024's MCP consumer can use an upload's URI only when it asserts the same trusted context the upload did. No visibility is widened for supplied files. A cross-context use is refused with the same `not_found` as any other unknown artifact, and a test shows it.

### 3.3 Supplied origin

An upload has no URL, so it cannot use the store's live-capture identity (owner and final URL). D02 adds a capture kind for supplied content: its own `source_id` per upload, the supplied origin, the acquisition time and the sanitized `Grenslan-File-Name` label, never presented as a live web capture (AD-395, TC-023). The exact record is settled in D02's specification.

### 3.4 Sequencing (maintainer ruling C, 2026-12-16)

Uploads and the `document_*` tools over the native text formats come first (D02), so that consuming applications can integrate before the binary formats exist. PDF, image and Office processors then plug into tools that are already enabled. This is sequencing only, not a change of scope or contract.

### 3.5 Out of scope

| Subsequent milestone | Work |
|---|---|
| PRP-005-ARTIFACTS | Expiring-reference lifecycle and cache, `citation_get`, `source_verify`, `quotation_verify`, optional inference, model-assisted OCR and translation (TC-057) |
| PRP-006-INTEGRATION | Distribution, SDK, CLI and full conformance |

No semantic search, embeddings, summaries, translation or model-based extraction as a requirement; no permanent store; no audio, video or specialized engineering formats (PC-040 leaves them optional).

## 4. Implementation-specific preflight

Record results in a new `docs/implementation/DOCUMENTS-VALIDATION.md` as they are obtained. Pin versions only after verification against primary documentation, the lock and tests. Candidates are those PC-043, PC-047 and PC-054 name; others may be evaluated.

**Licensing (maintainer ruling, 2026-12-16):** Grenslan supplies no pre-built image. Users download third-party components and build the image themselves. AGPL-licensed processors, such as PyMuPDF and MuPDF, are therefore not excluded from selection. Each selected component's license, notices and obligations are still recorded in `DEPENDENCIES.md` and the image recipe (AGENTS.md §8, PC-011, PC-054).

| Choice | Initial direction | Required proof before dependent enablement |
|---|---|---|
| PDF native text and rendering | pypdfium2 and pypdf; PyMuPDF evaluated alongside | Versions and licenses of the package and its native library; page text and reading order, page and region rendering at bounded resolution, selective page access without parsing the whole file; behavior on encrypted, malformed, huge-page and object-bomb fixtures |
| PDF layout and tables | Docling as the initial layout candidate; pdfplumber or the PDF engine's own table extraction as alternatives | Multicolumn order, table cells and merged cells against golden fixtures; uncertain structure is marked, never invented (PC-044); model weights, if any, bundled at build time with their own licenses, never fetched at runtime |
| OCR | Tesseract behind `OCRProvider`; alternatives evaluated, not required | Version, license, language data selection and size; language data installed at build time; accuracy on scanned and mixed-page fixtures; per-region work; time and memory per page |
| Images | Pillow; a restricted SVG renderer with no external references, scripts or fonts fetched | Decompression-bomb, pixel, frame and dimension limits; EXIF and orientation handling; crop, thumbnail, rotate and convert produce new derived artifacts |
| Office | python-docx, openpyxl, python-pptx over defusedxml-guarded ZIP parts | ZIP entry count, ratio and total expansion limits; no macro execution, external links or entity expansion; formulas kept as data and cached values distinguished from absent ones |
| Worker profiles | The PRP-003 worker for text formats; a separate profile per format family that needs native code, more memory or scratch space | Each profile's root, rlimits and tmpfs are stated and measured; probes inside it show no network, service files, secrets or sockets; one profile's limits never loosen another's |
| Admission | Document and OCR work bounded by its own concurrency next to `service/admission.py` | Under a large document workload, ordinary searches keep completing within their budgets (T-442) |
| Uploads | Streaming ingest into the artifact store's publish path | Limits enforced while streaming; digest computed in flight; interrupted, over-budget and rejected uploads leave nothing published or staged |

Reference host and platform risks are unchanged from PRP-003: the WSL2 x86-64 host is the evidence host; arm64, rootless Docker and AppArmor hosts remain open risks. A host where a worker profile cannot be confined fails closed for the formats that need it, while acquisition, uploads and original delivery keep working.

## 5. Work packages and execution order

Each package follows the PRP-003 workflow: a specification and plan, any needed Revision wording stopped for maintainer approval, implementation with focused tests, and one full validation and review at the end of the package.

### D01. Preflight and worker profiles

- Complete the §4 preflight; record versions, licenses, notices, fidelity and cost results.
- Extend the parser worker with per-family profiles and the protocol changes binary input needs (large bodies, selected pages or regions, derived binary output), keeping re-validation of every reply.
- Build the format matrix (T-400) with separate entries for inspect, read, find, tables, render, media and OCR per format; detection reports the binary formats by signature.

### D02. Uploads and document tools over the native text formats

- `POST /api/v1/uploads` per TC-024 and TC-052: authenticated HTTPS `application/octet-stream`, limits enforced while streaming, observed media type and byte count validated, SHA-256 computed, published atomically only after validation, HTTP 201 with `UploadResult`, no partial artifact on any failure. Exact-owner scope (§3.2), supplied-origin capture (§3.3).
- `document_open`, `document_inspect`, `document_read`, `document_find` and `document_tables` over the native text processor, from URLs, existing artifacts and uploads; `document_open` reports format discrepancies and unknown metadata as unknown (TC-025).
- Supplied and retained content processed with no network access (T-418); arbitrary host paths confer nothing.

### D03. PDF and technical content

- Native text separated from OCR; page, region, section and table locators; reading order and columns; bounded page and region rendering (`document_render`); embedded media (`document_media`); scanned and mixed pages through `OCRProvider`.
- Units, symbols and cell coordinates preserved or marked uncertain (T-406); selective page and region work without processing the whole document where supported (T-455).
- Coverage and ambiguity reported; the original delivered when processing fails (T-456).

### D04. Images and OCR

- `image_open`, `image_inspect`, `image_transform` and `image_ocr` for PNG, JPEG, WebP, TIFF, GIF and SVG, from image search results, URLs, artifacts and uploads (T-407).
- Size, pixel and frame limits; each transformation published as an immutable derived artifact naming its parent, geometry and method (PC-046).
- Suitable outputs for image-capable and text-oriented clients (T-488).

### D05. Office

- DOCX structure, XLSX cells, formulas, cached values and merges, PPTX slides and objects, with stable locators and explicit limits (T-408).
- Macros, external links, XML entities and embedded active content kept inert; expansion and recursion bounded (T-409, T-410).

### D06. Integration, regression and handoff

- `scripts/gate-evidence.sh` gains a `documents` milestone with `tests/documents-gates.toml`, running every D-G gate with the PRP-003 extraction gates as regressions.
- Documentation: configuration of processors, OCR language data, worker profiles and limits; supported structure per format; known limitations.
- `DOCUMENTS-HANDOFF.md`, including representation identities, processing methods and unsupported cases PRP-005 builds on.

## 6. Public tool enablement

| Tool or interface | PRP-004 disposition |
|---|---|
| `POST /api/v1/uploads` | Enabled for credentials permitted to upload |
| `document_open`, `document_inspect`, `document_read`, `document_find`, `document_tables` | Enabled in D02 for the native text formats; extended to PDF and Office in D03 and D05 |
| `document_render`, `document_media` | Enabled in D03 for PDF; extended to Office where supported |
| `image_open`, `image_inspect`, `image_transform`, `image_ocr` | Enabled in D04 |
| `capabilities_get` | Reports the new tools, formats, sub-capabilities and limitations truthfully |
| `artifact_get`, `artifact_release`, HTTPS GET and MCP resource reads | Extended to uploads and binary derived artifacts, with unchanged authorization, expiry and release semantics |
| `citation_get`, `source_verify`, `quotation_verify` | Deferred to PRP-005 |

At most 30 public tools are enabled at the exit gate. No public schema change is expected. If a package finds that one is needed, it is proposed as a Revision for maintainer approval before implementation. Tool Contract revision 22 (approved 2026-12-16) is such a Revision: it adds the optional `uncertain`, `confidence` and `confidence_method` to `Content` and `Match` so that OCR and other uncertain text is marked (TC-051).

## 7. Controlled fixtures and milestone acceptance gates

Use controlled fixtures: native, scanned, mixed, multicolumn, tabular and technical PDFs; each image format, including animated and multi-frame; DOCX, XLSX and PPTX with formulas, merges and embedded objects; and hostile inputs (decompression and ZIP bombs, object-stream loops, oversized pages and pixels, macros, external links, XML entities, scripted SVG, encrypted and malformed files). The D-G labels are milestone evidence labels, not new acceptance criteria, as in PRP-002 §7.

| Gate | Fixture and measured assertion | Primary T references |
|---|---|---|
| D-G01 | Extraction handoff verified; PRP-003 provenance, derived-representation, inspection, continuation and resource tests re-run with the extraction gates | PRP-003 regressions |
| D-G02 | Every adopted format and its supported and unsupported sub-capabilities enumerated and reported by `capabilities_get` and `document_open` | T-400 |
| D-G03 | Native, scanned, mixed, multicolumn and tabular PDFs: page locators, region rendering, OCR, symbol and cell fidelity or marked uncertainty | T-405, T-406 |
| D-G04 | Image discovery through processing keeps media type and origin; Office structure, formulas, cached values and slide objects match fixtures | T-407, T-408 |
| D-G05 | Active content inert, external access denied, expansion, memory and time bounded, partial output labeled, for binary formats and again for the text formats | T-409, T-410 |
| D-G06 | An authorized upload processed offline and labeled supplied; arbitrary host paths and cross-context URIs refused; searches progress under a large document workload | T-418, T-442 |
| D-G07 | Selective page and region work measured; originals preserved after complex failures; suitable outputs for image-capable and text-oriented clients | T-455, T-456, T-488 |
| D-G08 | Inside each worker profile: no network, files, secrets or sockets; a crash, hang or memory blow-up ends one request with an explicit issue while others complete; malformed worker replies refused | T-409, T-410 (worker portions) |

Exercise wrong-context input and output access, worker cancellation, resource exhaustion, interrupted and over-budget uploads, and format mismatch. Demonstrate authorized original fallback with extraction unavailable.

**Gate policy:** every gate passes on the evidence host for milestone completion. Criteria owned by later milestones stay partial, naming their owner. Do not mark a criterion verified from a partial gate.

### 7.1 Evidence record

As in PRP-003 §7.1: gate and mapped AD, T, TC and PC references; commit and clean-tree state; versions; exact command, time and result as PASS, FAIL, BLOCKED or NOT RUN; negative assertions with the observed evidence; scope measured and what remains. Report acceptance counts only from executed evidence.

## 8. Security stop conditions

Do not enable or claim the dependent capability if:

- Parsing, rendering or OCR runs outside a confined worker, a worker can reach the network, service files, secrets or sockets, or a confinement failure is bypassed rather than reported.
- A macro, script, external link, external entity or embedded object can execute or initiate access.
- A hostile input can exhaust the service's memory or CPU, stall unrelated requests or searches, or produce output the service accepts without re-validation.
- An upload is published before validation completes, leaves staged bytes after failure, or is visible to another context; a host path is accepted as input.
- A locator, continuation token or artifact URI grants access across contexts, or a derived artifact misstates its parent, method or coverage.
- A cell, symbol or OCR result is invented rather than marked uncertain, or incomplete processing is reported as complete.
- A dependency is unrecorded or unvalidated, or processing needs a runtime download, network access, an LLM, a GPU or embeddings.

Report the blocker, keep valid independent progress, and propose compliant alternatives for review.

## 9. Handoff and next milestone

At completion provide reviewable changes, the dependency and license records, each worker profile's confinement evidence, the format matrix, configuration documentation, gate and regression evidence with the acceptance ledger, and `DOCUMENTS-VALIDATION.md` and `DOCUMENTS-HANDOFF.md` with PRP-005's prerequisites. Do not start PRP-005 implementation until this milestone's gate is demonstrated and PRP-005 is reviewed.

## 10. Review points

Confirm processor selections and their licenses, OCR language data, worker profiles and limits, locator conventions for pages, regions, sheets and slides, fidelity thresholds, and the offline build method. Record residual format limits.
