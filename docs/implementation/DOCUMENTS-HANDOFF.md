# Documents handoff (PRP-004)

This is the handoff for the documents milestone (PRP-004 §9). It summarizes what was built, how it was validated, what remains open and what the next milestone needs. The details are in [`DOCUMENTS-VALIDATION.md`](DOCUMENTS-VALIDATION.md); the executed gate evidence is in [`evidence/DOCUMENTS-GATES-2026-12-18.md`](evidence/DOCUMENTS-GATES-2026-12-18.md); configuration is in [`SERVICE-CONFIGURATION.md`](SERVICE-CONFIGURATION.md) §7e to §7j; dependencies and their licenses are in [`DEPENDENCIES.md`](DEPENDENCIES.md); the status of every architecture acceptance criterion is in [`ACCEPTANCE-STATUS.md`](ACCEPTANCE-STATUS.md).

## 1. Outcome

The documents milestone gate is demonstrated. On 2026-12-18, `scripts/gate-evidence.sh --milestone documents --require-demonstrated` ran on commit `d97c82e` with a clean tree. D-G01 to D-G08 passed, including D-G01's full rerun of the extraction gates, the retrieval gates with their browser runs and the foundation gates ([`evidence/DOCUMENTS-GATES-2026-12-18.md`](evidence/DOCUMENTS-GATES-2026-12-18.md); DOCUMENTS-VALIDATION §6). `scripts/check.sh --run-slow` on the same commit passed 6,437 tests and skipped 318, the browser tests, which run in the browser image under D-G01. No test failed.

PRP-004 owns twelve acceptance criteria, and all twelve are now verified: T-400, T-405 to T-410, T-418, T-442, T-455, T-456 and T-488. T-425, which PRP-002 owns, is verified as well: its only remaining portion was the parser workers. ACCEPTANCE-STATUS.md now counts 49 verified, 79 partial and 13 unverified, of 141.

Nothing is released.

## 2. Changes by work package

