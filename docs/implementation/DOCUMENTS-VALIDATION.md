# Documents validation

Validation record for document processing (PRP-004): the format matrix, the processor preflight, worker measurements and the checks run. Authority: PRP-004 §4 and §5; AD-380–389, AD-403, AD-419–420, AD-437; PC-039–047, PC-050; TC-024–029, TC-052; T-400, T-418.

The milestone's summary, open limitations and what PRP-005 can build on are in the milestone handoff, `DOCUMENTS-HANDOFF.md`, which is not part of this repository ([`README.md`](README.md)).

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
| docx | supported | supported | supported | supported | n/a | supported | n/a | n/a | office |
| xlsx | supported | supported | supported | supported | n/a | supported | n/a | n/a | office |
| pptx | supported | supported | supported | supported | n/a | supported | n/a | n/a | office |
| png | supported | n/a | n/a | n/a | n/a | n/a | supported | supported | image |
| jpeg | supported | n/a | n/a | n/a | n/a | n/a | supported | supported | image |
| webp | supported | n/a | n/a | n/a | n/a | n/a | supported | supported | image |
| tiff | supported | n/a | n/a | n/a | n/a | n/a | supported | supported | image |
| gif | supported | n/a | n/a | n/a | n/a | n/a | supported | supported | image |
| svg | supported | supported | n/a | n/a | n/a | n/a | supported | supported | image |

A PDF's pages are read, found and tabulated by `pdf-layout` (Docling's layout with the PDF's own characters) when an instance is configured and available, and by `pdf` otherwise; `method: "native"` always reads the text layer with `pdf`. A page `pdf-layout` fails on is answered by `pdf` with a `partial` status and the layout failure, and layout is tried for it again after 600 seconds. OCR is the `tesseract` provider's: its languages are the languages `pdf-layout` recognizes regions in, and without it a scanned page read by `pdf-layout` reports `provider_unavailable` for the text in its images (`tests/unit/service/test_pdf_routing.py`).

Images are served by `image_open`, `image_inspect`, `image_transform` and `image_ocr` (SERVICE-CONFIGURATION.md §7i), not by the `document_*` tools. An SVG's Read is its text, exactly as written; Render has no meaning for an image, and an SVG is drawn into a raster by `image_transform` (`convert`). Image OCR is the `tesseract` provider's.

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

### 2a. OCR approaches

Measured 2026-12-16 on 150 dpi scans, skewed, speckled and JPEG-compressed: character error rate (CER) on a two-column page and an invoice page, and whether a ruled table's cells came back right. The maintainer chose A′.

| Approach | Columns CER | Invoice CER | Ruled table | Verdict |
|---|---|---|---|---|
| A. PyMuPDF whole-page Tesseract in the PDF worker | 53% (columns interleaved) | 2.4% | broken | Not used: whole pages are recognized by the `tesseract` provider |
| A′. Docling layout and Tesseract per region, in process (`tesserocr`) | 5.2% | 1.2% | correct once, broken once | Chosen |
| B. Docling layout and the `tesseract` program in its own confined worker | 4.3% | 0% | correct | Kept as the fallback if A′ fell short of B on tables; it did not |
| Docling and EasyOCR | 41% | 13% | wrong | Excluded: quality, and pickled models |
| Docling and RapidOCR | — | — | — | Excluded: no `onnxruntime` for Python 3.15, and pickled models |

In-process Tesseract 5.5.4 (tesserocr 2.13.0) and the Tesseract 5.3.4 program read the title and every cell of the ruled-table scan identically at page segmentation mode 3, both for the whole page and for the table's region; mode 6 breaks tables (`tests/unit/extraction/test_ocr.py`). Docling runs Tesseract on its own 216 dpi page image, which read the 300 dpi two-column scan at 12.8% CER; `pdf-layout` therefore reads each region again from a 300 dpi rendering of just that region, which gives 3.9% (`test_scanned_columns_read_within_six_percent`). A 300 dpi scan reads within the 2% CER gate (`test_mixed_page_separates_native_and_ocr`, `test_a_scanned_page_is_recognized_in_the_confined_worker`).

### 2b. Page classification

