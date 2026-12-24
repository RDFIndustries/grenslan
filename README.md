# Grenslan

**Open-source, self-hosted research infrastructure for AI agents and applications.**

Discover. Retrieve. Examine. Deliver.

Grenslan is a standalone, multi-user service that gives AI agents, applications and other authorized clients access to search, information retrieval and document processing through secure Model Context Protocol (MCP) and REST interfaces.

It is not a plugin that runs inside an agent. It is a self-hosted service that any MCP or REST client can connect to. An agent that adds it as an MCP server gains tools to search the web, open and read pages, drive a confined browser, and read uploaded or retrieved documents. The agent never touches the network or a parser itself, and Grenslan never needs to know which agent framework or model is calling.

Developed by RDF Industries, Inc., Grenslan takes its name from the Old Norse word for inquiry. It is an independent project, not an extension of any particular agent framework, model or knowledge platform.

## Why a separate service

Reaching the open web is the riskiest thing an agent does. Pages, scripts, PDFs and images are written by strangers. They can carry instructions aimed at the model, exploit a parser, or lead a request to a private address. Grenslan handles that work in one place, built for it, rather than in every agent that needs it:

- **One safety boundary.** Browsers and document parsers run in confined, short-lived workers with no access to credentials or other users' data. Every outbound connection is checked against the operator's network policy, redirects and script requests included. Retrieved content is returned as data and never acts as an instruction.
- **Shared by every client.** Several agents, applications and users can use one deployment. Each gets its own authorization, limits and private results, and none needs its own browser, search setup or PDF toolchain.
- **Replaceable on both sides.** Agents reach it through MCP and REST. Behind it, search engines, browsers and document processors are providers the operator chooses and can swap. Neither side depends on the other's internals.
- **Kept to its job.** Reasoning, planning, memory and long-term storage stay with the consuming application, so Grenslan needs no language model, GPU, vector store or hosted service to do core research.

## Status

Version 0.1 is tagged in this repository as `v0.1`. All 33 tools of the public contract are implemented, and 142 of the 146 acceptance criteria are verified by executed and recorded tests ([`ACCEPTANCE-STATUS.md`](docs/implementation/ACCEPTANCE-STATUS.md)).

