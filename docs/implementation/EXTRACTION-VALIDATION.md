# Extraction validation (PRP-003)

This is the validation record for the structured extraction milestone (PRP-003). Each section records what one work package established, the commands run and their results. Gate evidence is mapped to the extraction gates E-G01 to E-G08 (PRP-003 §7).

## 1. Preflight: parsers and dependencies (E01)

**Authority:** AD-382, AD-389, AD-403; PC-052, PC-054; PRP-003 §4.

### 1.1 Selected parsers

Resolved from PyPI on 2026-12-15 for Python 3.15 and locked in `uv.lock`.

| Package | Version | License | Role |
|---|---|---|---|
| trafilatura | 2.4.0 | Apache-2.0 | Reference HTML extractor (AD-382): main content, headings, links, lists, tables, code and metadata |
| lxml | 6.1.3 | BSD-3-Clause (compiled libraries: MIT, Zlib, LGPL-2.1-or-later for GNU libiconv) | DOM parsing for Trafilatura and structural HTML; pinned to the version bundled SearXNG uses |
| courlan | 1.5.0 | Apache-2.0 | Trafilatura: URL normalization of extracted links |
| htmldate | 1.11.0 | Apache-2.0 | Trafilatura: publication date metadata |
| dateparser | 1.5.1 | BSD-3-Clause | htmldate: date parsing |
| regex | 2026.12.10 | Apache-2.0 AND CNRI-Python | dateparser: regular expressions (compiled, own code) |
| pytz, tzlocal | 2026.6, 5.4.5 | MIT | dateparser: time zones |
| charset-normalizer | 3.5.3 | MIT | Trafilatura: encoding detection (compiled, own code) |
| urllib3, certifi | 2.8.1, 2026.11.20 | MIT, MPL-2.0 | Trafilatura's fetching, which Grenslan never uses: the worker gives Trafilatura bytes and has no network |
| defusedxml | 0.7.1 | PSF | Restricted XML parsing (E02) |
| markdown-it-py, mdurl | 4.3.0, 0.1.2 | MIT | Markdown structure (E02) |

jusText is no longer a dependency of Trafilatura 2.x and is not installed. The notices check (`packaging/notices/notices.py check`) passes for the runtime environment with `regex` and `charset-normalizer` recorded as wheels with only their own compiled code; `lxml`'s compiled libraries were already recorded for SearXNG's identical wheel. `DEPENDENCIES.md` records the packages and the LGPL obligation for GNU libiconv.

### 1.2 Parser worker measurements

Measured on 2026-12-15 on the WSL2 x86-64 host (16 CPUs, kernel 6.18.58.1-microsoft-standard-WSL2, Python 3.15.2), on an idle CPU (`vmstat` 95–97 % idle), 20 runs each through `grenslan.extraction.worker.run_extraction` with the golden article fixture (`tests/unit/extraction/pages/golden-article.html`, 2.9 KB):

| Run | Median | p95 |
|---|---|---|
| Worker start and an immediate `unsupported` reply (confinement, interpreter and host import) | 0.119 s | 0.129 s |
| HTML extraction through Trafilatura, end to end | 0.298 s | 0.328 s |

The largest resident set of any worker process was 54 MiB. Confinement alone (the launcher running `/bin/true` in the same private root) takes about 0.1 s.

A first measurement gave 1.07 s per start: the host imported `jsonschema` through the reply validator, and building its URI grammar alone took 0.9 s. The validator now lives in `grenslan.extraction.replies`, which only the service imports, and a test checks that the host never loads `jsonschema`.

Defaults chosen from these figures, for the example in `SERVICE-CONFIGURATION.md` §7e: 512 MiB of data segment (about ten times the measured peak), 20 s of CPU and four concurrent workers. A worker runs once per capture; later reads use the stored result, so its start-up cost is not paid per read.

## 2. The confined parser worker (E01)

**Authority:** AD-382, AD-389, AD-402–403, AD-437; PC-009, PC-039, PC-052, PC-054–058, PC-060; TC-034. **Gates:** E-G08 (confinement and hostile input), E-G03 (HTML portion).

### 2.1 What was built

