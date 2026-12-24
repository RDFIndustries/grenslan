# Artifacts validation

Validation record for the artifacts milestone (PRP-005): the checks run for each work package, their commands, environment and outcomes. Authority: PRP-005 §4, §5 and §7. Gate outcomes are recorded here as they are obtained; a criterion is marked in `ACCEPTANCE-STATUS.md` only from executed evidence, and none of PRP-005's criteria is marked verified before the milestone gate run.

## 1. Cache and independent observations (A02, gate A-G03)

Criteria: T-399, T-412, T-437, T-438, T-446. Scope: PRP-005 A02. Sharing across applications: AD-408. Contract: TC-062 (Freshness, Sharing).

### 1.1 What was added

- **Reuse of derived results.** `document_render`, `document_media`, `image_transform` and `image_ocr` keep the artifacts they made for an owner and answer an identical later request with them instead of deriving again (`service/derived_reuse.py`). The key is the owner (application, user, agent and instance), the original, the producer, the provider instance and the request's processing inputs. An entry ends with any of its artifacts: a released, expired or revoked artifact is never reused. Nothing is reused across owners, including under `retrieval.cache_sharing`. Identical concurrent requests of one owner make one result. A waiter waits no longer than its own deadline and then answers a retryable `timeout`. The index is in memory, bounded to 4096 entries, and lost on restart.
- **Recognized frames.** `image_ocr` keeps each frame it recognized completely as a `structured` artifact (`application/json`, `service/ocr_frames.py`). A later window answers stored frames from those artifacts and recognizes only the rest, numbering the blocks in one reading order. An answer made only of stored frames gives the time the earliest of them was recognized and their coverage description. A stored frame that fails its closed validation answers `integrity_error`. When the store refuses a frame, the text is still answered and nothing is kept.
- **Bounded waits.** A request waiting for an identical one, on the per-(owner, original) lock of parsed text, pages and sheets or on a reuse key, waits no longer than its own deadline, and then derives only in the time the wait left.
- **Serving record.** Reuse follows the serving instance's current processing record. A page made under an earlier record keeps delivering its bytes and record but is not answered for the current one.

### 1.2 Results

Branch `prp005-a02`, Python 3.15.2. Commits `52b4038` to `ffaba2d`. The browser rows ran at `ee5338b`; the later commits change no browser-lab code or fixture.

| Check | Command | Environment | Outcome |
|---|---|---|---|
| Repository check (lint, types, suite) | `scripts/check.sh -q` | host, WSL2, no browser runtime | 6449 passed, 412 skipped (browser runtime not installed: 162 lines; slow: 36 lines; absent alternative browsers and seccomp variants: the rest), exit 0, 18 min 32 s, at `ffaba2d` |
| Slow tests | `uv run --locked --extra layout pytest --run-slow -m slow -q` | host | 88 passed, 2 skipped (browser runtime not installed), exit 0 |
| End-to-end cache scenarios | `pytest -p no:cacheprovider --gate=A-G03 --run-slow -q tests/integration/browser/test_cache_gates.py` in `grenslan:browser-test`, run with the container flags of `scripts/browser-gates.sh` | browser test image, `--network none`, read-only, seccomp `docker/seccomp.json` | 6 passed (each of three scenarios over REST and MCP), 33 s |
| Browser regression | the same container, `--gate=R-G03` … `--gate=R-G25 --gate=A-G03 --run-slow` over the whole suite | browser test image | 1293 passed, 1 skipped (runs only under the no-browser-sandbox seccomp profile), exit 0, 33 min 13 s |

`scripts/browser-gates.sh` selects only the retrieval gates and then merges a host run of the retrieval milestone, so it does not select A-G03. The container runs above use its flags directly. In A05 the cache scenarios were found to need no browser, since every page is opened over direct HTTP: the service in the lab now runs without a browser provider and the tests run on the host in the artifacts gate run (§4).

### 1.3 End-to-end scenarios

`tests/integration/browser/test_cache_gates.py` drives the service over REST and over MCP against the outbound fixture server:

