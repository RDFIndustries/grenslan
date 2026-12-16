# Extraction handoff (PRP-003)

This is the handoff for the extraction milestone (PRP-003 §9). It summarizes what was built, how it was validated, what remains open and what the next milestone needs. The details are in [`EXTRACTION-VALIDATION.md`](EXTRACTION-VALIDATION.md); the executed gate evidence is in [`evidence/EXTRACTION-GATES-2026-12-16.md`](evidence/EXTRACTION-GATES-2026-12-16.md), with the retrieval and foundation reruns it contains in [`evidence/RETRIEVAL-GATES-2026-12-16-2.md`](evidence/RETRIEVAL-GATES-2026-12-16-2.md) and [`evidence/FOUNDATION-GATES-2026-12-16-2.md`](evidence/FOUNDATION-GATES-2026-12-16-2.md); the status of every architecture acceptance criterion is in [`ACCEPTANCE-STATUS.md`](ACCEPTANCE-STATUS.md).

## 1. Outcome

The extraction milestone gate is demonstrated. On 2026-12-16, `scripts/gate-evidence.sh --milestone extraction --require-demonstrated` ran on commit `942a031` with a clean tree. E-G01 to E-G08 passed, including E-G01's full rerun of the 25 retrieval gates with their browser runs and of the 20 foundation gates. `scripts/check.sh --run-slow` on the same commit passed 5,596 tests and skipped 318, the browser tests, which run in the browser image under E-G01. No test failed.

PRP-003 owns six acceptance criteria, and all six are now verified: T-391, T-401, T-402, T-404, T-411 and T-489. T-409 and T-410 are partial, with their text-format portions shown; their binary-format portions belong to PRP-004. ACCEPTANCE-STATUS.md now counts 36 verified, 85 partial and 20 unverified, of 141.

The work is on `main`. Nothing is released.

## 2. Changes by work package

| Package | What it delivered | Record |
|---|---|---|
| E01 | Preflight of the parsers and their licenses; the confined parser worker (no network, private read-only root, memory and CPU limits, one worker per extraction) and the re-validation of its replies; the `native-text` content provider for HTML | EXTRACTION-VALIDATION §1, §2 |
| E02 | Format detection and parsing of HTML, XHTML, plain text, Markdown, JSON, XML, CSV and TSV into one document shape; the service-side `Representation` with selection, reading and literal finding | §3 |
| E03 | `structured` and `text` representations derived once per capture and kept as artifacts of it, with lineage, processing records and digests; capture provenance on every result | §4 |
| E04 | `web_read`, `web_find` and `web_links`; in-memory continuation tokens; `web_open` adds `text` and `structured` for direct HTTP pages | §5 |
| E05 | The extraction gate run, the E-G07 negative-path evidence, this handoff | §6 |

Merges to `main`, latest first: E05 (branch `e05-integration-handoff`), `8685106` (E04 minors), `e7cd2c0` (E04), `19c344e` (E03 minors), `d8df282` (E03), `5179119` (E02), `a20e306` (E01 follow-ups), `8b1d4ab` (E01), after `4f5305d` adopted PRP-003. No public schema, Tool Contract or Provider Contract change was made: the adopted schemas already define these tools, derived artifacts and the content processor declarations.

## 3. Enabled tools and providers

Tools enabled where the configuration and the credential permit them (PRP-003 §6), 19 in all: the 16 of PRP-002 (RETRIEVAL-HANDOFF §3) and `web_read`, `web_find` and `web_links`. The three new tools need an enabled content instance that declares `content.read`, and their callers need `artifact_get`; Otherwise `capabilities_get` reports them disabled, or unavailable while a declared instance is not serving. `web_open` adds the `text` and `structured` representations of a direct HTTP page. Uploads and the `document_*` tools are PRP-004's (PRP-003 §3.3); the other adopted tools are not listed by MCP and give an explicit `unsupported` outcome.

Provider added: `native-text` (family `content`), which inspects, reads and finds in the eight native text formats in a confined parser worker. Configuration: SERVICE-CONFIGURATION §7e. What each format exposes: EXTRACTION-VALIDATION §6.1.

## 4. Reproducing the build and the evidence

| What | Command |
|---|---|
| Everyday checks (lock, lint, format, types, tests) | `scripts/check.sh` |
| With the slow tests | `scripts/check.sh --run-slow` |
| Every extraction gate, rerunning every retrieval gate (with the browser runs) and the foundation gates, with dated reports | `scripts/gate-evidence.sh --milestone extraction --require-demonstrated` |
| One extraction gate's tests | `uv run --locked pytest --gate E-G04 --run-slow` |
| The extraction tests | `uv run --locked pytest tests/unit/extraction tests/integration/extraction tests/unit/service -q --run-slow` |

E-G01 runs `scripts/browser-gates.sh`, which builds the release and browser test images and runs the retrieval milestone (RETRIEVAL-HANDOFF §4); its R-G01 runs the foundation milestone. The parser worker tests need mount and PID namespaces; on a host without them they skip as BLOCKED, which leaves the gate unpassed.

## 5. Security decisions and runtime constraints