- **No-network confinement.** `grenslan.workers.confine` runs a command without `--relay-port` and `--egress-socket` (they now go together): loopback only, no relay, no route off the host. `--rlimit-cpu` sets a CPU-time limit the command inherits, as `--rlimit-data` sets the data segment.
- **Parser worker.** `grenslan.extraction.worker.run_extraction` starts `python -I -m grenslan.extraction.host` for each extraction under that launcher, with a private read-only root (system libraries, the Python environment and Grenslan only; `ld.so.cache` and `localtime` from `/etc`), no network, and the data-segment and CPU limits from the request's effective limits. The capture goes in on standard input; one reply comes back on standard output, read up to `max_output_bytes`. At the deadline, on cancellation or on oversized output the launcher's process group is killed; the PID namespace dies with its init. Its standard error is read and discarded throughout, and its `/tmp` and `/dev/shm` are 1 MiB each, so neither a chatty parser nor its temporary files can stall it or hold memory outside its limit. A host that cannot be confined (status 70) raises `ExtractionUnavailable`; nothing is ever parsed in the service.
- **Re-validation.** `grenslan.extraction.replies.parse_reply` accepts only a closed shape: every field known, every string and list bounded, nesting checked before parsing, no integer longer than Python converts, and no C0 or C1 controls, unpaired surrogates or bidirectional overrides. Anything else is a protocol failure of that request. The worker removes the same characters from what it extracts, so an ordinary page never produces a refused reply.
- **HTML through Trafilatura.** `grenslan.extraction.html` gives Trafilatura the bytes, never a URL, and reads its XML output for metadata, headings (with levels) and links of the main content; boilerplate such as navigation and footers is left out. Values are cut to the protocol's bounds in the worker, and checked again in the service.
- **Provider.** `native-text` (family `content`) implements `InspectProcessor` for HTML, registered in `providers/builtin.py` with its manifest. At startup it runs the launcher's probe with the worker's own root, binds and limits; a host that cannot confine the worker makes the provider `unavailable` for `content.inspect`, with a `provider_unavailable` issue, rather than ready. Input is bounded before a worker starts; `max_concurrency` workers run at once. A slot is waited for only until the deadline or cancellation. A reply cut at `max_items` or a value bound is `partial` with a `resource_limit` issue and incomplete coverage. A capture that cannot be read is `internal_error`; a worker that cannot be started (for example `EAGAIN`) is `provider_unavailable`. Each worker failure maps to one issue: worker reports `malformed` → `extraction_failed`, `unsupported` → `unsupported_capability`, `limit` → `resource_limit`; timeout → `timed_out`/`timeout`; cancellation → `cancelled`; oversized output and CPU limit → `resource_limit`; crash and refused reply → `extraction_failed`; unconfinable host → `provider_unavailable`.
- **Contract types.** The adopted processor declarations (ContentRequest, Inspection, ReadRequest/Result, FindRequest/Result and their parts, and the Inspect, Read and Find processor protocols) are mirrored in `providers/contract.py`; the conformance test checks them against `PROVIDER_INTERFACES.py`. No contract was changed.

### 2.2 Tests

| Test file | Gate | What it shows |
|---|---|---|
| `tests/unit/workers/test_confine_isolated.py` | E-G08 | Without a relay only loopback exists and nothing listens; the relay options go together; the CPU limit stops a spinning command, with and without a private root |
| `tests/unit/extraction/test_extraction_protocol.py` | E-G08 | Request framing and its bounds; replies with unknown keys, overlong fields, too many items, the wrong version, non-JSON, deep nesting, bad heading levels, control characters, unpaired surrogates, bidirectional overrides, a 5000-digit integer, negative counts or a missing truncation flag are refused |
| `tests/unit/extraction/test_html.py` | E-G03 | The golden article's metadata, headings and links; boilerplate links left out; empty and binary input `unsupported`; Latin-1 without a declared charset extracted; items and strings bounded; control characters removed; the host round trip, an unknown format, the nesting limit not applied to Python's stack, no `jsonschema` in the worker, a reply cut at the item or length bound marked truncated, and bidirectional and C1 controls removed |
| `tests/integration/extraction/test_parser_worker.py` | E-G08 | Through the real confinement: the golden page; no network (TCP refused or unreachable, a service socket absent); no service files, secrets, SSH keys, Docker socket or `/etc/shadow`; crash, hang, CPU spin, memory blow-up, output flood, partial output then hang, and a malformed reply each end one request with its code and leave no process; cancellation; a good extraction completes beside a hanging one; oversized input refused before start; an unconfinable host, or one that cannot start a process, raises `ExtractionUnavailable`; 1.2 MB on standard error does not stall a worker; `/tmp` and `/dev/shm` refuse an 8 MiB file |
| `tests/unit/extraction/test_native_text_provider.py` | E-G08, E-G03 | Registration and declaration; network settings refused; the golden page inspected through the worker; oversized input refused without a worker; concurrency bounded, and a queued request ends at its deadline or on cancellation; a truncated reply is partial; an unreadable capture is a result; each failure mapped to its issue |

