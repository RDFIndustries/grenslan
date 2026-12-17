# Documents validation

Validation record for document processing (PRP-004): the format matrix, the processor preflight, worker measurements and the checks run. Authority: PRP-004 §4 and §5; AD-380–389, AD-403, AD-419–420, AD-437; PC-039–047, PC-050; TC-024–029, TC-052; T-400, T-418.

## 1. Format matrix

What each format offers, per sub-capability, and which provider offers it. `supported` means a registered implementation declares it today; `planned (Dnn)` names the PRP-004 deliverable that adds it; `n/a` means the sub-capability has no meaning for the format. `tests/unit/extraction/test_format_matrix.py` checks the inspect, read, find and tables columns against the implementations' declarations.

The `document_*` tools serve these columns: `document_inspect` the inspect column, `document_read`, `document_find` and `document_tables` the read, find and tables columns, for uploads and web captures alike. `document_open` reports, per document, the row of its detected format as each tool's status (`tests/unit/service/test_document_open.py`), and `capabilities_get` reports the columns for the configured providers (`test_document_tools_are_enabled_with_native_text`).

| Format | Inspect | Read | Find | Tables | Render | Media | OCR | Transform | Provider |
|---|---|---|---|---|---|---|---|---|---|
| html | supported | supported | supported | supported | n/a | n/a | n/a | n/a | native-text |
| xhtml | supported | supported | supported | supported | n/a | n/a | n/a | n/a | native-text |
| text | supported | supported | supported | n/a | n/a | n/a | n/a | n/a | native-text |
| markdown | supported | supported | supported | supported | n/a | n/a | n/a | n/a | native-text |
| json | supported | supported | supported | n/a | n/a | n/a | n/a | n/a | native-text |
| xml | supported | supported | supported | n/a | n/a | n/a | n/a | n/a | native-text |
| csv | supported | supported | supported | supported | n/a | n/a | n/a | n/a | native-text |
| tsv | supported | supported | supported | supported | n/a | n/a | n/a | n/a | native-text |
| pdf | supported | supported | supported | supported | supported | supported | supported | n/a | pdf |
| docx | supported | planned (D05) | planned (D05) | planned (D05) | n/a | planned (D05) | n/a | n/a | office |
| xlsx | supported | planned (D05) | planned (D05) | planned (D05) | n/a | n/a | n/a | n/a | office |
| pptx | supported | planned (D05) | planned (D05) | planned (D05) | n/a | planned (D05) | n/a | n/a | office |
| png | supported | n/a | n/a | n/a | n/a | n/a | planned (D04) | planned (D04) | image |
| jpeg | supported | n/a | n/a | n/a | n/a | n/a | planned (D04) | planned (D04) | image |
| webp | supported | n/a | n/a | n/a | n/a | n/a | planned (D04) | planned (D04) | image |
| tiff | supported | n/a | n/a | n/a | n/a | n/a | planned (D04) | planned (D04) | image |
| gif | supported | n/a | n/a | n/a | n/a | n/a | planned (D04) | planned (D04) | image |
| svg | planned (D04) | n/a | n/a | n/a | planned (D04) | n/a | planned (D04) | planned (D04) | image |

A PDF's pages are read, found and tabulated by `pdf-layout` (Docling's layout with the PDF's own characters) when an instance is configured and available, and by `pdf` otherwise; `method: "native"` always reads the text layer with `pdf`. A page `pdf-layout` fails on is answered by `pdf` with a `partial` status and the layout failure, and layout is tried for it again after 600 seconds. OCR is the `tesseract` provider's: its languages are the languages `pdf-layout` recognizes regions in, and without it a scanned page read by `pdf-layout` reports `provider_unavailable` for the text in its images (`tests/unit/service/test_pdf_routing.py`).

Detection recognizes every binary format above by signature, and DOCX, XLSX and PPTX by their package's content types (`grenslan.extraction.ooxml`). Each provider reports content outside its own formats as `unsupported_capability`.

## 2. Processor preflight

Run 2026-12-16 in a scratch environment (Python 3.15, WSL2 x86-64), over generated fixtures: a three-page native two-column PDF, a ruled table with an empty cell and technical symbols (°C, kΩ, ±, ², ∑, ≤, ∞, 10⁻³, H₂O, µm, ≠, U+2212 minus), a 200 dpi scanned page and a mixed native-plus-scanned PDF. The chosen processors and the reasons are recorded in PRP-004 §4.