- Nothing is parsed in the service process. Each extraction starts a new worker under the same confinement launcher as the browser worker, with no network at all (loopback only, no relay), a private read-only root holding only system libraries, the Python environment and Grenslan, its own user, PID and mount namespaces, memory and CPU limits, and 1 MiB `/tmp` and `/dev/shm`. A host that cannot confine the worker makes the provider `unavailable`; it never parses unconfined.
- The worker is killed at the request's deadline, on cancellation, or when its output passes the limit; a crash, hang, memory blow-up or flood ends that request only, with an explicit issue.
- The service re-validates every reply against a closed, bounded shape before using it, and refuses a malformed one cheaply.
- XML with a document type declaration is refused: no entity, DTD or external reference is resolved. Parsers get bytes, never a URL.
- Representations are derived under the instance's limits, never a caller's, so every caller gets the same one; a stored representation is digest-checked on every use, and a mismatch is `integrity_error`, never a silent reparse.
- Every read, find and link listing is authorized against the caller's own context: an artifact URI, locator or continuation token is not authorization. Another context's or another application's capture is `not_found`; a token outside its owner, tool and request is refused like an unknown one. A link grants no retrieval authority.
- An incomplete read or search is never reported complete: a document the worker truncated makes every answer `partial`, and a find over it never proves absence.
- Extraction needs no LLM, GPU, embeddings, network or runtime download.

## 6. Open risks and limitations

- **Formats:** HTML and XHTML give their main content only; navigation and boilerplate links are absent. Plain text, Markdown, CSV and TSV are told apart by the declared media type. XML paths use local names. The first non-blank CSV or TSV row is the header; TSV has no quoting.
- **Find** is literal only; no regular-expression engine has been validated against pathological patterns.
- **Persistence:** representations, continuation tokens and the reuse records are in memory or temporary storage and do not survive a restart.
- **Cost:** each inspect, read and find of a capture not yet derived starts a worker (about 0.15 s, 0.3 s for HTML); a `web_open` derivation shares the call's deadline, so a slow parse leaves the item with its original only.
- **Shared derived bytes** within one application: stored bytes found corrupt end every record of them in that application, and each user's next use derives again.
- **AppArmor hosts** remain unverified for the parser worker, as for the browser worker; arm64, rootless Docker, and Windows and macOS Docker are untested.
- **Traversal and search retrieval** keep the PRP-002 page reader; only `web_open` uses this layer (PRP-003 §3.2).

## 7. Deferred work

- No PRP-003 review finding is open: the deferred minor findings of E01 to E04 were fixed before E05 (Archon 5c3cc080, 9fa270c3, 410374f0, b5ea15d2).
- Carried from PRP-002: deferred review findings (Archon 57feeec9, bff18576); parked by the maintainer: user-agent profiles (4b5a03bf), ad blocking (dffd5715), testing on an AppArmor host (f903475c).
- Within this layer, not scheduled: regular-expression find, once an engine is validated against pathological patterns; moving `web_traverse` and `web_search` retrieval from the PRP-002 page reader to this layer (PRP-003 §3.2).
- Later milestones, per PRP-000: uploads, the `document_*` tools and PDF, image, OCR, table and Office processing (PRP-004); expiring references, verification and optional intelligence (PRP-005); packaging, SDK, CLI and conformance (PRP-006). ACCEPTANCE-STATUS.md names what each partial or unverified criterion still needs.

## 8. PRP-004 prerequisites

PRP-003 §9 says not to start PRP-004 implementation until this milestone's gate is demonstrated and PRP-004 is reviewed. Before then: maintainer review of this handoff, the gate reports and ACCEPTANCE-STATUS.md, and a reviewed PRP-004.

What PRP-004 can build on:

- **The ContentProcessor layer.** Processors implement the adopted `InspectProcessor`, `ReadProcessor` and `FindProcessor` protocols (`providers/contract.py`, mirrored from `PROVIDER_INTERFACES.py`), are registered as content instances by operator configuration, and are selected by `routing.content`. A processor reads the capture through the request's input resource and stages output through request-local staging; it never touches the artifact store. `document_*` tools are meant to call the same processors unchanged (PRP-003 §3.3).
- **The parser worker.** `grenslan.extraction.worker.run_extraction(media_type, format, body, *, limits, deadline_monotonic, cancellation)` runs one extraction in a new confined worker and returns a validated `Document` or a `HostFailure`, raising `ExtractionUnavailable` or `ExtractionFailed`. The worker speaks protocol version 3 (`grenslan.extraction.protocol`): a request of a 4-byte header length, a JSON header stating the body size and the body, on standard input, one JSON reply on standard output, checked by `grenslan.extraction.replies.parse_reply`. A new format is added to `FORMATS` and to the host's `_parse` dispatch as a parser module, inside the same worker and limits; a parser that needs more (a native binary, more memory or files) extends the worker's root and limits explicitly rather than loosening them for every format.
- **The document shape and representation conventions.** A `Document` is metadata, ordered blocks (each of one kind with exactly that kind's fields), links per block, containers, columns and the `truncated` and `listing_truncated` flags. Its `Representation` joins the blocks by a blank line; offsets are zero-based, half-open code-point ranges into that text; paragraphs are one-based block indices; sections are numbered by heading in document order. A locator is `paragraph` (with section and heading), `path` (JSON Pointer or the restricted XML path), `record` (CSV/TSV row) or `whole`, always with its character range.
- **Derived representations.** `Derivations.representation(invocation, artifact_id, timeout=...)` (`service/representations.py`) derives `structured` (canonical JSON of the document) and `text` once per original and reuses them; each derived artifact names its parent, the processing record (method, kind, instance, time, parser versions) and the original's capture, and ends with the original.
- **Inspection tools and continuation.** `service/web_inspect.py` answers read, find and links from a `Derived`; `service/continuations.py` issues tokens bound to owner, tool, request fingerprint, original and position.

What PRP-004 must not assume:

- That the parser worker accepts binary formats, native libraries or OCR engines today: detection reports PDF, images, ZIP-based and other binary signatures as unsupported.
- That an upload ingress exists: there is none, and it is a new authenticated surface.
- That representations, tokens or reuse records persist across a restart.