Command: `uv run --locked pytest tests/unit/workers tests/unit/extraction tests/integration/extraction tests/unit/providers -q --run-slow`. Results of the full run are in §2.4.

### 2.3 Limitations

- Only HTML is processed; the other native formats are E02.
- Relative links are reported as written; resolution against the capture's final URL comes with `web_links` (E04).
- AppArmor hosts remain unverified, as for the browser worker.

### 2.4 Results

On the WSL2 x86-64 host (Python 3.15.2), 2026-12-15:

- `uv run --locked pytest tests/unit/workers tests/unit/extraction tests/integration/extraction -q --run-slow`: all passed (132).
- `scripts/check.sh --run-slow` on the final branch: ruff, mypy, the notices check and the suite pass: 5182 passed, 318 skipped. The skips are browser tests that need the release image's browser (`scripts/browser-gates.sh`) and hosts or tools absent here; none of them is an extraction test.
- `tests/integration/gates/test_clean_environment.py --run-slow`: 2 passed, after the new locked wheels were in uv's cache. Before that the gate reported BLOCKED, because `regex` could not be installed offline.
- A whole-branch review found no critical issues. Its seven fixed findings are covered by the tests in §2.2: replies with oversized integers or unsafe characters, truncation reported as partial, slot waits bounded by the deadline and cancellation, read and start failures as results, standard error drained, and 1 MiB temporary directories.

E-G08 and the HTML part of E-G03 are exercised by these tests, but the gates are not yet demonstrated: PRP-003 §7 runs them at E05, over every format.

### 2.5 Follow-up: minor review findings

Four findings the review graded minor were then fixed, each with tests in the files of §2.2:

- **Cheap refusal.** `parse_reply` decodes with the C JSON decoder first, which refuses deep nesting itself. It then checks the list lengths, and walks the value without recursion, stopping after `16 + 6 × max_items` values, all before the schema. Refusing a hostile reply therefore costs about as much as decoding it. Before, a 1 MiB reply of 45 000 tiny links held the event loop for 0.86 s. The tests compare the time to refuse with the time to decode the same bytes, best of three, rather than wall-clock limits, which fail under load.
- **Startup probe.** `confinement_problem` runs the launcher's `--probe` with the worker's arguments. The provider's `initialize` and `health` report `unavailable` with the reason. The tests cover the real probe on this host and a launcher that refuses.
- **Declared and actual charset disagree.** A page that declares UTF-8 but holds Latin-1 bytes, or invalid sequences, is extracted with its title and text. The tests already passed; they were missing.
- **Test-only options.** `run_extraction` takes only the request. Tests reach `_run_extraction` and `_confinement_problem` for broken hosts, an import path and extra request fields.

## 3. Formats (E02)

Authority: PRP-003 §5 E02; PC-040, PC-041, PC-042, PC-062; TC-026–028, TC-034, TC-051; AD-437. Recorded 2026-12-15 on the WSL2 x86-64 evidence host, Python 3.15.2.

### 3.1 What was built