`document_inspect` labels each page, and `pdf`'s `auto` method follows the label: `native` when the text layer has at least 20 characters other than whitespace and images cover less than half the page; `mixed` when it has that text and images cover half or more, or less text and some image; `scanned` when it has less text and images cover half or more, or when its text's fonts do not map their characters (`pdf.page_kind`, `NATIVE_CHARACTERS = 20`, `SCANNED_COVERAGE = 0.5`). A blank page is `native`. Without a serving `pdf-layout`, `auto` reads a `native` or `mixed` page with `pdf` and has a `scanned` page recognized whole by the `tesseract` provider; a `mixed` page's image text is then reported unread, since recognizing the whole page would replace its exact text. `pdf-layout` reads every page itself and recognizes the regions with no text of their own, or whose characters the font does not map; a `scanned` page it finds nothing on is recognized whole. Inspection lists the first `max_items` pages; a paged call or region render asks for the kinds and sizes of later pages by number.

### 2c. Layout, rendering and large PDFs

Measured 2026-12-17 on WSL2 x86-64 (Linux 6.18, Python 3.15, CPU only), through the real confined workers:

| What | Time |
|---|---|
| `pdf-layout` template start and first one-page conversion | 11.9 s |
| A forked child converting one page, warm | 2.6 s |
| Pages 150–152 of a generated 300-page PDF, `native` (`test_selective_page_read_is_measured`, D-G07) | 0.79 s; only those pages parsed |
| The same pages, `layout`, including the template start | 14.6 s; only those pages converted |
| A region of page 151 rendered at 150 dpi | 0.7 s; only that page rendered |
| A 277-page, 370 MB published report: inspection | 4.8 s |
| The same report, pages 150–152, `native` (2 GiB memory limit) | 2.1 s |
| The same report, pages 150–152, `layout` (3 GiB), including the template start | 24.5 s; 22.3 s with 6 GiB |
| The same report, one page, `layout`, warm | 5.3 s |

A call reads at most 8 pages (`pdf`, and `pdf-layout` on a CPU) or 32 (`pdf-layout` on a GPU) and continues with a continuation, so a call on a long document ends within its deadline, and the rest of the document is read only when asked for. The whole PDF is read into the worker for each call, so `max_input_bytes` must be at least the PDF's size (SERVICE-CONFIGURATION.md §7h). A render is lowered in dpi until it fits `max_pixels`, `max_width` and `max_height`. Embedded images larger than `max_pixels` are listed, not extracted. The layout models are 385 MB on disk; the image is 3.36 GB.

### 2d. Images and hostile SVG

MuPDF 1.28.2 was tried on hostile SVGs before the image tools were built. It does not expand entities, resolve external identifiers, load external images or run scripts. It refuses a 200,000-deep nesting, and it opens a 1,000,000 × 1,000,000 SVG with a page of that size. An exponential `<use>` fan-out (10 references on each of 9 levels) kept it busy past 20 seconds, which is why the worker scans every SVG before MuPDF reads it (SERVICE-CONFIGURATION.md §7i).

Measured through the real confined worker, on 2026-12-17 on WSL2 x86-64 (Linux 6.18, Python 3.15). Each case is an `image_transform` conversion to PNG with a worker memory limit of 1 GiB, `max_recursion` 64, `max_items` 1000 and `max_pixels` 100,000,000, run 5 times. Each time includes starting the worker.

| Input | Result | Median (ms) | Max (ms) |
|---|---|---|---|
| Entity declarations (billion laughs) | `unsupported_capability`, before MuPDF | 266 | 276 |
| `<use>` fan-out, 10 references × 9 levels | `resource_limit`, before MuPDF | 262 | 270 |
| 200,000-deep `<g>` nesting | `resource_limit`, before MuPDF | 264 | 282 |
| 1,000,000 × 1,000,000 declared size | `resource_limit`: drawing at 100 million pixels needs more than 1 GiB | 778 | 809 |
| Styled 400 × 300 SVG | converted; reported as styled, which the provider turns into the stylesheet issue | 281 | 291 |
| PNG 4000 × 3000, crop to 1000 × 1000 | cropped | 335 | 365 |
| PNG 4000 × 3000, thumbnail within 256 | reduced | 399 | 428 |

The declared-size SVG is drawn scaled down: at `max_pixels` 50,000,000 with 1 GiB it is drawn 7,064 pixels square, and at 100,000,000 with 2 GiB, 9,990 pixels square (`test_a_huge_svg_is_scaled_within_max_pixels`). A rotation of a 6000 × 6000 noise image by 33 degrees, under a 2-second CPU limit, ends as `resource_limit` or `timeout` within its deadline (`test_a_pathological_transform_ends_within_its_deadline`). The measurements used a script that is not committed; the confined-worker tests in `tests/integration/extraction/test_images_through_the_worker.py` cover the same inputs.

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