| Candidate | Version | License | Result |
|---|---|---|---|
| PyMuPDF (chosen) | 1.28.2 | AGPL-3.0 (or Artifex commercial) | Text 4 ms median for three pages; column order kept; every symbol kept; ruled table exact with the empty cell kept empty; region render 4 ms at 150 dpi |
| pypdfium2 | 5.15.2 | Apache-2.0 / BSD-3-Clause | Text 6 ms; column order and symbols kept; renders; no table extraction. The first call into a newly loaded PDFium took 85 s once on a cold disk, 13 ms after |
| pypdf | 7.4.0 | BSD-3-Clause | Text 51 ms; symbols kept; no rendering |
| pdfplumber (pdfminer.six 20260107) | 0.11.11 | MIT | Text 69 ms; symbols kept; ruled table exact |
| Docling v2 (chosen, D03) | 2.159.1 (torch 2.16.0) | MIT code; heron layout model Apache-2.0; TableFormer CDLA-Permissive-2.0 | Offline from 669 MB of models. CPU: fresh process 30–50 s, warm 1.1 s per page and 2.6 s per table page, peak 1.9 GiB; forked from an initialized template, 3.1 s for a one-page table and 3.6 s for three pages. GPU (RTX 5080, torch 2.16.0+cu132): about 30 s cold, 0.11 s per page and 0.5–0.7 s per table page warm, 6 GB of GPU memory. The only candidate exact on a borderless table; replaced U+2212 minus with an ASCII hyphen, which PyMuPDF's characters correct |
| Tesseract (chosen) | 5.3.4 here; Debian trixie ships 5.5 | Apache-2.0 | The scanned page read back exactly from a 300 dpi render in 2.2 s |
| Pillow (chosen) | 13.0.0 | MIT-CMU | A 30000×30000 PNG of 109 KB is refused at open; the pixel limit is settable |
| openpyxl (chosen) | 3.1.5 | MIT | A formula is kept as its text; a missing cached value reads as `None` |
| python-docx / python-pptx (chosen) | 1.2.0 / 1.0.2 | MIT | lxml with entity resolution off |

None needs network access at run time. Docling, torch and the Docling fork server are built in D03; Tesseract is installed into the image in D03, with its Debian packages pinned.

## 3. Worker start per family

Each extraction starts a new confined worker (private read-only root, no network, memory and CPU limits), so every run pays for the launcher, Python's start and the family's library imports. Measured with `scripts/measure_family_workers.py` (10 runs per family; the first run reported apart).

Run 2026-12-16 on WSL2 x86-64 (Linux 6.18, Python 3.15), with `--runs 10`:

| Family | First run (ms) | Median of next 9 (ms) | Min (ms) | Max (ms) |
|---|---|---|---|---|
| native-text (HTML parse) | 331 | 300 | 285 | 318 |
| pdf (3 pages) | 261 | 270 | 256 | 288 |
| image (PNG) | 187 | 165 | 161 | 211 |
| office (DOCX) | 230 | 228 | 216 | 246 |
| office (XLSX) | 246 | 254 | 244 | 268 |
| office (PPTX) | 255 | 263 | 253 | 303 |