- **Detection** (`grenslan.extraction.detect`), in the worker, within the first 64 KiB: PDF, PNG, JPEG, GIF, WebP, TIFF and ZIP signatures and NUL bytes are reported as unsupported, naming what was found; `<!doctype html` or `<html` is HTML, or XHTML with the XHTML namespace; SVG is unsupported; other markup declared as HTML or XHTML is parsed as declared; other markup is XML when the content has an XML declaration or was declared XML; a `{` or `[` start is tried as JSON and falls back to text. Content declared as JSON or XML is parsed as that format whatever it starts with, and is malformed if it is not valid in it. Otherwise the declared media type chooses among plain text, Markdown, CSV and TSV, defaulting to plain text. A requested format is parsed as that format and is malformed if the content is not valid in it. Text is decoded by its byte order mark, then its declared charset, then UTF-8, all strict.
- **Documents.** The worker replies with protocol version 2: metadata, an ordered list of blocks (heading, paragraph, list item, table row, code, quote, JSON value, XML element and attribute, CSV header and record), the links in each block, JSON and XML containers, CSV columns, and two flags: `truncated` when content was lost to a bound, `listing_truncated` when links, containers or columns stopped at `max_items`. The service checks the closed shape, the bounds and that each block carries exactly the fields its kind has (`grenslan.extraction.replies`).
- **Parsers.** HTML and XHTML: Trafilatura's main content, walked into blocks. Markdown: markdown-it-py's CommonMark parser with tables. JSON: the standard library, walked without recursion; JSON Pointer paths; a name repeated in one object keeps every value. XML: defusedxml with DTDs forbidden; restricted paths of local names with one-based positions, attributes of one element that share a local name included (`@id[2]`). CSV and TSV: the standard library's strict reader, TSV without quoting; the first row that is not blank is the header, and records are numbered from one without blank lines.
- **Representation** (`grenslan.extraction.representation`), in the service: the blocks joined by a blank line; zero-based half-open code-point offsets; one-based paragraph indices; sections numbered by heading in document order, each running to the next heading of the same or a higher level. Selection by one of section, heading, paragraphs, path or records, optionally narrowed by a character range; a selector the format does not have is `invalid_request`. Read returns whole blocks up to `max_chars` and names the offset where the rest starts. Find is literal, case-insensitive unless asked, within single blocks, with context from the same block; the query is at most 1,000 characters, because case-insensitive matching costs time in proportion to the query's length at every position. Sections are computed in one pass.
- **Provider.** `native-text` declares `content.inspect`, `content.read` and `content.find` for all eight formats. A document the worker cut makes any result `partial` with `resource_limit`; a read or find stopped by the caller's own `max_chars` or `max_matches` is `completed` with incomplete coverage and an omitted `offset` locator. Regular expressions, representations other than text and continuation identifiers are `unsupported_capability`.

### 3.2 Fixtures and outcomes

| Input | Outcome |
|---|---|
| Golden HTML, Markdown, text, CSV, TSV, JSON and XML (`tests/unit/extraction/pages/`) | Each format's structure; a found locator reads back to the same text through the confined worker (E-G03, E-G04) |
| JSON served as `text/html` | Detected as JSON; coverage reports the mismatch |
| `{not json` served as `text/plain` | Plain text |
| `{broken` or `hello` served as `application/json` | `extraction_failed` (malformed) |
| `42` served as `application/json` | JSON: one value |
| An HTML fragment without a doctype, served as `text/html` | HTML |
| PDF served as `text/html`; PNG; SVG | `unsupported_capability`, naming the format |
| Undecodable text | `extraction_failed`: not valid text in its character set |
| Billion laughs; external entity | `unsupported_capability`: DTDs and entities are not processed (E-G08) |
| JSON and XML nested 5,000 deep | `resource_limit` (E-G08) |
| Markdown nested 5,000 deep | `partial`: truncated, since the parser leaves deeper content out |
| A 3 MB CSV field, text past the output limit | `partial`: cut at a block, within `max_output_bytes` |
| A 200,000-character line | Consecutive blocks, nothing lost |

### 3.3 Measurements

Median and worst of five extractions of each golden file through the confined worker (start, parse, reply, checks):

| File | Median (s) | Worst (s) |
|---|---|---|
| golden-article.html | 0.267 | 0.270 |
| golden.md | 0.152 | 0.159 |
| golden.txt | 0.138 | 0.169 |
| golden.csv | 0.145 | 0.149 |
| golden.tsv | 0.135 | 0.137 |
| golden.json | 0.138 | 0.140 |
| golden.xml | 0.138 | 0.145 |