- Office content is inspected, read, found and tabulated from the file as stored, and its images are extracted; it is not rendered. Images are inspected, transformed and recognized; an SVG's text is read. PDF pages are read, found, tabulated, rendered, recognized and have their images extracted.
- `pdf-layout`'s table model finds column spans but reads a header spanning two rows as one row, and leaves empty cells out of its grid; the reply keeps the cells as found and invents none.
- `pdf-layout` reads each region with no text of its own twice: Docling's Tesseract pass finds it, and Tesseract reads it again at 300 dpi. A scanned page costs about twice the recognition time of one pass.
- A page `pdf-layout` failed on is remembered in the service's memory only; after a restart, layout is tried for it again at once.
- With a GPU, `pdf-layout` reloads its models for every call, because providers are not told who is calling and a worker must not serve two callers.
- The x86-64 wheels' bundled code is inventoried for licenses (DEPENDENCIES.md); the aarch64 wheels' is not yet.
- A PDF that needs a password is not processed. A damaged PDF is reported as far as MuPDF repairs it as it opens, with incomplete coverage; one with no pages, or whose page tree names a missing page, is malformed.
- Image inspection reads headers, not pixel data: a file cut short inside its pixel data, or a GIF cut short after its first frame, is reported from its headers. A JPEG carrying more pictures in an MPF header is reported as a JPEG with one frame per picture.
- WebP needs about 8 bytes of `max_memory_bytes` per pixel to open; a larger WebP fails as malformed.
- Workers are non-dumpable, but a program a worker executes is dumpable again (`execve` resets the flag; `test_a_program_the_worker_executes_is_dumpable_again`). Tesseract therefore runs in process (tesserocr), never as a program; the `layout` fork server's children make themselves non-dumpable after the fork.
- An SVG is drawn by MuPDF without its stylesheets, so its colors and visibility may differ from a browser's; the answer says so. An SVG that declares entities is not processed, and neither is one that nests past `max_recursion`, has more than `max_items` × 100 elements (at least 100,000) or expands its `<use>` references past 100,000 instances. External files and addresses it names are never loaded.
- Animated and multi-frame images are transformed one frame at a time, and recognized at most 8 frames a call. An OCR answer lists the next 64 frames it has not read and counts the rest.
- Transformed images keep their embedded metadata, GPS location included; a format that cannot hold an item, as GIF holds no EXIF, drops it, and the processing record lists it. A TIFF's own storage tags are not carried as EXIF.
- Image inspection's `interpretation` is `unsupported_capability`: no inference provider is configured.
- A DOCX has no page count: pages are decided when the document is laid out.
- Office files are read as stored, never laid out, recalculated or rendered; `document_render` refuses them and points to the original. Converting one to PDF outside Grenslan is described in `docs/guides/OFFICE-RENDERING.md`; a converter provider is only proposed (`PROPOSAL-OFFICE-CONVERTER.md`).
- A formula is returned as written, with the value the file stored; a formula the file stores no value for has none, as files saved by some generators do. A data-table formula has no text to return and gives its stored value only. A number past the floating-point range is returned as text. A duration is an ISO 8601 duration typed `date`. Charts, diagrams, pivot tables and comments are counted, not read. Tracked insertions are read as current text and deletions left out, and the coverage says so.
- Hidden sheets, slides, rows and columns are left out unless a sheet or slide is named, in reading, finding, tables and images; hidden rows and columns are never read. Answers say what was left out, and that a sheet or slide read because it was named is hidden. DOCX text formatted as hidden, and headers a document has but does not show, are read like other text.
- A sheet name longer than 255 characters, which Excel never writes, is left out of inspection's listing, and a read of every sheet then says how many it could not list and is not complete.
- A workbook is read one sheet at a time, at most four derived per call. A sheet larger than the reply bound is read in row order up to it, and the coverage names the last row read.
- Macros, OLE objects, ActiveX controls, external links, data connections and embedded fonts are counted in `document_inspect`, never run, opened or followed. A picture linked from outside the file is listed by its address, never fetched.
- An Office XML part that declares a document type, or is encoded other than as UTF-8 or UTF-16, is refused before any library reads it, whether the request reads, inspects or extracts images.
- Sheet names that differ only in case cannot come from Excel; a crafted file that has them is read by the exact name only.
- Each parser worker starts numeric libraries on one thread (`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`): openpyxl imports numpy when it is installed, and OpenBLAS's per-core buffers alone passed a 512 MiB worker's data limit on a 16-core host.
- The worker's private `/tmp` and `/dev/shm` are 1 MiB each, whatever `max_temp_bytes` says.
- PyMuPDF 1.28.2 uses `typing.ByteString`, which Python deprecates and removes in 3.17; a later PyMuPDF is needed before Grenslan moves to Python 3.17.
- The OCR worker reads Tesseract's language data from the system's `/usr/share/tesseract-ocr`, read-only; a language directory elsewhere is refused (`test_the_ocr_worker_has_no_host_files`).

