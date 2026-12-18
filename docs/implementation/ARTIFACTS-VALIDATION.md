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

`scripts/browser-gates.sh` selects only the retrieval gates and then merges a host run of the retrieval milestone, so it does not select A-G03. The container runs above use its flags directly. Adding the artifacts gates to it belongs to the milestone gate tooling.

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

- `source_verify` `fresh` and `compare` are shown with the fixture retrieval and browser providers (`test_web_open_handler.Rig`). The end-to-end run against the outbound fixture server in the browser test image belongs to the milestone gate run.
- The contract has no informational issue code, so qualifications of a comparison are reported with existing codes, each making the status `partial`:
  - `artifact_expired` or `artifact_unavailable` when the reference's bytes have ended;
  - `conflict` when the final URL differs;
  - `not_found` for each run of reference blocks no longer present;
  - `unsupported_capability` when the bytes changed but the extracted text is the same (checked only with `include_differences`, since the new observation's text is extracted only then).
- An image frame's `character_range` counts across the frame's blocks joined by the representation separator.
- Citations, like artifacts, live in memory and are lost on restart.