The formats other than HTML import no Trafilatura, so they cost little more than the worker's start (§1.2).

### 3.4 Limitations

- Each inspect, read and find starts its own worker; nothing is kept between calls.
- Plain text, Markdown, CSV and TSV are chosen by the declared media type.
- Links are reported as written; the capture's URL is not applied to relative links.
- XML paths drop namespaces; two elements, or two attributes, with the same local name in different namespaces are told apart only by position.
- Only a media type's type, subtype and charset reach the worker; one longer than 255 characters is refused as `invalid_request`.
- A Markdown document that reaches the 64-level nesting limit is marked truncated even if nothing deeper was left out.
- Regular-expression find is not offered: no engine was validated against pathological patterns.

## 4. Derived representations and provenance (E03)

### 4.1 What was built

- **Derived records in the artifact store** (`service/artifacts.py`, TC-035, TC-051, AD-391). `publish_derived` keeps a `text` or `structured` representation of one of the caller's own live originals. The record has:
  - `parent_artifact_ids` naming the original;
  - the public `processing` record;
  - the original's `source_id`, `capture_id` and expiry.

  It ends when its original ends:
  - released or expired as the original was;
  - unavailable when the original's bytes were found corrupt or missing;
  - removed with it on revocation;
  - shortened with it after delivery.

  Identical bytes of derived records within one application are stored once. An original's bytes are never shared with a derived record, and nothing is shared across applications.
- **The structured representation from the provider.** `native-text` answers `read(representation="structured")` by staging the whole validated document as canonical JSON (`replies.document_bytes`): sorted keys, no spaces, UTF-8. The worker-reply validator accepts these bytes unchanged.
- **The processing record** names the method (`native`), kind (`deterministic`), provider instance and time. Its `material_configuration` names the Grenslan version, the worker protocol version (now 3) and the Trafilatura, lxml, markdown-it-py and defusedxml versions.
- **Derivations** (`service/representations.py`).
  - **First use:** the first use of an original asks the first eligible `content.read` provider for the structured representation. The provider runs under the instance's own limits, not the caller's, so every caller gets the same representation; the caller's deadline and cancellation still apply. The service validates the result, then publishes `structured` (`application/json`) and `text` (`text/plain`, UTF-8).
  - **Later uses:** these deliver the stored structured artifact, digest-checked, validate it again and rebuild the representation without parsing. A mismatch is `integrity_error`, never a re-parse. A text artifact released on its own is published again from the stored document.
  - **What the provider can touch:** only the original being derived, and request-local staging.
  - **Failure cases:**
    - Concurrent first uses of one original derive once.
    - A full store is a retryable `resource_limit`, and the original stays deliverable.
    - A stored representation is never given to a provider as input.
- **Canonical URL.** The worker reports a page's declared canonical URL (`<link rel="canonical">` or `og:url`) as `canonical_url` in the structured document's metadata: the page's own claim, never resolved or followed. The public `Metadata` schema is closed, so it appears only there.

### 4.2 Fixtures and outcomes

| Case | Outcome | Test |
|---|---|---|
| Same URL observed twice | One `source_id`, two `capture_id`s and two sets of derived artifacts | `tests/integration/extraction/test_provenance_through_the_worker.py` |
| Identical bytes at two URLs | Same `sha256`; distinct `source_id`, `capture_id` and `artifact_id`, for the originals and their text | same |
| Same text in different bytes | Original digests differ, `text` digests match, identities distinct | same |
| Redirect | `requested_url` and `final_url` both in the capture; the source follows the final URL | same |
| Declared canonical URL | Kept in the structured document only, as the page's claim | same |
| Agreement | No key in any descriptor, capture or document names corroboration, agreement or confirmation | same |
| Capture facts on results | http (`live`, `hit`, `revalidated`) and browser captures: requested and final URL, time, method, the original's media type and cache status, valid against `Capture` | same |
| Search snippets | A discovery result carries its snippet and no capture; a retrieved item carries its capture and no snippet | `tests/unit/service/test_search_retrieval.py::test_a_search_snippet_is_not_a_capture` |
| Stable locators | A found locator resolves to the same text after a later use, on HTML, Markdown, CSV and JSON goldens; the stored text equals the representation's text | `tests/integration/extraction/test_derived_through_the_worker.py` |
| Store lifecycle | Lineage, shared capture and expiry, ending with the parent each way, shared bytes, refusals, derived bytes never attached | `tests/unit/service/test_derived_artifacts.py` (18) |
| Derivation | First use, reuse, concurrency, integrity, provider failure, full store, invalid staged bytes, parent released mid-derivation, other owner, operator limits, the resource guard, reuse while the provider is unavailable, a read not of the whole document | `tests/unit/service/test_representations.py` (19) |