- Uploads are refused with 503 `provider_unavailable` on a host where the parser worker cannot be confined. PRP-004 §4 allows an unconfined upload to be kept without format detection, its processing capabilities reported unavailable. Grenslan refuses it instead, so it never holds bytes whose format nothing has checked; the maintainer chose this when D02 was designed. `capabilities_get` reports `upload` as `unavailable` there.
- A plain-text, Markdown, CSV or TSV upload is told apart by its label's extension (SERVICE-CONFIGURATION.md §7g); without one it is plain text. The capture records the chosen media type with the condition `format_from_label`.
- `document_inspect`, `document_read` and `document_find` detect a stored original's format only when its media type names no text format. A capture whose server declared a text type but sent binary bytes is parsed as the declared type, and the disagreement is reported in coverage, as `web_read` does.
- Selections of binary content are refused by `document_inspect`. `document_inspect` on Office content lists its headings, sheets with their hidden state, defined names, table parts and slides; on other binary content it reports the provider's facts.
- `document_read` with `representation: "metadata"` returns the metadata as one JSON text item, because `document_read_result` has no metadata field; `document_open` and `document_inspect` return it as `metadata`.
- Search is literal. For PDF the `auto`, `native`, `layout` and `ocr` methods are available, for the text and Office formats `auto` and `native`; regex, the `image` and `html` representations, interpretation and model-assisted OCR are `unsupported_capability`.
- The service keeps the last eight validated structured representations it read, within an estimated 128 MiB of memory (six bytes of objects per stored byte, measured at about 5.2 for a large CSV), so a repeated read reads and verifies the stored bytes without validating them again.
- An upload keeps arriving for as long as each chunk comes within `uploads.stall_ms`; there is no total time limit, which PRP-004 does not set.
- Overlapping HTML spans, and CSV or TSV rows cut at the 65,536-character block bound, are kept with their cells marked uncertain.

### 3a. Hostile Office files through the confined worker

Run 2026-12-17 on WSL2 x86-64 (Linux 6.18, Python 3.15), `tests/integration/extraction/test_office_through_the_worker.py` with `--run-slow`: 19 passed in 13 s. Each request ran in a new confined worker with no network and ended within its 30 s deadline.

| Input | Outcome |
|---|---|
| DOCX, XLSX by sheet, PPTX | read with sections and parts, cells with formulas and stored values, slides and objects |
| A document type declaration in a main or custom XML part | refused, `unsupported`, for parse, inspect and media |
| ZIP expanding past `max_expansion_bytes`; more entries than `max_items` | refused, `limit` |
| Tables or groups nested past `max_recursion` | refused, `limit` |
| `vbaProject.bin`, an OLE object, an external link | counted by inspection; the document is read, nothing is run or followed |
| A linked picture | listed by its address; nothing fetched |
| A picture claiming 30,000 × 30,000 pixels | listed as not extracted |
| A 2,000 × 30 sheet past a 200 KB output bound | read partially, with the last row named |
| A 20,000 × 50 sheet in a 256 MiB, 1 CPU-second worker | ended within the deadline as a bounded failure |
| An XLSX in a 512 MiB worker | inspected and read (failed before the one-thread environment above) |

No existing helper reports a worker's peak memory, so the memory bound is shown by the 256 MiB and 512 MiB cases rather than measured. The HTTPS round trip (`tests/integration/ingress/test_office_tools_http.py`) inspected, read by sheet, tabulated and searched an uploaded workbook over MCP and REST, had render refused and delivered the original.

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