| Package | What it delivered | Record |
|---|---|---|
| D01 | Processor preflight and license review; OOXML detection; worker protocol with framed replies and attachments; non-dumpable workers; inspect-only `pdf`, `image` and `office` providers; the format matrix | DOCUMENTS-VALIDATION §1, §2, §3 |
| D02 | `POST /api/v1/uploads` with detection in the confined worker and exact-owner captures; `document_open`, `document_inspect`, `document_read`, `document_find` and `document_tables` over the text formats | §4, §5 |
| D03 | PDF reading, finding, tables, rendering and images by page and region; `tesseract` OCR; `pdf-layout` (Docling in a confined fork server, the PDF's own characters); uncertainty on the wire (Tool Contract revision 22) | §2a to §2c |
| D04 | `image_open`, `image_inspect`, `image_transform` and `image_ocr` for PNG, JPEG, WebP, TIFF, GIF and SVG; metadata kept on transforms; SVG behind a linear pre-scan | §2d |
| D05 | DOCX, XLSX (sheet by sheet) and PPTX reading, finding, tables and images with python-docx, openpyxl and python-pptx; a pre-scan refusing DTDs and non-UTF encodings in every XML part; hidden content left out unless named | §3a |
| D06 | The documents milestone in the gate tooling (`tests/documents-gates.toml`), the gates' missing evidence, the gate run, this handoff | §6 |

## 3. Enabled tools and providers

30 of the contract's 33 tools are enabled where configuration and credential permit them: the 19 of PRP-003, the seven `document_*` tools and the four `image_*` tools. `citation_get`, `source_verify` and `quotation_verify` are PRP-005's and are reported unsupported. Uploads are a permission (`upload`), not a tool.

Providers added (family, capabilities):

| Provider | Family | Serves |
|---|---|---|
| `pdf` | content | inspect, read, find, tables, render, media for PDF |
| `pdf-layout` | content | read, find, tables for PDF pages with Docling's layout and table models |
| `tesseract` | ocr | recognition of PDF pages and regions and of image frames |
| `image` | content | inspect, transform, SVG text for PNG, JPEG, WebP, TIFF, GIF, SVG |
| `office` | content | inspect, read, find, tables, media for DOCX, XLSX, PPTX and their macro-enabled forms |

What each format supports and refuses: the format matrix, DOCUMENTS-VALIDATION §1. Render is refused for Office content; `docs/guides/OFFICE-RENDERING.md` describes converting outside Grenslan.

## 4. Representations, methods and locators

- **Representations.** An original (web capture or upload) has derived `structured` and `text` representations, each an artifact naming its parent, its processing record and the original's capture. A PDF is derived per page window and method; a workbook per sheet; a DOCX or PPTX whole. Renders, extracted images and transforms are `image` artifacts derived from the artifact they were made from. A stored representation is digest-checked on every use.
- **Processing methods.** `native` (the parser's own reading), `layout` (Docling), `ocr` (Tesseract), `render` (a PDF page or region drawn by MuPDF), `media` (an image a PDF holds), `embedded` (an image an Office file holds, with where it is placed), `pillow-transform` and, for an SVG, `mupdf-svg+pillow-transform`. Each record names the provider instance, the library versions and the request's material settings (pages, region, dpi, sheet, slide, object, operation).
- **Locators.** `page` with an optional `region` in points; `region` in displayed pixels for images, and `frame` for a frame of an animated or multipage image; `sheet` with `cells` in A1 form; `slide` with `object`; `section` for a PDF outline entry or a DOCX heading in an inspection's structure, `paragraph` with `section` and `heading` (a DOCX's headers, footers, footnotes and endnotes are sections of those names); `path`, `record` and `whole` as in PRP-003; `offset` for a span across several pages or slides, by its character range. (`element` is the browser sessions' locator.)
- **Uncertainty.** OCR text, and layout cells or blocks a region cuts through, carry `uncertain`, with `confidence` and `confidence_method` where the recognizer gives one. Nothing invented is reported exact.

## 5. Security decisions and runtime constraints

- Nothing is parsed, rendered or recognized in the service process. The worker profiles (SERVICE-CONFIGURATION §7j) have no network, a private read-only root, their own namespaces, memory and CPU limits, small private temporary storage and non-dumpable memory; a program a worker executes would be dumpable again, so Tesseract runs in process.
- Hostile input is bounded before parsing: archive entry count and expansion, XML parts declaring a document type or encoded other than UTF-8 or UTF-16, SVG entities, nesting and `<use>` fan-out, image pixel counts before decoding, PDF object loops.
- Macros, embedded objects, ActiveX controls, external links and data connections are counted, never run, opened or followed; linked pictures and SVG references are never fetched.
- Every image a worker produces is checked again in a separate confined run before it is published.
- Uploads are published only after detection, belong to the exact context that uploaded them, and leave nothing behind when refused, interrupted or canceled. A host path is never input.
- Document work is heavy at admission: it never takes the slots kept for searches.

## 6. Open risks and limitations

- **Office:** files are read as stored, never laid out or recalculated; DOCX hidden text is read like other text; charts, diagrams, pivot tables and comments are counted, not read. DOCUMENTS-VALIDATION §4.
- **PDF layout:** about 5 s a page on a CPU and 3 GiB of worker memory; a two-row header is read as one row and empty cells are left out of the model's grid; on a GPU the models are loaded for every call.
- **Images:** an SVG is drawn without its stylesheets; WebP needs about 8 bytes of memory per pixel to open.
- **Platforms:** one validated host (WSL2, x86-64); AppArmor hosts, arm64 and rootless Docker are untested. The aarch64 wheels' bundled code is not inventoried for licenses.
- **Persistence:** representations, continuation tokens and the layout failure memory do not survive a restart.
- **Python 3.17:** PyMuPDF 1.28.2 uses `typing.ByteString`, removed in 3.17.

## 7. Deferred work

- An optional Office converter provider: `PROPOSAL-OFFICE-CONVERTER.md`, not adopted.
- Carried from earlier milestones: AppArmor-host testing, alternative browsers and the browser redistribution review (RETRIEVAL-HANDOFF), regular-expression find (EXTRACTION-HANDOFF).
- Later milestones, per PRP-000: expiring references, bounded cache, verification and optional intelligence (PRP-005); packaging, SDK, CLI and conformance, including a clean installation running extraction (PRP-006). ACCEPTANCE-STATUS.md names what each partial or unverified criterion still needs.

## 8. PRP-005 prerequisites

PRP-004 §9 says not to start PRP-005 implementation until this milestone's gate is demonstrated and PRP-005 is reviewed. Before then: maintainer review of this handoff, the gate reports and ACCEPTANCE-STATUS.md, and a reviewed PRP-005.

What PRP-005 can build on:

- **Artifact identities.** Every original and derived artifact has an identity, a parent chain to its original, a processing record and a digest; uploads are supplied captures (`origin: supplied`, `method: upload`). Expiring references and release apply to them unchanged.
- **Locators.** The page, region, sheet, slide, paragraph, path and record locators above resolve back to text through the stored representation, which citation and quotation verification can use.
- **Uncertainty.** Uncertain text is marked item by item, so verification can refuse to treat it as exact.

What PRP-005 must not assume:

- That representations, tokens or failure memory persist across a restart.
- That an Office file has page numbers, or that a rendered page exists for it.
- That OCR or layout output is exact: only `native` text of a PDF, the text formats and Office files is the file's own.