### 4.3 Measurements

The golden fixtures, through the real worker on the WSL2 evidence host, median of 5 runs. "First use" includes the worker, validation and both publishes; "reuse" includes the digest-checked read, validation and rebuild.

| Fixture | First use | Reuse |
|---|---|---|
| golden-article.html | 0.304 s | 1.3 ms |
| golden.md | 0.162 s | 1.0 ms |
| golden.txt | 0.139 s | 0.7 ms |
| golden.csv | 0.142 s | 0.9 ms |
| golden.tsv | 0.142 s | 0.7 ms |
| golden.json | 0.138 s | 1.0 ms |
| golden.xml | 0.141 s | 1.2 ms |

### 4.4 Limitations

- Representations are derived on first use only. `web_open` derives them only for a direct HTTP page asked for `text` or `structured` (§5); traversal and search retrieval keep their own page reader.
- A declared canonical URL is reported only in the structured artifact; the public metadata has no field for it.
- Same text in different bytes is visible only by comparing `text` digests; no similarity or near-duplicate analysis is done.
- Reuse is found by the processing record the provider last reported in this process; artifacts do not survive a restart.
- Identical derived bytes are shared within one application, so stored bytes found corrupt end every record of them in that application, other users' included. Each affected user's next use derives again.
- A stored representation is reused while its content provider is unavailable; a first use then answers `provider_unavailable`.

## 5. Public tools (E04)

### 5.1 What was built

- **`web_read`, `web_find`, `web_links`** (`service/web_inspect.py`, TC-017, TC-049, TC-051, AD-382–384, AD-392). They take an artifact URI the caller may access, an original or a representation derived from it, and answer from the original's stored representations through `Derivations` (§4). Nothing is acquired again: an unknown, another caller's or a released artifact is `not_found` (TC-058, AD-435), and an expired or damaged one is answered as it ended. A context that may not fetch artifacts is refused first with `access_restricted`, as `web_open` does. All three run synchronously or as an operation.
- **Provenance.** Every page carries the original's capture. The first `content` item of each `web_read` page also carries the `text` artifact's descriptor, which names its parent original and processing. `Match` and `Link` have no artifact field; their provenance is the capture together with the caller's `resource_uri`.
- **`web_read`** selects by `section`, `heading` and `character_range` (a selector the format lacks is `invalid_request`) and returns one `content` item per block piece, located by section, paragraph and character offsets.
- **`web_find`** matches literal text, case-insensitive unless asked; regex is `unsupported_capability`. Matches never span blocks. Coverage describes the whole search a continuation chain belongs to, so the last page of a chain that finds nothing still reports `complete: true` over the whole text. Coverage is never complete over a document the worker truncated.
- **`web_links`** lists `Document.links`, which for HTML are the links in the main content. `resolved_url` is the link resolved against the capture's final URL, given only for an absolute `http`/`https` URL with a valid host, in ASCII (IDNA) form. `relation` compares hosts after normalization. The `relation`, `domains` (subdomains match), `file_types` and `anchor_text` filters combine with AND. A link grants no retrieval authority.
- **Bounds.** Defaults are `max_chars` 20,000, `max_matches` 20, `context_chars` 100 (at most 1,000) and `max_results` 100; matches and links never exceed the content instance's `max_items`. Output is bounded by the lower of the caller's `execution.max_output_bytes` and the operator's output limits. When only the caller's limit shortens a page, the page is `completed` with `omitted` and a continuation. When the operator's limits do, it is `partial` with a `resource_limit` issue naming the effective value.
- **Continuation** (`service/continuations.py`). A token is a random handle to in-memory state: owner, tool, a fingerprint of the request without `continuation` and `execution`, the original, the structured artifact and the position. It lives for `cache.cursor_lifetime_ms`, at most 1,024 are held, and the oldest is dropped first. An unknown, expired, another caller's or another tool's token, one presented with other arguments, and one whose representation has since ended all get the same `invalid_request`.
- **`web_open`** (PRP-003 §3.2, §6): `web_open` uses this layer for the text and structured representations of a direct HTTP page, while traversal and search retrieval keep the PRP-002 page reader. A direct HTTP page asked for `text` or `structured` is derived from its original. `text` adds the `text` artifact and the text inline within `web_open`'s text allowance (located as an offset range and `omitted` when cut). `structured` adds the `structured` artifact. When the content layer cannot derive it, the item keeps its original and the issue that the representation is not produced, with the layer's issue added. The retrieval cache keeps the item as acquired, without the derived records; a hit derives for its own caller. `web_traverse` and `web_search.retrieve` keep the PRP-002 page reader.