Run 2026-12-17 on the same host (PDF reading, layout, OCR, rendering and media), with the layout extra installed and the pinned models fetched to `.cache/grenslan-models`:

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` (lint, format, types, then every test, with the layout extra) | 6062 passed, 318 skipped, 0 failed, in 20 min 19 s |

The skips are the browser tests (`tests/integration/browser`); every PDF, layout and OCR test ran, through the real confined workers and the real Docling fork server. The image built from `docker/Dockerfile` (`grenslan:d03`, 3.36 GB) installs the layout extra, the models and Tesseract's English and script-detection data. The selective-read measurement runs the real workers, so it also covers what the stand-in workers cannot: text a library prints to standard output stays out of the worker's reply (`test_text_a_library_prints_does_not_corrupt_the_reply`), a render keeps the image format asked for (`test_render_through_the_worker.py`), and `pdf-layout` keeps page headers and footers. OCR routing runs the real parser code in process (`test_pdf_ocr_routing.py`). The D-G gates are run and reported together in the documents gate run (PRP-004 D06); this record is not that run.

Run 2026-12-17 on the same host, branch `prp004-d04` (images: inspection, transforms, SVG and image OCR), with the layout extra installed:

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` (lint, format, types, then every test, with the layout extra) | 6203 passed, 318 skipped, 0 failed, in 21 min 5 s |

The skips are the browser tests (`tests/integration/browser`). Every image test ran, including the transforms, hostile SVGs, image OCR and the CPU-limit case through the real confined worker (`tests/integration/extraction/test_images_through_the_worker.py`) and the round trip over HTTPS through MCP and REST (`tests/integration/ingress/test_image_tools_http.py`). The documentation and the commented example configuration were edited after this run; no code changed. The D-G gates are run and reported together in the documents gate run (PRP-004 D06); this record is not that run.

After the review of the branch and its fixes, the same command on the same host:

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` | 6229 passed, 318 skipped, 0 failed, in 20 min 26 s |

The skips are the same browser tests.

Run 2026-12-17 on the same host, branch `prp004-d05` (DOCX, XLSX and PPTX reading, tables and images):

| Command | Result |
|---|---|
| `scripts/check.sh --run-slow` (lint, format, types, then every test) | 6424 passed, 318 skipped, 0 failed, in 21 min 57 s |

Every skip is a browser test (`tests/integration/browser`) needing a browser runtime this host does not have; none is a document test. The Office tests ran in the confined parser worker (§3a). The run followed a whole-branch review, whose findings on hostile and unusual Office files (UTF-32 parts, non-finite numbers, wrong sheet dimensions, hidden content in images and tables, long sheet names, shapes without geometry) were each fixed with a test that failed first.

## 6. Documents milestone gate run

`scripts/gate-evidence.sh --milestone documents --require-demonstrated` ran on commit `d97c82e` with a clean tree, from 01:03 to 02:54 UTC on 2026-12-18, on the WSL2 x86-64 host (Linux 6.18, Python 3.15.2). The milestone gate is demonstrated: [`evidence/DOCUMENTS-GATES-2026-12-18.md`](evidence/DOCUMENTS-GATES-2026-12-18.md).

| Gate | Outcome | Tests passed | Criteria |
|---|---|---|---|
| D-G01 | PASS | nested run | PRP-003 regressions: the extraction gates ([`EXTRACTION-GATES-2026-12-18.md`](evidence/EXTRACTION-GATES-2026-12-18.md), 8 of 8), the retrieval gates with their browser runs ([`RETRIEVAL-GATES-2026-12-18.md`](evidence/RETRIEVAL-GATES-2026-12-18.md), 25 of 25) and the foundation gates ([`FOUNDATION-GATES-2026-12-18.md`](evidence/FOUNDATION-GATES-2026-12-18.md), 20 of 20) |
| D-G02 | PASS | 108 | T-400 |
| D-G03 | PASS | 32 | T-405, T-406 |
| D-G04 | PASS | 70 | T-407, T-408 |
| D-G05 | PASS | 77 | T-409, T-410 |
| D-G06 | PASS | 105 | T-418, T-442 |
| D-G07 | PASS | 9 | T-455, T-456, T-488 |
| D-G08 | PASS | 35 | T-409, T-410 |

The pytest gates ran with the `layout` extra, so the layout tests ran against the pinned Docling models rather than skipping; no test in the run skipped or failed. Each gate's negative assertions, listed in `tests/documents-gates.toml`, ran and passed. T-442 is shown at the service's admission: a search is admitted from the light reserve while heavy PDF reads hold and queue for the heavy slots (`test_searches_progress_under_a_pdf_workload`), not by an end-to-end load test.

`scripts/check.sh --run-slow` on the same commit passed 6,437 tests and skipped 318, the browser tests, which ran in the browser image under D-G01's nested retrieval run.