- A repeat of a page is a `hit` with the same `capture_id`. A `revalidate` after the origin answers 304 to the sent `If-None-Match` is `revalidated`. `cache_only` answers with no request to the origin, or `not_found` for a page never kept. Two `fresh_independent` opens are two live captures with distinct artifacts, each delivering the page's bytes. A changed page leaves the earlier artifact delivering the earlier bytes.
- Under `cache_sharing: application`, a public page acquired by one user is a `hit` for another user of the same application, who gets their own artifact ID. A `Cache-Control: private` or `no-store` page is acquired live for them. A caller of another application gets `not_found` from `cache_only`.
- Two concurrent identical calls make one request to the origin, and the second is a `hit` with the `coalesced` condition and the same capture. Over REST, a waiter whose client disconnects leaves the leader's acquisition complete and live.

### 1.4 Limitations

- Processing-setting variation is shown with one content provider instance per format, since the harness registers one. The instance is part of every key (`ReuseKey.provider_id`), and a result is kept only when the instance that served it is the one the key names (tested by making a derivation report another instance). An instance's processing record is fixed while the service runs, since provider configuration is not reloaded, so the instance stands for its record in the key.
- The render size-bound variants (`max_width`, `max_height`) are shown to derive again, but not to differ in output, because the stand-in PDF worker ignores size bounds.
- T-437's public-indexing clause has no path to test: Grenslan publishes no index.
- Reuse and the retrieval cache are in memory and lost on restart.

## 2. Citations, quotation verification and source verification (A03, gate A-G04)

Criteria: T-413, T-414, T-415, T-416. Scope: PRP-005 A03. Contract: TC-038, TC-039, TC-040, TC-041, TC-055.

### 2.1 What was added

- **`citation_get`** (`service/evidence_tools.py`, `service/citations.py`, `service/locating.py`). It resolves a `citation_id`, or makes a citation for a locator in text Grenslan already holds, without calling a processor. Citations are scoped to their owner, made once per artifact and locator, and kept in memory: at most 4096 per artifact and 65,536 in all. A citation's identity and availability are read from the artifact store on every resolve. The excerpt is returned only while the artifact is `available`. An ended artifact's citation reports `expired`, `corrupt` or `unavailable` (released included) while the store remembers the artifact, and is then forgotten. Another owner's ID, a forgotten ID and an unknown ID give the same answer. A locator that names a page, sheet or frame other than the cited text's is refused.
- **Citations on matches.** `web_find`, `document_find` and `quotation_verify` add a citation to each match when the caller may use `citation_get`.
- **`quotation_verify`** (`service/quotation_tool.py`, `service/quotations.py`). It checks the stored representation of a web page or document, each selected PDF page and workbook sheet, or each recognized image frame.
  - Matching is exact, or after `whitespace`, `line_breaks` and `unicode_nfc` normalization, which the answer reports.
  - An occurrence may run across blocks and across consecutive PDF pages, but never across text left out of the scope (hidden slides or sheets, unselected pages or frames). It never starts or ends inside the separator between blocks.
  - Every selected page, sheet and frame is read within the caller's time. Anything not read in time is listed as omitted, and the finding is then `inconclusive`.
  - `mismatch` is answered only after the whole scope was read and all of it is certain. OCR text makes the finding `inconclusive` both when the quotation is found and when it is not.
  - At most 256 occurrences are reported; more add a `resource_limit` issue. Matching runs in a worker thread, and citations are created only for the matches returned.
- **`source_verify`.**
  - `integrity` re-hashes retained bytes against the recorded digest or a supplied one, and marks changed bytes `corrupt`.
  - `fresh` acquires the source live with `fresh_independent`, bypassing the retrieval cache and any identical acquisition in flight.
  - `compare` does the same over the reference capture's route and compares the originals' SHA-256, using the reference's recorded digest once its bytes have ended. `include_differences` lists every changed block with its locator, and reports removed blocks as issues.
  - The limitation notes say that neither mode shows authenticity, truth or which observation is correct.
- **Capabilities.** `source_verify.fresh`, `source_verify.compare`, `source_verify.integrity` and `quotation_verify.normalized` are reported with their tools. All 33 public tools are implemented.

### 2.2 Results

Branch `prp005-a03`, Python 3.15.2. The checks ran on the working tree at `2b7fe8f` plus the review fixes committed with this record.