### 5.2 Fixtures and outcomes

| What | Assertion | Where |
|---|---|---|
| E-G04 | A literal match's locator reads back the same text through `web_read`, on HTML, Markdown, CSV and JSON goldens through the worker | `tests/integration/extraction/test_inspection_through_the_worker.py` |
| E-G05 | `web_read`, `web_find` and `web_links` results carry a valid capture with requested and final URL, method, capture time, media type and cache status | same |
| E-G06 | A 120-character capped read of a multi-section golden page resumes to the end; every page carries the capture; the pages join to the whole text | same |
| E-G07 (tool paths) | Access refused for a context without artifact fetch; unknown, foreign and released are `not_found`; expired answered as expired; forged, foreign, other-tool, changed-argument, expired and ended-representation tokens refused alike | `tests/unit/service/test_web_read.py`, `test_web_find.py` |
| Bounds | Defaults, caller and operator output limits, escaped and multi-byte text under a small limit, item and context caps | `test_web_read.py`, `test_web_find.py`, `test_web_links.py` |
| Links | Resolution of relative, query, fragment, scheme-relative, IDNA, port, `mailto:`, `javascript:` and malformed links; every filter | `test_web_links.py` |
| `web_open` | Text and structured over HTTP, a long text cut, unprocessable content, the original unchanged, a cache hit by another user, a traversal reading its own text | `tests/unit/service/test_web_open_representations.py` |
| Service | The tools are listed as enabled with their notes; `web_read` and `web_links` synchronously and `web_find` as an operation through the running service | `tests/integration/service/test_inspection_service.py` |

### 5.3 Measurements

A 20,000-character read serializes to at most about 120 KiB even when every character needs a six-byte JSON escape, well under the default 1 MiB output limit, so the default length is never lowered by the default limit.

### 5.4 Limitations

- `web_links` lists main-content links only for HTML; navigation and boilerplate links are absent. A page's `<base href>` and declared canonical URL are not used for resolution.
- `web_read` and `web_find` report truncation but not a mismatch between the detected and declared format; the provider's own inspection reports it.
- Continuation tokens do not survive a restart, like the artifacts they page through.
- A `web_open` text derivation shares the call's deadline; a slow parse can leave the item with its original only.

### 5.5 Gate runs

The foundation and retrieval gates were rerun on the finished tools (`scripts/browser-gates.sh`, commit 7ac1707): [`evidence/RETRIEVAL-GATES-2026-12-16.md`](evidence/RETRIEVAL-GATES-2026-12-16.md) and [`evidence/FOUNDATION-GATES-2026-12-16.md`](evidence/FOUNDATION-GATES-2026-12-16.md). Every gate passed except F-G01, and R-G01 with it: four container smoke checks failed in that run. F-G01 alone on the same commit and image passed ([`evidence/FOUNDATION-GATES-2026-12-16-partial.md`](evidence/FOUNDATION-GATES-2026-12-16-partial.md)), as did `docker/smoke-test.sh grenslan:gate` alone, so the failure did not recur.