- **Validated on one platform:** Docker Engine 29.8.2 on WSL2, Linux x86-64. ARM64 Linux, Docker on Windows and macOS, and rootless Docker are not validated.
- **You build the image.** No package or built image is published.
- **Read the limits first:** [Known limitations](#known-limitations) below and the support limits in the [release notes](RELEASE-NOTES.md).

## Quick start

You need Docker Engine on Linux x86-64. Build the image from the repository root:

```sh
docker build -f docker/Dockerfile -t grenslan:dev .
```

Prepare a configuration directory with `service.yaml` and `providers.yaml`, starting from [`examples/`](examples/), and a certificate. The image can issue a certificate (`grenslan tls new`) and a consumer token:

```sh
# Prints a token for the consumer and the token_sha256 line for the service file.
docker run --rm --network none --entrypoint grenslan grenslan:dev credential new
```

Run it with the confinement the image is validated with:

```sh
docker run -d --name grenslan \
  --read-only --tmpfs /tmp:rw,nosuid,nodev,size=64m \
  --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp=docker/seccomp.json \
  -v /path/to/config:/etc/grenslan:ro \
  -v /path/to/tls:/run/secrets:ro \
  -p 127.0.0.1:8443:8443 \
  grenslan:dev
```

[`docker/README.md`](docker/README.md) explains each option, the deployment profiles, the health check and offline builds. [`SERVICE-CONFIGURATION.md`](docs/implementation/SERVICE-CONFIGURATION.md) covers TLS, credentials, providers and every other setting.

A REST search, trusting the CA that issued the service certificate:

```sh
curl --cacert ca.pem https://grenslan.example:8443/api/v1/tools/web_search \
  -H "Authorization: Bearer $GRENSLAN_TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "graphene thermal conductivity", "max_results": 5}'
```

MCP clients connect to `https://grenslan.example:8443/mcp` with the same bearer token.

The same search with the Python SDK and the consumer CLI that the `grenslan` distribution and the image include ([`docs/implementation/CLIENTS.md`](docs/implementation/CLIENTS.md)):

```python
from grenslan.client import Client

with Client.from_profile(url="https://grenslan.example:8443", token=token, ca_file="ca.pem") as grenslan:
    outcome = grenslan.call("web_search", {"query": "graphene thermal conductivity", "max_results": 5})
```

```sh
GRENSLAN_URL=https://grenslan.example:8443 GRENSLAN_TOKEN_FILE=token GRENSLAN_CA_FILE=ca.pem \
  grenslan call web_search '{"query": "graphene thermal conductivity", "max_results": 5}'
```

The image includes Debian's Chromium headless shell for page rendering and the browser tools; enable a `browser` provider to use them ([`docker/README.md`](docker/README.md#browser)).

### Client requirements

Clients need **Python 3.15 and/or OpenSSL 3.5**. Grenslan accepts only TLS 1.3 with a hybrid post-quantum key exchange (X25519MLKEM768 preferred), on every network including localhost, and older TLS stacks cannot complete the handshake. A client that acts for several users or agents sends their identity in the `Grenslan-User-Id`, `Grenslan-Agent-Id` and `Grenslan-Instance-Id` headers on every call. A single-agent client sends constant values. See the [client integration guide](docs/guides/CLIENT-INTEGRATION.md) and the [example clients](examples/clients/).

## What it provides

Every tool is subject to the caller's permissions and the operator's configuration. `capabilities_get` reports what a deployment serves.

**Search and discovery**

- `web_search` and `image_search`, through bundled SearXNG or an approved external SearXNG instance, plus specialized discovery from arXiv, Crossref, PubMed, OpenAlex and GitHub. `web_search` with `retrieve` acquires pages from its own results.
- Search results keep the available provider attribution and ranking, with transparent relevance-based aggregation where applicable. Relevance is not evidence of factual reliability, and Grenslan does not apply a generalized source-trust or ideological ranking system.

**Retrieval and browsing**

- `web_open`: one URL or a bounded batch over direct HTTP(S), or rendered in a transient confined Chromium session for a caller holding `browser_render`. It has a published rule for when `route: auto` renders, bounded retries and a bounded retrieval cache. Bot-detection challenges are handled by the deployment's policy and refused by default.
- `web_traverse`, which follows a site's content links within its host under depth, page and destination limits.
- The browser session tools `browser_session_create`, `browser_navigate`, `browser_observe`, `browser_interact`, `browser_screenshot` and `browser_session_close`. Actions are typed and act on an observed page. Every data-changing request is refused outside the action that allows it, and user logins are supplied over REST, never through a model. A site that changes data through a plain GET request is not stopped; that is an accepted, documented risk.

**Reading pages**

- `web_read`, `web_find` and `web_links` read, search and list the links of a retrieved page in HTML, XHTML, plain text, Markdown, JSON, XML, CSV and TSV, parsed in a confined worker with no network access.

**Documents and images**

- Uploads over REST, owned by the context that uploaded them.
- `document_open`, `document_inspect`, `document_read`, `document_find` and `document_tables` for the text formats, PDF, DOCX, XLSX and PPTX, `document_render` for PDF pages and regions, and `document_media` for the images in PDF and Office files.
- PDF is read page by page, so long publications are read in bounded windows with continuations. Scanned pages are recognized by Tesseract OCR, and an optional layout provider (Docling's layout and table models) gives reading order, headings and table cells. Uncertain text, such as OCR output, is marked as uncertain.
- `image_open`, `image_inspect`, `image_transform` and `image_ocr` for PNG, JPEG, WebP, TIFF, GIF and SVG: inspection with embedded metadata, crops, resizes, thumbnails, rotations and conversions that keep that metadata, and OCR frame by frame. SVG is drawn by MuPDF, which does not apply stylesheets; answers say when that applies.
- DOCX, XLSX and PPTX are read as stored with python-docx, openpyxl and python-pptx: sections, headers and notes, sheets read one at a time with formulas and their stored values, and slides with their objects. Office files are not rendered; [`docs/guides/OFFICE-RENDERING.md`](docs/guides/OFFICE-RENDERING.md) describes converting them to PDF outside Grenslan.

**Artifacts and evidence**

- `artifact_get` and `artifact_release` for the originals, DOMs, screenshots and downloads the tools retain. Large documents are returned as excerpts, metadata and authorized resource references, so a client can fetch them independently without placing whole binary files in a model's context.
- `citation_get`, which resolves a citation ID, or makes a citation for a locator in text Grenslan already holds. `web_find`, `document_find` and `quotation_verify` give each match a citation when the caller may use `citation_get`. While its artifact is available, a citation resolves with an excerpt. Once the artifact has ended, the citation reports it `expired`, `corrupt` or `unavailable` without one for as long as the artifact is remembered, and after that its ID is no longer found.
- `quotation_verify`, which reports where a quotation occurs in an artifact's stored text, exactly or after whitespace, line-ending and Unicode normalization. It reads every selected page, sheet or frame within the caller's time, reports what it could not read and never answers a mismatch it has not checked. OCR text is uncertain, so a check against it is `inconclusive`.
- `source_verify`, which re-hashes retained bytes against their digest (`integrity`), observes a source again live without the cache (`fresh`) or compares a new observation with an earlier capture by digest, optionally listing the changed blocks (`compare`).
- Results keep source attribution, capture information, content hashes and page, section or region locators, and distinguish observed source content, search snippets and derived representations. None of the evidence tools judges whether content is true or reliable.

**Operations and capabilities**

- `capabilities_get`, and `operation_status`, `operation_results` and `operation_cancel` for work run asynchronously.
- `GET /health` answers without a credential with a status and whether search is served. The image declares a health check that uses it.

**Optional intelligence, off by default**

An operator may configure inference endpoints: Ollama's native API, or an OpenAI-compatible chat API. Grenslan bundles no model, and core research needs no language model or GPU. With an endpoint configured:

- `document_read` with `interpretation` gives a model's summary, interpretation or translation of each page, sheet or passage it reads, right after that unit's original text. `vision` reads rendered PDF pages. `image_inspect` reads an image, or each of its frames.
- `image_ocr` with `allow_model_assisted`, and `document_read` with `allow_model_assisted_ocr`, may have a model read the text instead of Tesseract. Conventional OCR stays the default, and answers whenever the model cannot.
- The caller needs the `intelligence` permission, which only the `advanced` and `full` profiles allow. Each endpoint's disclosure scope says what may be sent to it: text, images, the caller's prompt, and whether it may be outside this host or private network. When interpretation cannot be served, nothing is sent and the deterministic result is answered with the reason.
- Generated output is marked `generated` and attributed to its provider and model. It is kept as its own text artifact and never used as source text. Model-read OCR text is uncertain and has no confidence.

**Interfaces and packaging**

- MCP (Streamable HTTP, revision 2026-07-28) and REST, over HTTPS only, with static application credentials or OAuth access tokens.
- The Python SDK (`grenslan.client`) and the `grenslan` consumer commands, over the public REST interface only.
- The reference image, with connected, restricted, internal-only and offline example profiles, encrypted configuration backup and restore, an upgrade check, and a build that needs no network from a bundle fetched in advance.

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

Grenslan works with QOR, Mnemosyne, Zygos and independently developed clients. None is a prerequisite. The consuming application retains responsibility for reasoning, orchestration, memory, knowledge indexing and long-term evidence retention.

Grenslan is not an autonomous research agent, an agent framework, a permanent research archive, a vector database or an authority that determines what a consumer should believe.

## Reference architecture

Python is the reference implementation language. The reference deployment is a primary Linux Docker container with an internal, separately managed SearXNG process. An operator may instead configure an existing authorized SearXNG instance.

| Area | Reference approach |
|---|---|
| General search | SearXNG |
| Specialized discovery | arXiv, Crossref, PubMed, OpenAlex and GitHub |
| Web retrieval | HTTPX and Playwright-controlled Chromium |
| Content processing | Replaceable, format-specific extraction, rendering and OCR providers |
| Consumer interfaces | Versioned MCP and REST; Python SDK and CLI as authorized clients |
| Execution | Bounded asynchronous I/O and isolated workers |
| Storage | Minimal internal persistence and bounded, expiring artifact cache |

Providers are registered and authorized by the operator, so a deployment can add or replace one without changing the public research contracts ([`EXTENSIONS.md`](docs/implementation/EXTENSIONS.md)). Alternative browsers, processing libraries and inference providers remain subject to compatibility, licensing and security validation.

The image and its seccomp rules are written for Linux x86-64 and ARM64; only x86-64 is validated. Connected, restricted-network, internal-only and offline processing configurations are part of the baseline. Live public search requires connectivity to approved search providers.

## Security and privacy

Security and isolation are foundational requirements, not optional features.

- All consumer-facing MCP, REST and artifact-delivery network interfaces require HTTPS, including same-host and private-network deployments.
- MCP uses Streamable HTTP over HTTPS, with no legacy HTTP+SSE transport and no insecure fallback.
- Authentication and authorization apply to each protected operation and resource access. Identical agent names in separate user or application contexts do not grant shared access.
- Browser and content-processing components run within constrained security and resource boundaries. Retrieved content cannot grant authority or change service configuration.
- Private data, credentials, sessions, cache entries and artifacts are isolated by application and user. Provider connectivity and disclosure are operator-controlled.
- No hosted AI service, external telemetry service, permanent corpus or centralized identity infrastructure is required for core operation.

Self-hosting does not imply that public web queries or retrieval requests remain within the local network. Operators configure and authorize outbound access according to their deployment policies.

To report a vulnerability, see [`SECURITY.md`](SECURITY.md).

## Known limitations

- **Validated host:** v0.1 is validated on one host only: Docker Engine 29.8.2 on WSL2, Linux x86-64. ARM64 Linux, Windows and macOS Docker, and rootless Docker are not validated in v0.1; their validation belongs to a later version. The seccomp rules are written for x86-64 and arm64.
- **Ubuntu 23.10 and later:** bundled SearXNG and browser workers are expected to be unavailable there, because of the AppArmor restriction on unprivileged user namespaces. They fail closed rather than running unconfined. The AppArmor profile in `docker/` has never been loaded on an AppArmor host. An external SearXNG instance is not affected.
- **Live search engines:** the example profiles search Bing, Yahoo and Google through the bundled SearXNG. An engine may refuse a host that searches often, and Google does so intermittently. Grenslan reports each engine's refusal and never works around it.
- **Alternative browsers:** images built with an alternative browser for evaluation are local only and must not be published (`docker/README.md`, "Alternative browsers").
- **Browser identity:** a browser profile presents the engine as a desktop Chrome of its own version on Linux unless the operator sets `identity: engine`, with ordinary fonts, a desktop screen and at most eight processors reported. Pages are drawn in software and the engine is a headless build without a desktop browser's plugins; a site that measures those can tell. The release image carries no alternative browser.
- **Render readiness:** a page whose content arrives after the chosen readiness point is answered `partial` with `complete: false`, never as complete.
- **Formats:** text formats, PDF and images are processed. Office documents are read as stored and never rendered. PDF layout analysis needs the image's optional `layout` extra and a worker memory limit of about 3 GiB. On a CPU it takes about 5 seconds a page.
- **Retry holds:** an origin held by a Retry-After is held in the service process's memory only, and a restart forgets it.
- **Admission fairness:** limits apply per application, so users of one busy application can delay each other's work. Heavy work is bounded at admission; there is no end-to-end load test yet. [`EXECUTION-DESIGN.md`](docs/implementation/EXECUTION-DESIGN.md) gives sizing guidance (E1).
- **Optional intelligence:** endpoints are called directly over HTTP or HTTPS, without a vendor SDK. The live check covered one local Ollama model (`qwen3.5:9b`). A model's answer may be wrong or incomplete, and Grenslan never checks it.
- **Sample values:** the limits in the sample configuration are illustrative, not measured recommendations.

## Documentation

| To | Read |
|---|---|
| Build and run the image | [`docker/README.md`](docker/README.md) |
| Configure the service and its providers | [`SERVICE-CONFIGURATION.md`](docs/implementation/SERVICE-CONFIGURATION.md), [`examples/`](examples/) |
| Write a client | [Client integration guide](docs/guides/CLIENT-INTEGRATION.md), [`CLIENTS.md`](docs/implementation/CLIENTS.md), [example clients](examples/clients/) |
| Look up a tool or a wire schema | [`TOOL_CONTRACT.md`](docs/contracts/TOOL_CONTRACT.md), [`TOOL_SCHEMAS.json`](docs/contracts/TOOL_SCHEMAS.json) |
| Add or replace a provider | [`PROVIDER_CONTRACT.md`](docs/contracts/PROVIDER_CONTRACT.md), [`PROVIDER-REGISTRATION.md`](docs/implementation/PROVIDER-REGISTRATION.md), [`EXTENSIONS.md`](docs/implementation/EXTENSIONS.md) |
| Understand the design and its decisions | [`ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`DECISION_REGISTER.md`](docs/DECISION_REGISTER.md) |
| See what was tested and how | [`ACCEPTANCE-STATUS.md`](docs/implementation/ACCEPTANCE-STATUS.md), the `*-VALIDATION.md` records and gate reports under [`docs/implementation/`](docs/implementation/) |
| Work on the code | [`CONTRIBUTING.md`](CONTRIBUTING.md), [`DEVELOPMENT.md`](docs/implementation/DEVELOPMENT.md) |

The adopted architecture is **Revision 41**, with Tool Contract revision 26 and Provider Contract revision 27. `docs/ARCHITECTURE.md` and `docs/DECISION_REGISTER.md` define the v0.1 baseline; earlier revisions are historical and impose no requirement.

The baseline defines 146 acceptance criteria. Conformance is established only through executed and recorded tests. The current counts are 142 verified, 1 partly demonstrated and 3 not yet tested ([`ACCEPTANCE-STATUS.md`](docs/implementation/ACCEPTANCE-STATUS.md)). Conformance is claimed only for what was executed on the validated platform. `scripts/check.sh` runs the test suite and `scripts/gate-evidence.sh` regenerates the gate evidence.

[`docs/implementation/README.md`](docs/implementation/README.md) explains how to read the development records: the milestone documents under `docs/prp/`, the validation records and the gate reports. They mention development documents and commits that are not part of this repository.

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md). Questions and bug reports go to the repository's issue tracker; vulnerabilities go through [`SECURITY.md`](SECURITY.md).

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

### Notices, inventory and source

- In the repository: the [license](LICENSE), the [image notices](docker/NOTICE.md), the [dependency inventory](docs/implementation/DEPENDENCIES.md) with each component's version, license and integrity pin, the [release notes](RELEASE-NOTES.md), and the tools that assemble the corresponding source, [packaging/searxng/fetch-sources.sh](packaging/searxng/fetch-sources.sh) and [packaging/debian/fetch-sources.sh](packaging/debian/fetch-sources.sh).
- In a built image, `/usr/share/doc/grenslan/`: `LICENSE`, `NOTICE.md`, `INVENTORY.md` (every Python package, Debian package and model file the image holds, with its version, license and, for models, revision and SHA-256), the license files of every Python package and compiled-in library, and SearXNG's license. SearXNG's complete source is in `/opt/grenslan/searxng/src`, and each Debian package's notices are in `/usr/share/doc/PACKAGE/copyright`. `docker/notices-test.sh` checks all of this against what the image holds.

---

Copyright 2026 RDF Industries, Inc.