The libraries were already in the page cache from the test suite, so the first run is not a cold-disk start; a cold disk adds the time to read PyMuPDF, Pillow or the Office libraries once (§2 records PDFium's 85 s cold first call as the extreme). Each family stays within a third of a second, so a new worker per request remains affordable for inspection. Docling's start (§2) does not, which is why D03 runs it as a fork server.

## 4. Limitations

- Only inspection is offered for PDF, image and Office content: format, document metadata, page, sheet, slide or frame counts and image facts. Text, tables, rendering, media and OCR follow in D03–D05.
- A PDF that needs a password is not processed. A damaged PDF is reported as far as MuPDF repairs it as it opens, with incomplete coverage; one with no pages, or whose page tree names a missing page, is malformed.
- Image inspection reads headers, not pixel data: a file cut short inside its pixel data, or a GIF cut short after its first frame, is reported from its headers. A JPEG carrying more pictures in an MPF header is reported as a JPEG with one frame per picture.
- WebP needs about 8 bytes of `max_memory_bytes` per pixel to open; a larger WebP fails as malformed.
- Workers are non-dumpable, but a program a worker executes is dumpable again (`execve` resets the flag; `test_a_program_the_worker_executes_is_dumpable_again`). Running Tesseract or any other program on content therefore needs its own confinement, not the flag; D03 must provide it.
- The worker refuses a page or region selection until a processor uses one.
- SVG is not inspected.
- A DOCX has no page count: pages are decided when the document is laid out.
- The worker's private `/tmp` and `/dev/shm` are 1 MiB each, whatever `max_temp_bytes` says.
- PyMuPDF 1.28.2 uses `typing.ByteString`, which Python deprecates and removes in 3.17; a later PyMuPDF is needed before Grenslan moves to Python 3.17.
- Tesseract is not yet installed in the image; `test_tesseract_in_the_worker_has_no_network` runs where the host has `/usr/bin/tesseract` and is skipped otherwise.

- Uploads are refused with 503 `provider_unavailable` on a host where the parser worker cannot be confined. PRP-004 §4 allows an unconfined upload to be kept without format detection, its processing capabilities reported unavailable. Grenslan refuses it instead, so it never holds bytes whose format nothing has checked; the maintainer chose this when D02 was designed. `capabilities_get` reports `upload` as `unavailable` there.
- A plain-text, Markdown, CSV or TSV upload is told apart by its label's extension (SERVICE-CONFIGURATION.md §7g); without one it is plain text. The capture records the chosen media type with the condition `format_from_label`.
- `document_inspect`, `document_read` and `document_find` detect a stored original's format only when its media type names no text format. A capture whose server declared a text type but sent binary bytes is parsed as the declared type, and the disagreement is reported in coverage, as `web_read` does.
- Selections of binary content are refused by `document_inspect` until a processor reads pages, sheets, slides or frames. `document_inspect` on binary content reports the D01 provider's facts with an empty structure.
- `document_read` with `representation: "metadata"` returns the metadata as one JSON text item, because `document_read_result` has no metadata field; `document_open` and `document_inspect` return it as `metadata`.
- Only literal search and the `auto` and `native` methods are available; regex, `layout`, `ocr`, the `image` and `html` representations, interpretation and model-assisted OCR are `unsupported_capability`.
- The service keeps the last eight validated structured representations it read, within an estimated 128 MiB of memory (six bytes of objects per stored byte, measured at about 5.2 for a large CSV), so a repeated read reads and verifies the stored bytes without validating them again.
- An upload keeps arriving for as long as each chunk comes within `uploads.stall_ms`; there is no total time limit, which PRP-004 does not set.
- Overlapping HTML spans, and CSV or TSV rows cut at the 65,536-character block bound, are kept with their cells marked uncertain.

## 5. Checks run

Run 2026-12-16 on WSL2 x86-64 (Linux 6.18, Python 3.15), branch `prp004-d01`:

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` (lint, format, types, then every test) | 5696 passed, 318 skipped, 0 failed, in 16 min 27 s |

Every skip needs a browser runtime that this host does not have (the Chromium runtime and its alternatives, run by `scripts/browser-gates.sh`); none is a document test. `test_tesseract_in_the_worker_has_no_network` ran, against the host's Tesseract 5.3.4. The D-G gates are run and reported together in the documents gate run (PRP-004 D06); this record is not that run.

Run 2026-12-16 on the same host, branch `prp004-d02` (uploads and the `document_*` tools over the text formats):

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` (lint, format, types, then every test) | 5837 passed, 318 skipped, 0 failed, in 16 min 54 s |

Every skip is a browser test (`tests/integration/browser`) needing a browser runtime or alternative browser this host does not have; none is a document or upload test. The confined detection worker ran for real (`tests/integration/extraction/test_detect_worker.py`). `test_selective_read_is_measured` (D-G07) read 10 records of a stored 50,000-row CSV in about 13 ms; it measures selection and reading from the stored representation, with a stand-in worker, not parsing. An earlier run of the same command found one failure, a capability listing expected before the `upload` entry existed; the expectation and the listing rule were corrected and the run above is the one after.

After the review of the branch and its fixes, the same command on the same host:

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` | 5852 passed, 318 skipped, 0 failed, in 16 min 42 s |

The skips are the same browser tests. D-G07 now also times a section and a path selection: about 18 ms for 10 records of a 50,000-row CSV, 6 ms for one section of 5,000, and 12 ms for one path of 50,000 JSON values, each from the stored representation.