## 6. Milestone exit (E05)

Authority: PRP-003 §5 E05, §6, §7, §9. Recorded 2026-12-16 on the WSL2 x86-64 evidence host, Python 3.15.2.

### 6.1 What each format exposes

Every format gives ordered blocks joined into one text, with character ranges for every locator. `paragraphs` selects blocks by their one-based index in every format. The other structure depends on the format:

| Format | Blocks | Selection besides a character range | Locators | Links | Hierarchy or columns |
|---|---|---|---|---|---|
| HTML, XHTML | Heading, paragraph, list item, table row, code, quote, from the main content | `section`, `heading`, `paragraphs` | `paragraph`, with section and heading | Links in the main content | None |
| Markdown | Heading, paragraph, list item, table row, code, quote | `section`, `heading`, `paragraphs` | `paragraph`, with section and heading | Inline links | None |
| Plain text | Paragraph | `paragraphs` | `paragraph` | None | None |
| JSON | One per scalar value | `path` (JSON Pointer), `paragraphs` | `path`; `whole` for a document that is a bare scalar | None | Objects and arrays, with their sizes |
| XML | Element text and attributes | `path` (restricted XML path of local names), `paragraphs` | `path` | None | Elements, with their child counts |
| CSV, TSV | Header and one per record | `records`, `paragraphs` | `record` | None | Columns from the header |

A selector the format does not have is `invalid_request`. This includes the selectors of formats this layer does not process (`pages`, `sheet`, `cells`, `slides`, `region`, `frames`).

### 6.2 Configuration and limits

The `native-text` provider, its worker limits and its output bounds are configured as SERVICE-CONFIGURATION §7e describes. The tool defaults and bounds are in §5.1. No setting was added in E05.

### 6.3 Evidence added in E05

- `scripts/gate-evidence.sh --milestone extraction` reports E-G01 to E-G08 in the PRP-003 §7.1 format, from `tests/extraction-gates.toml`. E-G01 is the whole retrieval gate run, `scripts/browser-gates.sh`, which itself reruns the foundation gates.
- Each gate's negative assertions name marked tests, and `tests/unit/test_gate_coverage.py` fails if one of them loses its gate mark. E-G07 covers unknown, foreign, released and expired artifacts; another application's capture and token; tokens outside their scope; changed stored bytes; and an unavailable provider with nothing stored. E-G08 covers worker network, files and sockets, memory, crash and hang, and entity declarations.
- `test_another_applications_capture_and_token_are_refused`: another application gets `not_found` for the capture and `invalid_request` for its token, and nothing is parsed.
- `test_a_crash_or_hang_ends_only_its_own_request`: a crashing and a hanging worker run beside a real extraction, and the real extraction still completes. No worker is left running.
- `test_at_most_nineteen_public_tools_are_implemented` and `test_inspection_tools_are_not_advertised_without_a_content_provider` cover PRP-003 §6. At most 19 tools are implemented. With no content provider, the service advertises `web_search` but none of `web_read`, `web_find` or `web_links`, so MCP does not serve them.

### 6.4 Results

| Check | Command | Result |
|---|---|---|
| Everyday checks with slow tests, commit 942a031 | `scripts/check.sh --run-slow` | 5,596 passed, 318 skipped (the browser tests, which run in the browser image under E-G01), 0 failed; 16 min 24 s |
| Extraction gates, commit 942a031, clean tree | `scripts/gate-evidence.sh --milestone extraction --require-demonstrated` | E-G01 to E-G08 PASS; milestone gate demonstrated |

Reports: [`evidence/EXTRACTION-GATES-2026-12-16.md`](evidence/EXTRACTION-GATES-2026-12-16.md). They also include the nested retrieval run [`evidence/RETRIEVAL-GATES-2026-12-16-2.md`](evidence/RETRIEVAL-GATES-2026-12-16-2.md), where R-G01 to R-G25 passed, and the foundation run [`evidence/FOUNDATION-GATES-2026-12-16-2.md`](evidence/FOUNDATION-GATES-2026-12-16-2.md), where every gate passed. In this run the container smoke checks that failed once in §5.5 passed.
