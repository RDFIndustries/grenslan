# Grenslan

**Open-source, self-hosted research infrastructure for AI agents and applications.**

Discover. Retrieve. Examine. Deliver.

Grenslan is a standalone, multi-user service designed to give AI agents, applications and other authorized clients access to search, information retrieval and document processing through secure Model Context Protocol (MCP) and REST interfaces.

It is not a plugin that runs inside an agent. It is a self-hosted service that any MCP or REST client can connect to. An agent that adds it as an MCP server gains tools to search the web, open and read pages, drive a confined browser, and read uploaded or retrieved documents. The agent never touches the network or a parser itself, and Grenslan never needs to know which agent framework or model is calling.

Developed by RDF Industries, Inc., Grenslan takes its name from the Old Norse word for inquiry. It is an independent project, not an extension of any particular agent framework, model or knowledge platform.

## Why a separate service

Reaching the open web is the riskiest thing an agent does. Pages, scripts, PDFs and images are written by strangers. They can carry instructions aimed at the model, exploit a parser, or lead a request to a private address. Grenslan handles that work in one place, built for it, rather than in every agent that needs it:

- **One safety boundary.** Browsers and document parsers run in confined, short-lived workers with no access to credentials or other users' data. Every outbound connection is checked against the operator's network policy, redirects and script requests included. Retrieved content is returned as data and never acts as an instruction.
- **Shared by every client.** Several agents, applications and users can use one deployment. Each gets its own authorization, limits and private results, and none needs its own browser, search setup or PDF toolchain.
- **Replaceable on both sides.** Agents reach it through MCP and REST. Behind it, search engines, browsers and document processors are providers the operator chooses and can swap. Neither side depends on the other's internals.
- **Kept to its job.** Reasoning, planning, memory and long-term storage stay with the consuming application, so Grenslan needs no language model, GPU, vector store or hosted service to do core research.

## Project status

Grenslan is in development. The foundational v0.1 architecture is adopted as **Revision 33**, with Tool Contract revision 22 and Provider Contract revision 21. The capabilities described below are the intended v0.1 scope; only those listed in the next paragraphs are implemented. Nothing is released.

The first milestone (PRP-001, the foundation) is implemented and its 20 gate checks pass. It provides:

- `web_search` and `image_search`, through bundled SearXNG or an approved external SearXNG instance, plus specialized discovery from arXiv, Crossref, PubMed, OpenAlex and GitHub;
- `capabilities_get`, and the operation tools `operation_status`, `operation_results` and `operation_cancel` for work run asynchronously;
- MCP (Streamable HTTP, revision 2026-07-28) and REST, over HTTPS only, with static application credentials or OAuth access tokens.

The second milestone (PRP-002, retrieval) is implemented and handed off for review. Its full gate run passes every gate but one, R-G23, which waits on the deferred evaluation of an alternative browser, so the milestone is not yet demonstrated ([`RETRIEVAL-HANDOFF.md`](docs/implementation/RETRIEVAL-HANDOFF.md)). It adds, each subject to the caller's permissions and the operator's configuration:

- `web_open`: one URL or a bounded batch over direct HTTP(S), or rendered in a transient confined Chromium session for a caller holding `browser_render`, with a published rule for when `route: auto` renders, bounded retries, a bounded retrieval cache, and bot-detection challenges handled by the deployment's policy (refused by default);
- `web_traverse`, which follows a site's content links within its host under depth, page and destination limits, and `web_search` with `retrieve`, which acquires pages from its own results;
- the browser session tools `browser_session_create`, `browser_navigate`, `browser_observe`, `browser_interact`, `browser_screenshot` and `browser_session_close`;
- `artifact_get` and `artifact_release` for the originals, DOMs, screenshots and downloads these tools retain.

The third milestone (PRP-003, extraction) is implemented and its gates pass ([`EXTRACTION-HANDOFF.md`](docs/implementation/EXTRACTION-HANDOFF.md)). It adds `web_read`, `web_find` and `web_links`, which read, search and list the links of a retrieved page in HTML, XHTML, plain text, Markdown, JSON, XML, CSV and TSV, parsed in a confined worker with no network access.

The fourth milestone (PRP-004, documents, images and OCR) is implemented and its gates pass ([`DOCUMENTS-HANDOFF.md`](docs/implementation/DOCUMENTS-HANDOFF.md)). It adds:

- uploads over REST, owned by the context that uploaded them;
- `document_open`, `document_inspect`, `document_read`, `document_find` and `document_tables` for the text formats, PDF, DOCX, XLSX and PPTX, `document_render` for PDF pages and regions, and `document_media` for the images in PDF and Office files;
- PDF reading page by page, so long publications are read in bounded windows with continuations. Scanned pages are recognized by Tesseract OCR, and an optional layout provider (Docling's layout and table models) gives reading order, headings and table cells. Uncertain text, such as OCR output, is marked as uncertain;
- `image_open`, `image_inspect`, `image_transform` and `image_ocr` for PNG, JPEG, WebP, TIFF, GIF and SVG: inspection with embedded metadata, crops, resizes, thumbnails, rotations and conversions that keep that metadata, and OCR frame by frame. SVG is drawn by MuPDF, which does not apply stylesheets; answers say when that applies;
- DOCX, XLSX and PPTX read as stored with python-docx, openpyxl and python-pptx: sections, headers and notes, sheets read one at a time with formulas and their stored values, and slides with their objects. Office files are not rendered; [`docs/guides/OFFICE-RENDERING.md`](docs/guides/OFFICE-RENDERING.md) describes converting them to PDF outside Grenslan.

The fifth milestone (PRP-005, artifacts) is in progress. It adds the evidence tools:

- `citation_get`, which resolves a citation ID, or makes a citation for a locator in text Grenslan already holds. `web_find`, `document_find` and `quotation_verify` give each match a citation when the caller may use `citation_get`. While its artifact is available, a citation resolves with an excerpt. Once the artifact has ended, the citation reports it `expired`, `corrupt` or `unavailable` without one for as long as the artifact is remembered, and after that its ID is no longer found;
- `quotation_verify`, which reports where a quotation occurs in an artifact's stored text, exactly or after whitespace, line-ending and Unicode normalization. It reads every selected page, sheet or frame within the caller's time, reports what it could not read and never answers a mismatch it has not checked. OCR text is uncertain, so a check against it is `inconclusive`;
- `source_verify`, which re-hashes retained bytes against their digest (`integrity`), observes a source again live without the cache (`fresh`) or compares a new observation with an earlier capture by digest, optionally listing the changed blocks (`compare`).

None of them judges whether content is true or reliable. That makes all 33 of the contract's tools. The release image contains no browser: rendering and the browser session tools need the local browser image described under [Trying it](#trying-it). [`FOUNDATION-HANDOFF.md`](docs/implementation/FOUNDATION-HANDOFF.md), [`RETRIEVAL-HANDOFF.md`](docs/implementation/RETRIEVAL-HANDOFF.md), [`EXTRACTION-HANDOFF.md`](docs/implementation/EXTRACTION-HANDOFF.md) and [`DOCUMENTS-HANDOFF.md`](docs/implementation/DOCUMENTS-HANDOFF.md) summarize the milestones, [`ACCEPTANCE-STATUS.md`](docs/implementation/ACCEPTANCE-STATUS.md) gives the status of each acceptance criterion, and [`FOUNDATION-VALIDATION.md`](docs/implementation/FOUNDATION-VALIDATION.md) and [`RETRIEVAL-VALIDATION.md`](docs/implementation/RETRIEVAL-VALIDATION.md) record how each part was validated.

### Known limitations

- **Validated host:** the containers are validated on one host only: Docker Engine 29.8.2 on WSL2, Linux x86-64. The seccomp rules are written for x86-64 and arm64, but arm64, rootless Docker, and Windows and macOS Docker are untested.
- **Ubuntu 23.10 and later:** bundled SearXNG and browser workers are expected to be unavailable there, because of the AppArmor restriction on unprivileged user namespaces. They fail closed rather than running unconfined. The AppArmor profile in `docker/` has never been loaded on an AppArmor host. An external SearXNG instance is not affected.
- **Browser image:** the browser binary is not yet cleared for redistribution, so the browser image may only be built and used locally, never published.
- **Browser identity:** a browser profile can use only the engine's own user agent; alternative browsers are not evaluated.
- **Render readiness:** a page whose content arrives after the chosen readiness point is answered `partial` with `complete: false`, never as complete.
- **Formats:** text formats, PDF and images are processed. Office documents are read as stored and never rendered. PDF layout analysis needs the image's optional `layout` extra and a worker memory limit of about 3 GiB. On a CPU it takes about 5 seconds a page.
- **Retry holds:** an origin held by a Retry-After is held in the service process's memory only, and a restart forgets it.
- **Admission fairness:** limits apply per application, so users of one busy application can delay each other's work. Heavy work is bounded at admission; there is no end-to-end load test yet. EXECUTION-DESIGN.md E1 gives sizing guidance.
- **Sample values:** the limits in the sample configuration are illustrative, not measured recommendations.

### Trying it

Build the image, then run it as [`docker/README.md`](docker/README.md) describes. [`SERVICE-CONFIGURATION.md`](docs/implementation/SERVICE-CONFIGURATION.md) covers TLS, credentials, providers and every other setting. The image can issue a certificate (`grenslan tls new`) and a consumer token:

```sh
docker build -f docker/Dockerfile -t grenslan:dev .
# Prints a token for the consumer and the token_sha256 line for the service file.
docker run --rm --network none --entrypoint grenslan grenslan:dev credential new
```

A REST search, trusting the CA that issued the service certificate:

```sh
curl --cacert ca.pem https://grenslan.example:8443/api/v1/tools/web_search \
  -H "Authorization: Bearer $GRENSLAN_TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "graphene thermal conductivity", "max_results": 5}'
```

MCP clients connect to `https://grenslan.example:8443/mcp` with the same bearer token.

The image includes Debian's Chromium headless shell for page rendering and the browser tools; enable a `browser` provider to use them ([`docker/README.md`](docker/README.md#browser)).

### Client requirements

Clients need **Python 3.15 and/or OpenSSL 3.5**. Grenslan accepts only TLS 1.3 with a hybrid post-quantum key exchange (X25519MLKEM768 preferred), on every network including localhost, and older TLS stacks cannot complete the handshake. A client that acts for several users or agents sends their identity in the `Grenslan-User-Id`, `Grenslan-Agent-Id` and `Grenslan-Instance-Id` headers on every call. A single-agent client sends constant values. See the [client integration guide](docs/guides/CLIENT-INTEGRATION.md) and the [example clients](examples/clients/).

## What Grenslan is designed to do

- **Search and discovery:** General web and image search, specialized scientific and technical search, configurable private repositories and deployment-specific data providers.
- **Content retrieval:** Direct HTTP retrieval and isolated browser-based rendering for dynamic pages, with bounded navigation and traversal.
- **Browser interaction:** Typed actions on an observed page, with every data-changing request refused outside the action that allows it, and user logins supplied over REST, never through a model. A site that changes data through a plain GET request is not stopped; that is an accepted, documented risk.
- **Document and image processing:** Structured HTML extraction, text and data formats, PDFs, images, OCR, tables and Office documents, with explicit processing limitations.
- **Source provenance:** Preserve source attribution, capture information, content hashes and applicable page, section or region locators. Distinguish observed source content, search snippets and derived representations.
- **Artifact delivery:** Return relevant excerpts, metadata and authorized resource references so clients can inspect or retrieve large documents independently, without placing entire binary artifacts into a model's context.
- **Optional intelligence:** Support operator-configured inference for document interpretation, visual analysis, OCR or translation. Core research does not require a language model or GPU.

Search results are intended to preserve available provider attribution and ranking, with transparent relevance-based aggregation where applicable. Relevance is not evidence of factual reliability, and Grenslan does not apply a generalized source-trust or ideological ranking system.

## How it fits together

```mermaid
flowchart LR
    C["AI agents / applications"] -->|MCP or REST over HTTPS| A["Grenslan"]
    A --> S["Search providers"]
    A --> R["HTTP / isolated browser"]
    A --> P["Document and image processors"]
    P -. Optional .-> I["Authorized inference provider"]
    A -->|Attributed results and resource references| C
```

Grenslan is designed to work with QOR, Mnemosyne, Zygos and independently developed clients. None is a prerequisite. The consuming application retains responsibility for reasoning, orchestration, memory, knowledge indexing and long-term evidence retention.

Grenslan is not an autonomous research agent, an agent framework, a permanent research archive, a vector database or an authority that determines what a consumer should believe.

## Reference architecture

Python is the reference implementation language. The planned reference deployment is a primary Linux Docker container with an internal, separately managed SearXNG process. An operator may instead configure an existing authorized SearXNG instance.

| Area | Planned reference approach |
|---|---|
| General search | SearXNG |
| Specialized discovery | arXiv, Crossref, PubMed, OpenAlex and GitHub |
| Web retrieval | HTTPX and Playwright-controlled Chromium |
| Content processing | Replaceable, format-specific extraction, rendering and OCR providers |
| Consumer interfaces | Versioned MCP and REST; Python SDK and CLI as authorized clients |
| Execution | Bounded asynchronous I/O and isolated workers |
| Storage | Minimal internal persistence and bounded, expiring artifact cache |

The provider architecture is intended to support operator-authorized extensions without changing public research contracts. Alternative browsers, processing libraries and inference providers remain subject to compatibility, licensing and security validation.

The reference deployment targets Linux x86-64 and ARM64 containers, with Windows and macOS Docker environments subject to compatibility validation. Connected, restricted-network, internal-only and offline processing configurations are part of the baseline. Live public search requires connectivity to approved search providers.

## Security and privacy

Security and isolation are foundational requirements, not optional features to be added later.

- All consumer-facing MCP, REST and artifact-delivery network interfaces require HTTPS, including same-host and private-network deployments.
- MCP will use the current stable specification at implementation/release time, with Streamable HTTP over HTTPS and no legacy HTTP+SSE transport or insecure fallback.
- Authentication and authorization apply to each protected operation and resource access. Identical agent names in separate user or application contexts do not grant shared access.
- Browser and content-processing components must operate within constrained security and resource boundaries. Retrieved content cannot grant authority or change service configuration.
- Private data, credentials, sessions, cache entries and artifacts must remain isolated. Provider connectivity and disclosure are operator-controlled.
- No hosted AI service, external telemetry service, permanent corpus or centralized identity infrastructure is required for core operation.

Self-hosting does not imply that public web queries or retrieval requests remain within the local network. Operators configure and authorize outbound access according to their deployment policies.

## Development and documentation

The adopted architecture and active decision register define the v0.1 implementation baseline. They are intended to reside at `docs/ARCHITECTURE.md` and `docs/DECISION_REGISTER.md` in this repository. Earlier revisions are historical and do not impose additional implementation requirements.

The baseline defines 141 acceptance criteria. Conformance is established only through executed and recorded tests. At the end of the foundation milestone, of the 120 criteria then adopted, 12 were verified, 58 partly demonstrated and 50 not yet tested; the current counts, after the extraction milestone was demonstrated, are 36 verified, 85 partly demonstrated and 20 not yet tested ([`ACCEPTANCE-STATUS.md`](docs/implementation/ACCEPTANCE-STATUS.md)). No v0.1 conformance is claimed. `scripts/check.sh` runs the test suite and `scripts/gate-evidence.sh` regenerates the gate evidence.

## License

Original Grenslan code is licensed under the [Apache License, Version 2.0](LICENSE).

Third-party components retain their respective licenses. The bundled SearXNG component is licensed under AGPL-3.0-or-later and runs as a separate, confined process through its service interface. The repository contains no third-party binaries: `packaging/searxng/install.sh` fetches SearXNG's pinned source and hash-locked dependencies at install time, and the image recipe installs the browser, Debian's `chromium-headless-shell`, with its Debian packages at pinned versions. The [dependency inventory](docs/implementation/DEPENDENCIES.md) lists every component and the libraries compiled into its wheels, with their licenses.

Grenslan distributes the container image's recipe (`docker/Dockerfile`), not a built image. Whoever publishes an image built from it conveys the bundled components and must offer their source with it: SearXNG, every Python package and Rust crate in its environment, every native library compiled into them, and the browser's Debian packages, several of them GPL or LGPL. SearXNG is AGPL-3.0, and some of those libraries are LGPL (libidn2, libunistring, GNU libiconv). The PDF and image processors use PyMuPDF, which is AGPL-3.0. The optional `layout` extra adds Docling, PyTorch and Tesseract. Their wheels bundle further GPL, LGPL, MPL and other licensed libraries, which `docker/NOTICE.md` lists. The layout models are Apache-2.0 and CDLA-Permissive-2.0 data. The image also carries an unmodified copy of the ClearURLs tracking-parameter rules, which are LGPL-3.0; the dependency inventory records the commit and hash. Their licenses require that anyone who receives the binaries can obtain the corresponding source, and it also lets you audit, modify or rebuild any part. The container itself carries the license texts and notices, and says where this source is. To assemble it, run `packaging/searxng/fetch-sources.sh OUTDIR` and `packaging/debian/fetch-sources.sh OUTDIR`; both verify every file against a pinned SHA-256.

### Data provider notices

When the specialized discovery providers are enabled, their data comes from these services:

- **arXiv:** Thank you to arXiv for use of its open access interoperability. arXiv metadata is CC0; e-prints are not retrieved. Grenslan is not endorsed by arXiv.
- **PubMed (NCBI E-utilities):** NCBI's disclaimer and copyright notice applies: https://www.ncbi.nlm.nih.gov/home/about/policies/. PubMed abstracts and third-party material may be copyrighted.
- **Crossref, OpenAlex and GitHub:**
  - Crossref metadata is essentially free of copyright, but deposited abstracts may not be.
  - OpenAlex records are CC0.
  - Code found through GitHub is licensed by its owners.

While such a provider is serving, `capabilities_get` lists its notice among the `web_search` limitations.

Before distributing a reference image or release, the project will publish applicable third-party license texts, copyright notices, component inventory and required corresponding-source information in both the repository and container. The README will link to those materials as they become available.

---

Copyright 2026 RDF Industries, Inc.