| Check | Command | Environment | Outcome |
|---|---|---|---|
| Repository check (lint, types, suite) | `scripts/check.sh -q` | host, WSL2, no browser runtime | 6558 passed, 412 skipped (browser runtime not installed, slow tests, absent alternative browsers and seccomp variants), exit 0, 19 min 10 s |
| Slow tests | `uv run --locked --extra layout pytest --run-slow -m slow -q` | host | 88 passed, 2 skipped (browser runtime not installed), exit 0, 4 min 30 s |
| Evidence tools over HTTPS | `uv run --locked --extra layout pytest tests/integration/ingress/test_evidence_tools_http.py -q` (also in the repository check) | host, real confined parser worker | 5 passed: find → `citation_get` → `quotation_verify` over REST and MCP; a citation after `artifact_release`; `source_verify` integrity over MCP; no public tool reported unsupported |

The unit evidence is in `tests/unit/service/test_citations.py`, `test_citation_get.py`, `test_locating.py`, `test_quotations.py`, `test_quotation_verify.py`, `test_source_verify.py`, `test_artifact_evidence.py` and `test_capabilities.py::test_verification_modes_are_reported`, all marked `A-G04`.

### 2.3 Limitations

- `source_verify` `fresh` and `compare` were shown here with the fixture retrieval and browser providers (`test_web_open_handler.Rig`). The end-to-end run against the outbound fixture server was added in A05 (§4).
- Qualifications of a comparison are `informational` issues (contract revision 23), which leave the status `completed`: a different final URL, each run of reference blocks no longer present, and changed bytes with the same extracted text (checked only with `include_differences`, since the new observation's text is extracted only then). A reference whose bytes have ended is reported with `artifact_expired` or `artifact_unavailable` and makes the status `partial`.
- An image frame's `character_range` counts across the frame's blocks joined by the representation separator.
- Citations, like artifacts, live in memory and are lost on restart.

## 3. Optional intelligence (A04, gates A-G06 and A-G08)

Criteria: T-387, T-403, T-430, T-457, T-458, T-463, T-464. Scope: PRP-005 A04. Contract: TC-057 (Tool Contract revision 24, the `intelligence` permission), TC-062, PC-049, PC-051, PC-063. Decisions: AD-401.

### 3.1 What was added

- **Adapters** (`intelligence/`). `ollama` speaks Ollama's native chat API, and `openai-compatible` speaks an OpenAI-compatible chat completions API. Both make plain JSON requests through the service's outbound client:
  - within the instance's network scope;
  - without following redirects;
  - with a credential sent only to the configured endpoint origin.
  The material always comes after a fixed instruction for the capability, framed as data between delimiters drawn at random for each call, so the material cannot close them. An empty answer, one with reasoning only, a malformed one or an oversized one is refused. An answer cut at the output limit is `partial`.
- **The gate** (`service/intelligence.py`). Before each attempt, and again on fallback, content goes to an instance only when:
  - the caller holds `intelligence` and the profile allows it;
  - optional intelligence is on, and the instance declares the capability and is serving;
  - its disclosure scope allows document content, images, the caller's prompt, and an endpoint that is not local (`localhost` or a private or loopback IP literal).
  Fallback follows only a retryable failure. Each instance's `max_concurrency` is shared by every caller (`ProviderSet.limiter`).
- **`document_read` with `interpretation`** (`service/interpreted_read.py`, `interpretation_units.py`). The selection is divided by page, sheet or slide, or into paragraph runs, within the model's input limit. Each unit's original text is followed by one `generated` item with its own derived text artifact.
  - The output limit is fitted over whole units, and the continuation resumes at the first unit not returned.
  - A single paragraph larger than the input limit is never cut. Its text is returned with no reading and a `resource_limit` issue.
  - A continuation is bound to whether the call was interpreted: a token from an interpreted read is refused by the read that answers when interpretation cannot be served, and the reverse.
  - `vision` sends each PDF page rendered as `document_render` renders it, within the model's pixel and input limits.
  - Other documents, image originals included, answer their text or original with `unsupported_capability`, naming `image_inspect` as the tool that reads images. Leaving image frames to `image_inspect` was approved by the maintainer on 2026-12-19: `document_read` serves no image format, and `image_inspect` already reads each frame.
- **`image_inspect` with `interpretation`.** The image's facts, then one reading of the whole image, or of each frame (at most 8). Each image is sent as a PNG within the model's limits.
- **Model-assisted OCR** (`intelligence/model_ocr.py`). It is an OCR instance that reads each page or frame through its intelligence instance. It is used only when a call opts in (`allow_model_assisted`, `allow_model_assisted_ocr`) and the gate allows it; conventional OCR answers otherwise, and when the model fails, with the reason. Its blocks:
  - are located at the requested page, frame or region only;
  - are uncertain;
  - have no confidence.
  Naming a model-assisted instance without opting in is refused.
- **Refusals.** When interpretation or model-assisted OCR cannot be served at all, nothing is sent, and the deterministic result is answered `partial` with one issue:
  - `unsupported_capability`: off, or not declared;
  - `provider_unavailable`: not serving;
  - `access_restricted`: permission or disclosure.
- **Capabilities.** `capabilities_get` reports `document_read.interpretation`, `image_inspect.interpretation`, `document_read.model_assisted_ocr` and `image_ocr.model_assisted` as `enabled`, with their instances and the capabilities they serve, or `unavailable` or `disabled`. When optional intelligence is on, `document_read`, `image_inspect` and `image_ocr` state that generated output is a model's reading of the source and not source content.

### 3.2 Results

Branch `prp005-a04`, Python 3.15.2.

| Check | Command | Environment | Outcome |
|---|---|---|---|
| Repository check (lint, types, suite) | `scripts/check.sh -q` | host, WSL2, no browser runtime | 6687 passed, 417 skipped, 2 failed, exit 1, 21 min 42 s. One failure was `test_page_blocks.py::test_ocr_text_must_be_uncertain_and_scored[block2]`, which expected OCR without a confidence to be refused; it was replaced by `test_ocr_text_must_be_uncertain` and `test_ocr_text_read_by_a_model_has_no_confidence`, and that file then passed (15 passed). The other was `test_web_open_representations.py::test_a_cache_hit_derives_for_its_caller_and_keeps_only_the_original`: its two `performed_at` stamps fell in different seconds on a loaded host. It passed in three reruns and does not involve A04 |
| Repository check after the review fixes | `scripts/check.sh -q` | host, WSL2, no browser runtime | 6693 passed, 417 skipped, exit 0, 21 min 56 s |
| Slow tests | `uv run --locked --extra layout pytest --run-slow -m slow -q` | host | 87 passed, 2 skipped (browser runtime not installed), 1 failed, exit 1, 7 min 4 s. `test_document_pdf.py::test_selective_page_read_is_measured[layout]` timed out in the layout processor. It fails the same way on `main` (867f3e1) on this host, and A04 does not change it |
| Intelligence over HTTPS | `uv run --locked --extra layout pytest tests/integration/ingress/test_intelligence_http.py -q` (also in the repository check) | host, real confined parser worker, stand-in model server on loopback | 6 passed: summaries over MCP and REST; a translation beside the original; an endpoint replaced by configuration; intelligence off equal to no intelligence; another application's artifact `not_found` with nothing sent; an answer reading as instructions kept as text |
| Live Ollama | `uv run --locked --extra layout pytest tests/platform/test_live_ollama.py --run-live-inference -q` | host, Ollama on `127.0.0.1:11434`, model `qwen3.5:9b` | 5 passed in 93 s: summarization, document interpretation, translation, vision, and model-assisted OCR reading a printed word |

The unit evidence is in `tests/unit/intelligence/test_chat_adapters.py` and `test_model_fixture.py`, and in these files under `tests/unit/service/`, all marked `A-G06` and/or `A-G08`:

- `test_intelligence_gate.py`
- `test_interpretation_units.py`
- `test_document_interpretation.py`
- `test_image_interpretation.py`
- `test_model_ocr.py`
- `test_intelligence_capabilities.py`
- `test_representations_processing.py`

### 3.3 Limitations

- Model replies are not charged to the request's download budget. Each is bounded by the instance's `max_output_bytes`, and a call's replies together by the number of units its `max_chars` and output limit admit, and by the request's deadline.
- Text a model recognized is never sent to a model again: a `document_read` with both `allow_model_assisted_ocr` and `interpretation` answers such pages' text without a reading, with `unsupported_capability`.
- Rendered PDF pages and model-OCR images need only the disclosure scope's `allow_images`, not `allow_document_content`. An operator who withholds document content but allows images still lets page images be sent.
- Some OpenAI-compatible servers return a model's reasoning inline in `content` (for example inside `<think>` tags) unless their reasoning parser is enabled. Grenslan cannot tell it from the answer and returns it as part of the reading.
- `image_inspect` reads at most 8 frames in a call and has no continuation. Further frames are reported with `resource_limit`.
- A generated reading that does not fit the output limit is discarded with its unit, and the continuation asks for it again, so the model is asked twice. The discarded reading's derived artifact stays, counted against the caller's artifact limits until it expires.
- `processing.model` is the model the endpoint reports, which may differ from the configured name.
- Model-assisted OCR on a normalized image region reports the region in pixels, as the image processor cropped it.
- The live check covered one local model. Hosted OpenAI-compatible endpoints are shown only against the stand-in server.

## 4. Integration, regression and handoff (A05, gates A-G01 to A-G08)

Criteria: every PRP-005 criterion (PRP-005 §7), and T-417, T-463, T-487, T-497, T-498 and T-508 to T-513 newly at A-G05 and A-G07. Scope: PRP-005 A05.

### 4.1 What was added

- **The artifacts milestone in the gate tooling.** `scripts/gate-evidence.sh --milestone artifacts` runs the gates of `tests/artifacts-gates.toml` with the layout extra and writes `evidence/ARTIFACTS-GATES-<date>.md`. A-G01 runs the whole documents gate run, which nests the extraction, retrieval (browser images included) and foundation runs. Every other artifacts gate runs on the host.
- **A-G05, large documents by reference** (`tests/integration/ingress/test_large_documents_http.py`). A PDF of about 33 MiB, 80 pages each with an incompressible picture, is uploaded over HTTPS. Over REST and over MCP:
  - `document_open` answers its URI, size, SHA-256, media type, title and page count;
  - `document_read` of page 57 answers that page's text alone;
  - `artifact_get` answers a reference, and with `delivery: download` an HTTPS URL that returns the exact bytes.
  No answer carries inline bytes or exceeds 64 KiB. Another application gets `not_found` from `artifact_get` and `document_open` (REST 404) and 404 from the download URL. With no PDF processor configured, the same file is still delivered as its original: `document_open` reports every document capability `unsupported` and claims no metadata or content, and `document_read` fails `unsupported_capability`.
- **A-G07, release with document and generated artifacts** (`tests/integration/ingress/test_release_derived_http.py`). An uploaded PDF, a page of it rendered by `document_render` and a summary a stand-in model made through `document_read` are each released over HTTPS:
  - another user, another application and an unknown URI get one identical 404 answer, and a caller without `artifact_release` the same 403 whether the artifact exists or not (T-508);
  - afterwards `artifact_get`, the HTTPS download route and MCP `resources/read` answer the reference exactly as an unknown one (T-509);
  - a repeat is answered `released` (T-511);
  - the store's budget falls by the artifact's size at once and its file is removed (T-512);
  - an inline `artifact_get` released while its bytes are verified returns them with `availability: released` (T-513).
  A PDF of about 25 MiB uploaded and released while it streams over HTTPS is delivered whole, and its bytes leave the store when the transfer ends (T-510, T-512).
- **A-G04, `source_verify` end to end** (`tests/integration/browser/test_verification_gates.py`), over REST and MCP against the outbound fixture server:
  - `fresh` is a new live capture even with a kept copy, and makes one request;
  - `compare` with an unchanged page is `identical`, and with a changed one `changed`;
  - without a text processor, `include_differences` keeps the finding and answers `partial` with `provider_unavailable`;
  - a page answering 404 is an `observed` live capture with `retrieval_failed`;
  - another application's capture is `not_found`.
- **A-G03 on the host.** The cache scenarios open every page over direct HTTP, so the lab service now runs without a browser provider and the tests run in the host gate run.
- **Documentation.** SERVICE-CONFIGURATION §7k (intelligence instances and disclosure scopes), §7l (evidence tools and their bounds) and §7m (lifetimes, release and restart); `ARTIFACTS-HANDOFF.md`.

### 4.2 Findings fixed

- **REST 404 for every object-naming tool.** The new A-G05 test found that `document_open` given another application's artifact answered HTTP 200 with a `failed` envelope and `not_found`, while `artifact_get` answered 404. TC-050 requires 404 for unknown or undisclosable protected objects. Every tool that names an artifact, citation, browser session or operation now answers a failure made only of `not_found` with 404: the seven `document_*` tools, the four `image_*` tools, `web_read`, `web_find` and `web_links`, `citation_get`, `quotation_verify`, `source_verify`, `browser_interact` and `browser_screenshot`, besides those already mapped. A test checks that the mapped tools are exactly those whose input names an artifact, citation, browser session or operation in `TOOL_SCHEMAS.json`. `web_open`'s `cache_only` miss names no protected object and stays 200. The envelope and MCP answers are unchanged (`tests/unit/service/test_dispatch.py`).
- **D-G07's layout measurement raced the model load.** `test_selective_page_read_is_measured[layout]` read pages 150 to 152 with the layout processor while its template was still loading Docling's models. Under a 30 s request deadline it failed whenever the load took longer: 114 s on this host while another project's test run loaded it. The worker behaves as designed, going on starting and serving a later request. The test now starts it with a read of page 1, retried within the pool's own 300 s start limit, and then times the selective read alone.
- **The live Ollama tests carried gate A-G06.** As opt-in tests they would have left A-G06 NOT RUN in every gate run. A-G06 runs each capability through the stand-in server (PRP-005 §7), so the live tests now carry no gate; their result stays recorded in §3.2.

### 4.3 Results

On the evidence host (WSL2, x86-64, Python 3.15.2, uv 0.13.10), at commit `df306b8` with a clean tree:

- `scripts/check.sh -q`: lint, format and type checks clean; 6742 tests passed, 411 skipped (opt-in live and platform tests), in 24 minutes.
- `scripts/gate-evidence.sh --milestone artifacts --require-demonstrated`: every gate A-G01 to A-G08 PASS, milestone demonstrated (`evidence/ARTIFACTS-GATES-2026-12-19.md`), in 2 hours 11 minutes. A-G01's nested runs all passed and demonstrated their milestones: D-G01 to D-G08 (`DOCUMENTS-GATES-2026-12-19.md`), E-G01 to E-G08 (`EXTRACTION-GATES-2026-12-19.md`), R-G01 to R-G25 with the browser images (`RETRIEVAL-GATES-2026-12-19.md`) and F-G01 to F-G20 (`FOUNDATION-GATES-2026-12-19.md`).

| Gate | Tests passed | Primary criteria |
|---|---|---|
| A-G01 | nested documents run: PASS | PRP-001 to PRP-004 regressions |
| A-G02 | 26 | T-421, T-422, T-439, T-440, T-490 |
| A-G03 | 200 | T-399, T-412, T-437, T-438, T-446 |
| A-G04 | 114 | T-413 to T-416 |
| A-G05 | 3 | T-417, T-463, T-487, T-497, T-498 |
| A-G06 | 129 | T-387, T-403, T-457, T-464 |
| A-G07 | 7 | T-508 to T-513 |
| A-G08 | 110 | T-430, T-458 |

After the run, a review added `web_read`, `web_find` and `web_links` to the REST 404 mapping (§4.2) and tightened four tests without changing what they assert. The dispatcher, acceptance-ledger and gate-tooling unit tests, the ingress and extraction integration tests, the A-G03 and A-G04 browser-lab tests and the PDF tool tests with the slow tests then passed: 583 tests, no failures. The gates were not run again.

From this run `ACCEPTANCE-STATUS.md` marks the PRP-005 criteria verified except T-438, T-439 and T-458 (§4.4).

### 4.4 Limitations

- **T-438:** derived-result reuse is keyed on the provider instance, but no test runs two content provider instances of the same format.
- **T-439:** concurrent publication is shown at the store with seeded schedules and per tool, but the tool-level producers (rendered pages, media, image transforms, `web_open`) are not run in one concurrent schedule.
- **T-458:** fallback between alternative retrieval providers is not built, and no cited test checks the `auto` escalation from direct HTTP to a browser render against this criterion.
- The large-document tests use a generated 80-page PDF of about 33 MiB; larger documents follow the same streaming path, bounded by the configured input and artifact limits.
