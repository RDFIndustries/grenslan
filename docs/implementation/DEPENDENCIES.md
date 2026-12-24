# Grenslan dependency inventory

Generated from the installed metadata of a `uv sync --locked` environment, first on 2026-11-26 at the commit that introduced `uv.lock`, and updated when a dependency changes. Last regenerated 2026-12-03 on Python 3.15.2, Linux x86_64; every version and declared license was unchanged from the Python 3.12.3 environment. On 2026-12-15 the structured extraction dependencies were added (Trafilatura and its tree, lxml, defusedxml, markdown-it-py; see below), and on 2026-12-16 the document processing dependencies (PyMuPDF, Pillow, openpyxl, python-docx, python-pptx). Licenses are as declared in each package's metadata (`License-Expression`, else trove classifiers). Declared metadata is a starting point for license review, not a substitute for it.

Runtime packages are those `uv export --no-dev` includes. Dev packages are needed only for linting, type checking and tests and are not distributed with the service.

| Package | Version | Declared license | Scope | Direct or transitive |
|---|---|---|---|---|
| annotated-types | 0.8.0 | MIT | runtime | transitive |
| anyio | 4.16.0 | MIT | runtime | direct |
| arrow | 1.4.0 | Apache Software License | runtime | transitive |
| ast-serialize | 0.13.1 | MIT | dev | transitive |
| attrs | 26.1.0 | MIT | runtime | transitive |
| certifi | 2026.11.20 | Mozilla Public License 2.0 (MPL 2.0) | runtime | transitive |
| cffi | 2.1.1 | MIT-0 | runtime | transitive |
| charset-normalizer | 3.5.3 | MIT | runtime | transitive |
| click | 8.5.1 | BSD-3-Clause | runtime | transitive |
| courlan | 1.5.0 | Apache-2.0 | runtime | transitive |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | runtime | direct |
| dateparser | 1.5.1 | BSD-3-Clause | runtime | transitive |
| defusedxml | 0.7.1 | Python Software Foundation License | runtime | direct |
| dnspython | 2.9.2 | ISC | runtime | direct |
| et-xmlfile | 2.0.0 | MIT | runtime | transitive |
| fqdn | 1.6.0 | MPL-2.0 | runtime | transitive |
| h11 | 0.16.0 | MIT License | runtime | transitive |
| htmldate | 1.11.0 | Apache-2.0 | runtime | transitive |
| httpcore2 | 2.16.2 | BSD-3-Clause | runtime | direct |
| httpx2 | 2.16.2 | BSD-3-Clause | runtime | direct |
| idna | 3.20 | BSD-3-Clause | runtime | direct |
| iniconfig | 2.3.1 | MIT | dev | transitive |
| isoduration | 20.11.0 | ISC License (ISCL) | runtime | transitive |
| jsonpointer | 3.12 | BSD-3-Clause | runtime | transitive |
| jsonschema | 4.26.0 | MIT | runtime | direct |
| jsonschema-specifications | 2025.9.1 | MIT | runtime | transitive |
| lark | 1.3.1 | MIT License | runtime | transitive |
| librt | 0.17.0 | MIT | dev | transitive |
| lxml | 6.1.3 | BSD-3-Clause | runtime | direct |
| markdown-it-py | 4.3.0 | MIT License | runtime | direct |
| mcp | 2.3.0 | MIT License | runtime | direct |
| mcp-types | 2.3.0 | MIT License | runtime | direct |
| mdurl | 0.1.2 | MIT License | runtime | transitive |
| mypy | 2.4.1 | MIT | dev | direct |
| mypy-extensions | 1.2.0 | MIT | dev | transitive |
| openpyxl | 3.1.5 | MIT | runtime | direct |
| opentelemetry-api | 1.45.2 | Apache-2.0 | runtime | transitive |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | dev | transitive |
| pathspec | 1.1.1 | Mozilla Public License 2.0 (MPL 2.0) | dev | transitive |
| pillow | 13.0.0 | MIT-CMU | runtime | direct |
| pluggy | 1.7.0 | MIT License | dev | transitive |
| pycparser | 3.12 | BSD-3-Clause | runtime | transitive |
| pydantic | 2.14.4 | MIT | runtime | transitive |
| pydantic-core | 2.50.5 | MIT | runtime | transitive |
| pygments | 2.21.0 | BSD-2-Clause | dev | transitive |
| pyjwt | 2.15.1 | MIT | runtime | direct |
| pymupdf | 1.28.2 | AGPL-3.0 (or Artifex commercial) | runtime | direct |
| pytest | 9.2.0 | MIT | dev | direct |
| pytest-asyncio | 1.5.0 | Apache-2.0 | dev | direct |
| python-dateutil | 4.0.0 | BSD-3-Clause | runtime | transitive |
| python-docx | 1.2.0 | MIT | runtime | direct |
| python-multipart | 0.0.34 | Apache-2.0 | runtime | transitive |
| python-pptx | 1.0.2 | MIT | runtime | direct |
| pytz | 2026.6 | MIT License | runtime | transitive |
| pyyaml | 6.0.4 | MIT | runtime | direct |
| referencing | 0.37.0 | MIT | runtime | transitive |
| regex | 2026.12.10 | Apache-2.0 AND CNRI-Python | runtime | transitive |
| rfc3339-validator | 0.1.4 | MIT License | runtime | transitive |
| rfc3986-validator | 0.1.1 | MIT License | runtime | transitive |
| rfc3987-syntax | 1.1.0 | MIT | runtime | transitive |
| rpds-py | 2026.9.1 | MIT | runtime | transitive |
| ruff | 0.17.6 | MIT | dev | direct |
| six | 1.17.0 | MIT License | runtime | transitive |
| sse-starlette | 3.7.1 | BSD-3-Clause | runtime | transitive |
| starlette | 1.10.0 | BSD-3-Clause | runtime | direct |
| trafilatura | 2.4.0 | Apache-2.0 | runtime | direct |
| truststore | 0.10.5 | MIT | runtime | transitive |
| types-jsonschema | 4.26.0.20261006 | Apache-2.0 | dev | direct |
| types-pyyaml | 6.0.12.20261122 | Apache-2.0 | dev | direct |
| typing-extensions | 4.16.0 | PSF-2.0 | runtime | transitive |
| typing-inspection | 0.4.5 | MIT | runtime | transitive |
| tzdata | 2026.6 | Apache-2.0 | runtime | transitive |
| tzlocal | 5.4.5 | MIT | runtime | transitive |
| uri-template | 1.3.0 | MIT License | runtime | transitive |
| urllib3 | 2.8.1 | MIT | runtime | transitive |
| uvicorn | 0.54.0 | BSD-3-Clause | runtime | direct |
| webcolors | 25.10.0 | BSD License | runtime | transitive |
| xlsxwriter | 3.3.6 | BSD-2-Clause | runtime | transitive |

## License review notes

- No GPL or LGPL licensed package is present. PyMuPDF is AGPL-3.0 (see the document processing note below). The ClearURLs rules data (LGPL-3.0, below) is bundled as a data file, not a package. `jsonschema` is installed with the `format-nongpl` extra because the `format` extra depends on `rfc3987`, which is GPL-3.0-or-later.
- `fqdn` (runtime, via `jsonschema[format-nongpl]`) and `pathspec` (dev only, via `mypy`) are MPL-2.0, a file-level copyleft license. Distributing unmodified MPL-2.0 files alongside Apache-2.0 code is permitted; modified MPL-2.0 files must remain available under MPL-2.0. Neither file is modified.
- `cryptography` is dual-licensed Apache-2.0 OR BSD-3-Clause, and `packaging` Apache-2.0 OR BSD-2-Clause.
- `typing_extensions` is PSF-2.0.
- `cryptography` is a direct runtime dependency: `grenslan tls new` uses it to issue a private CA and server certificate, and tests use it for throwaway TLS material. It was already locked at the same version through `mcp` and `pyjwt[crypto]`, so no package was added.
- `httpx2` is a direct runtime dependency for the Python SDK (`grenslan.client`, docs/implementation/CLIENTS.md), at the version the MCP SDK already brought in, and a dev dependency for the tests' HTTPS and MCP clients. It adds no package to the lock or the image.
- `pyyaml` (added for the operator configuration loader, PC-059) has no dependencies and ships CPython 3.15 manylinux wheels for x86_64 and aarch64. Only its safe loader is used, behind `grenslan.config.yaml_loader`, which additionally rejects duplicate keys, every explicit tag, anchors, aliases and merge keys.
- `pyjwt` (with its `crypto` extra, which uses `cryptography`) is a direct dependency for validating OAuth access tokens. It was already locked at the same version through `mcp`, so no package was added. Only the RS256 and ES256 verification paths are used, with keys supplied as configuration; PyJWT's key-set fetching client is not used.
- SearXNG (AGPL-3.0) is not a Python dependency of this package. Its distribution and corresponding-source obligations are tracked separately in the validation record.
- Structured extraction (PRP-003, 2026-12-15): `trafilatura` 2.4.0 (Apache-2.0) is the reference HTML extractor (AD-382, PC-054); its tree adds `courlan` and `htmldate` (Apache-2.0), `dateparser` (BSD-3-Clause), `regex` (Apache-2.0 AND CNRI-Python), `pytz`, `tzlocal`, `urllib3` and `charset-normalizer` (MIT) and `certifi` (MPL-2.0, unmodified CA bundle). `lxml` is pinned to 6.1.3, the version bundled SearXNG already uses, so its compiled libraries' notices and source are the ones already verified. `defusedxml` (PSF) restricts XML parsing and `markdown-it-py` with `mdurl` (MIT) reads Markdown structure. These packages run only inside the confined parser worker on captured bytes; Trafilatura is never given a URL, so its `urllib3` and `certifi` dependencies make no connection.
- Document processing (PRP-004, 2026-12-16): `pymupdf` 1.28.2 is AGPL-3.0 or Artifex's commercial license. The maintainer ruled on 2026-12-16 that AGPL processors are not excluded because Grenslan supplies no pre-built image: users build it, and whoever distributes a built image carries AGPL-3.0's obligations for MuPDF, including corresponding source (`https://mupdf.com/downloads/archive/mupdf-1.28.2-source.tar.gz`). Grenslan's own source is public, which meets AGPL §13 for Grenslan's code in a modified network deployment. `pillow` 13.0.0 (MIT-CMU) inspects and transforms images; `openpyxl` (MIT, with `et-xmlfile`), `python-docx` and `python-pptx` (MIT, `python-pptx` adds `xlsxwriter`, BSD-2-Clause) read Office files. All of them run only inside the confined parser worker.
- PDF layout and OCR (PRP-004, 2026-12-16): the optional extra `layout` adds `docling-slim` 2.159.1 (MIT) with only the parts a PDF conversion with layout analysis and TableFormer needs (`convert-core`, `format-pdf-docling`, `models-local`); Docling's full install would add OCR engines, format readers and tools Grenslan never runs. It brings `docling-core`, `docling-parse` 7.29.1 and `docling-ibm-models` 4.0.6 (MIT), `transformers`, `huggingface-hub`, `tokenizers`, `safetensors` and `accelerate` (Apache-2.0), and `torch` 2.16.0 with `torchvision` 0.29.1 (BSD-3-Clause), CPU builds from PyTorch's index (`https://download.pytorch.org/whl/cpu`), declared as an explicit uv index for those two packages only. `torchvision` is pinned directly: its PyPI build for 0.29.2 is pure Python and fails against the CPU `torch` with `operator torchvision::nms does not exist`. `opencv-python-headless` 5.1.0.95 (Apache-2.0) is pinned directly because TableFormer imports `cv2`. `tesserocr` 2.13.0 (MIT) runs Tesseract in process; its manylinux wheel bundles libtesseract 5.5.4 and Leptonica, so no Tesseract development package or compiler is needed to build the image. The image installs the extra; a plain `pip install grenslan` does not.
- Layout models: the layout worker loads Docling's default models, fetched at image build time by `scripts/fetch_layout_models.py` from the commits `src/grenslan/extraction/layout_models.json` pins, each file checked against its SHA-256 and size; nothing is downloaded at run time (`HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` are set in the image). Heron, the layout model (`docling-project/docling-layout-heron` at `8f39ad3c0b4c58e9c2d2c84a38465abf757272d8`, 172 MB), is Apache-2.0; TableFormer's accurate model (`docling-project/docling-models` at `fc0f2d45e2218ea24bce5045f58a389aed16dc23`, 213 MB) is CDLA-Permissive-2.0, whose only condition on sharing the data is to make the agreement's text or a URI for it available (`docker/NOTICE.md` does). Model weights are licensed separately from Docling's code, and these two licenses were read from each repository's model card at the pinned commit.
- Tesseract's English and script-detection data (`tesseract-ocr-eng` and `tesseract-ocr-osd`, Debian `1:4.1.0-2`, from source package `tesseract-lang`, Apache-2.0) are installed from Debian with the browser's packages, pinned in `packaging/debian/packages.lock` and `sources.lock`. The build argument `TESSERACT_LANGUAGES` adds other languages at the same version; the build checks that only those packages were added and that each has its copyright file. The Tesseract program itself is not installed: the engine is the library inside the `tesserocr` wheel.
- Fonts for the browser (2026-12-24), installed from Debian with the browser's packages and pinned in the same locks: `fonts-liberation` `1:2.1.5-3` (Liberation Sans, Serif and Mono, with the metrics of Arial, Times New Roman and Courier New; SIL OFL 1.1), `fonts-noto-core` and its dependency `fonts-noto-mono` `20201225-2` (source package `fonts-noto`; SIL OFL 1.1), `fonts-noto-color-emoji` `2.051-0+deb13u1` (SIL OFL 1.1; its build tools Apache-2.0) and `fonts-noto-cjk` `1:20240730+repack1-1` (SIL OFL 1.1). The base image's fontconfig maps the common family names to them. They are what pages are drawn with in screenshots and rendered captures. The build argument `BROWSER_CJK_FONTS=0` leaves out `fonts-noto-cjk`, about 90 MB; the build then drops that package from the list it checks against.
- Not yet reviewed: license texts and notice files that must ship in the container, and security advisories for each pinned version.

## Compiled code in Grenslan's environment

Identified on 2026-11-27 from the runtime environment `uv export --no-dev` installs, using the same methods as for SearXNG below. The development tools, such as ruff and mypy, are not part of the runtime or the image.

| Wheel | Compiled into it | Licenses |
|---|---|---|
| cryptography 50.0.2 | OpenSSL 4.0.3, recorded with its hash in the wheel's `sbom.json`; 39 Rust crates in its CycloneDX SBOM | Apache-2.0 (OpenSSL); crates MIT and/or Apache-2.0 |
| pydantic-core 2.50.5 | 101 Rust crates, from its SBOM | Permissive (MIT, Apache-2.0, BSD, Unicode-3.0 and similar) |
| rpds-py 2026.9.1 | 17 Rust crates, from its SBOM | Permissive |
| pyyaml 6.0.4 | libyaml 0.2.6, built from its git tag by pyyaml's release workflow | MIT |
| cffi 2.1.1 | libffi 3.4.6 | MIT |
| lxml 6.1.3 | libxml2 2.14.6, libxslt 1.1.43, zlib 1.3.2, GNU libiconv 1.18 (the same wheel as bundled SearXNG's) | MIT (libxml2, libxslt), Zlib, LGPL-2.1-or-later (libiconv) |
| pillow 13.0.0 | From its CycloneDX SBOM and `pillow.libs`: FreeType 2.14.3, HarfBuzz 14.5.0, libjpeg-turbo 3.2.0, libpng 1.6.58, libtiff 4.7.2, libwebp 1.6.0 (with sharpyuv), libavif 1.4.2, Little CMS 2.19.1, OpenJPEG 2.5.4, xz (liblzma) 5.8.4, zstd 1.5.7, Brotli 1.2.0, libxcb 1.17.0, libXau 1.0.9, zlib-ng 2.3.3; notices from the Pillow 13.0.0 source's `wheels/dependency_licenses` | FTL, MIT, BSD, IJG, libtiff, X11, Zlib |
| pymupdf 1.28.2 | MuPDF 1.28.2 with its third-party code: FreeType, HarfBuzz, libjpeg (IJG), OpenJPEG, jbig2dec, Little CMS (lcms2mt), zlib, Brotli, gumbo-parser, extract, MuJS, cmark-gfm, Tesseract, Leptonica, zint and zxing-cpp (not curl or freeglut); notices from the MuPDF 1.28.2 source archive | AGPL-3.0 (MuPDF, extract, jbig2dec), Apache-2.0 (Tesseract, zxing-cpp, gumbo-parser), ISC (MuJS), BSD (Leptonica, zint, cmark-gfm, OpenJPEG), MIT (HarfBuzz, Little CMS, Brotli), FTL, IJG, Zlib |

The `layout` extra the image installs (Docling's PDF layout and table models, and Tesseract for regions with no text of their own) adds these, identified on 2026-12-17 from the x86_64 wheels; `packaging/notices/native.lock` records each archive and the wheel it is compiled into. The aarch64 wheels have not been reviewed in the same detail. The maintainer accepted these licenses for the image on 2026-12-17, for x86_64 and aarch64 alike.

| Wheel | Compiled into it | Licenses |
|---|---|---|
| torch 2.16.0+cpu | Intel MKL (static, from `mkl_include` 2026.2.0), the GCC runtime (libgomp, libgfortran, libquadmath) | BSD-3-Clause (PyTorch), Intel Simplified Software License (MKL), GPL-3.0 with the GCC Runtime Library Exception, LGPL-2.1 (libquadmath) |
| torchvision 0.29.1+cpu | libjpeg-turbo 3.2.0, libpng 1.6.58, libwebp 1.6.0, zlib | BSD-3-Clause, IJG, libpng, BSD (libwebp, with its patent grant), Zlib |
| opencv-python-headless 5.1.0.95 | FFmpeg, OpenBLAS 0.3.15, libaom 3.15.3, Intel IPP, the GCC runtime; its `LICENSE-3RD-PARTY.txt` lists them | Apache-2.0 (OpenCV), LGPL-2.1-or-later (FFmpeg), BSD-3-Clause (OpenBLAS), BSD-2-Clause with the AOM patent license (libaom), Intel Simplified Software License (IPP) |
| tesserocr 2.13.0 | Tesseract 5.5.4, Leptonica 1.87.0, libtiff 4.0.9, libjpeg-turbo 1.5.3, libpng 1.6.34, libwebp 1.0.0, JBIG-KIT 2.1 | Apache-2.0, BSD-2-Clause, libtiff, IJG, libpng, BSD, GPL-2.0-or-later (JBIG-KIT) |
| docling-parse 7.29.1 | PDFium (a Chromium mirror commit), qpdf 12.4.2, FreeType 2.14.3, Little CMS 2.19.1, OpenJPEG, libjpeg-turbo 3.1.1, Blend2D, AsmJit, loguru, nlohmann/json 3.12.0, utfcpp 4.0.6, pybind11 3.1.0 | BSD-3-Clause and Apache-2.0 (PDFium, qpdf), FTL (FreeType), MIT, Zlib, BSD, Unlicense (loguru), BSL-1.0 (utfcpp) |
| rtree 1.4.1 | libspatialindex 2.1.0 | MIT |
| numpy 2.5.5, scipy 1.18.1, pandas 3.1.2 | OpenBLAS and the GCC runtime (numpy, scipy); their own `LICENSE.txt` lists what they bundle | BSD-3-Clause, GPL-3.0 with the GCC Runtime Library Exception, LGPL-2.1 (libquadmath in scipy) |
| tokenizers 0.23.3 and other Rust wheels | Rust crates, listed in `packaging/notices/crates.txt` | Permissive, and MPL-2.0 for the `colored` and `option-ext` crates |

JBIG-KIT is the only GPL code compiled into the layout extra; it is in `tesserocr`'s wheel as a library Leptonica links. FFmpeg (in OpenCV) and libquadmath are LGPL. Their obligations are met as for the other GPL and LGPL components: the image carries their license texts (`docker/NOTICE.md`), and whoever distributes a built image offers its corresponding source. The PDFium commit in docling-parse is recorded as the nearest mirror commit, and pybind11's version is inferred from its headers; neither carries terms beyond the licenses listed. latex2mathml's data includes LPPL-1.3 files, and the MKL and IPP code is under Intel's Simplified Software License, which permits redistribution in this form.

regex and charset-normalizer contain only their own compiled code. Without the `layout` extra, GNU libiconv, statically linked into lxml, is the only LGPL code compiled into Grenslan's environment; its obligations are the same as for SearXNG's copy of the same wheel ("Distribution obligations" below).

## Browser (Playwright and Debian's Chromium)

The release image recipe (`docker/Dockerfile`) installs Playwright as a base dependency and Debian's `chromium` from Debian trixie's security archive, at version `156.0.8078.159-1~deb13u1`, with the Debian packages it needs (gap G11, decided by the maintainer on 2026-12-14; RETRIEVAL-VALIDATION §39). On 2026-12-20 Debian's security update replaced the earlier pin, `156.0.8078.149-1~deb13u1`, and the browser moved to `156.0.8078.159-1~deb13u1`, the same major version; only `chromium-headless-shell`, the browser then installed, and `chromium-common` changed in the lock (INTEGRATION-VALIDATION §6). On 2026-12-24 the maintainer replaced the headless shell with the full browser, the `chromium` package of the same version, run headless: a page then finds the plugins, PDF viewer and `window.chrome` of a desktop browser, which the shell lacks. It runs in the worker's confinement under the same seccomp profile; it brings 65 further Debian packages and uses about twice the memory per session; and its component updater, which the shell does not have, is pointed at an address where nothing answers, so that it asks no update service for anything. The browser worker launches `/usr/lib/chromium/chromium` by path, and the provider registry refuses to register the browser unless the file's SHA-256 is the one the browser manifest (`src/grenslan/browser/browser.manifest.json`) pins. Playwright downloads no browser: `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` is set and its browsers directory is empty and read-only. Chrome for Testing and Playwright's FFmpeg build are not used.

| Package | Version | Declared license | Role |
|---|---|---|---|
| playwright | 1.65.2 | Apache-2.0 | direct; its wheel bundles the Node.js 26.13.1 runtime and Playwright's JavaScript driver |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | transitive, via playwright; compiled C extension |
| chromium (Debian) | 156.0.8078.159-1~deb13u1 | BSD-3-Clause and the licenses its copyright file lists | the browser the worker launches |
| 173 further Debian packages | `packaging/debian/packages.lock` | each in `/usr/share/doc/<package>/copyright` | Chromium's runtime libraries, the fonts, `libatomic1` (for Node.js) and `libnss3-tools` (`certutil`, for the worker's trust store) |

Playwright 1.65.2 depends only on greenlet; `pyee` is not required by this version and is not in `uv.lock`.

Debian's Chromium plays H.264 and AAC through its FFmpeg. The maintainer accepted the codec patent exposure that comes with it (2026-12-14).

**Pinning.** `packaging/debian/packages.lock` lists every package the browser stage adds to the base image, at its exact version, with its source package. The build records the installed packages before the install and runs `packaging/debian/check-packages.sh` after it, which fails, naming each one, when a package was added or changed that the lock does not list at that version, when a locked package is missing, or when an added package has no copyright file. The build then checks the executable's SHA-256 against the manifest. Debian replaces a security archive's packages when it publishes an update, so a rebuild fails once Debian supersedes the pinned version or any of its dependencies. Updating the browser is then a deliberate change: the version in `docker/Dockerfile`, the hash in the manifest, and the two locks regenerated with `packaging/debian/lock.py` (its docstring gives the commands).

**Notices.** The Debian packages carry their own copyright files. `packaging/notices/notices.py` counts a wheel as compiled when it installs a `.so` or any ELF file, which catches Playwright's Node.js binary; `native.lock` records Node.js's source archive, whose `LICENSE` covers the libraries compiled into Node.js, and `copy-python` copies the license and notice files Playwright bundles in its driver as well as those in its `dist-info`.

**Advisories.** On 2026-11-30, `playwright` 1.65.2 and `greenlet` 3.5.6 were queried against OSV (`https://api.osv.dev/v1/query`, ecosystem PyPI): no vulnerabilities. The Debian packages are security-supported by Debian; the pinned version is the security archive's current one on 2026-12-14.

The local browser test image (`docker/Dockerfile.browser-test`) is built on the release image and adds Debian `iproute2` for the network-namespace tests. Two of its build arguments, off by default, add Clearcote's open build and Brave Origin for evaluation (RETRIEVAL-VALIDATION §37). That image is never published.

Alternative browsers are not dependencies. An operator may install one and select it with `adapter_settings` (SERVICE-CONFIGURATION §7c-1a); Grenslan neither downloads, bundles nor redistributes it. Clearcote's open build 151.0.7922.108 is BSD-3-Clause and Brave Origin 1.101.63 is MPL-2.0, free on Linux under Brave's terms; RETRIEVAL-VALIDATION §37.3 records their licenses for the R-G23 tests (`docker/README.md`). Their evaluation is RETRIEVAL-VALIDATION §37 and §38.

## Container security profiles

Two files in `docker/` are copied unchanged from Docker's profiles (github.com/moby/profiles, Apache-2.0, Copyright The Moby Authors) and used to generate Grenslan's own profiles. Operators pass the generated profiles to `docker run`; neither is installed in the image.

| File | Source | Generates |
|---|---|---|
| `seccomp-docker-default.json` | `seccomp/v0.2.3`, as vendored in Docker Engine 29.8.2 | `seccomp.json` (`seccomp.py`) |
| `apparmor-template.go` | `apparmor/template.go` at `apparmor/v0.2.2`, SHA-256 `cce1c730656ad73cb04b19bf25caa2351732a00e04a06eeaf3010105e1ba6a57` | `grenslan.apparmor` (`apparmor.py`) |

`apparmor_parser` was used only to compile-check `grenslan.apparmor`, in a throwaway `debian:trixie` container (RETRIEVAL-VALIDATION §7.8). It is not a dependency of Grenslan or of its image.

## Bundled data: ClearURLs rules

Decided by the maintainer on 2026-11-28 (SEARXNG-EGRESS.md T1): Grenslan ships a pinned, unmodified copy of the ClearURLs rules database and uses it to remove tracking parameters from search result URLs.

| Item | Value |
|---|---|
| Source | https://github.com/ClearURLs/Rules (mirror of https://gitlab.com/anti-tracking/ClearURLs/rules) |
| Commit | `7c30a16c37c13526bd43eead3135459e79975585` (2026-11-21) |
| File | `data.min.json`, 106 385 bytes |
| SHA-256 | `6778b151d3cc9f9e08a05b333f7268df835d0419d40ce7e6c3ad166ac507165d` |
| License | LGPL-3.0, the license of the whole repository; no separate data license is stated |
| Location | `src/grenslan/search/clearurls/`, installed with the package |

The directory holds `data.min.json`, `SOURCE.json` (the record above, which the service checks the file against at startup), `NOTICE.txt`, `LICENSE` (the LGPL-3.0 text from that commit) and `COPYING` (the GPL-3.0 text from https://www.gnu.org/licenses/gpl-3.0.txt, which the LGPL-3.0 supplements).

- The file is distributed exactly as published, so it is its own corresponding source; Grenslan reads it as data and does not link it.
- The release source set includes it like the other LGPL components, and the same commit is available upstream.
- An operator may replace it with `tracker_rules_file`. A copy fetched by `grenslan tracker-rules update` is the operator's own and not part of the image.
- To move the pin: replace `data.min.json` and `LICENSE` from the new commit, update `SOURCE.json`, and run the tests, which check the digest, the license files and the rule count.

### How notices are kept

`packaging/notices/` holds the notices for all compiled code in both environments:
- `native.lock`: each native library, the source archive its license files come from (by hash), and the exact wheel versions that embed it. It also lists the compiled wheels that contain only their own code (markupsafe, msgspec, setproctitle).
- `native/`: those license files, extracted from the verified archives.
- `crates.txt`: the license files of every Rust crate in the installed wheels' SBOMs (274 crates across granian, cryptography, pydantic-core and rpds-py), with texts that repeat referenced instead of duplicated.
  - Each crate download is verified against the SBOM's hash where it has one. Otherwise it is verified against the `Cargo.lock` in the wheel's PyPI source distribution, itself verified against PyPI's hash.
  - The SBOMs list every platform's dependencies, so a few crates are never compiled on Linux. Two of those (`r-efi`, `wit-bindgen-rt`) ship no license file; their declared license is recorded instead.
- `notices.py`:
  - `collect` regenerates the notices. A second run produces identical output.
  - `check` runs during the image build. It fails unless every installed wheel with compiled code is accounted for at its exact version, every SBOM crate has a notice, no entry is stale, and every installed package has license files.
  - `copy-python` copies each package's own license files into the image.

The image installs all of this under `/usr/share/doc/grenslan/`, described by `docker/NOTICE.md`.

## Bundled SearXNG (separate environment)

SearXNG is a separately managed component (AD-423). It is not a Grenslan dependency, and nothing in Grenslan imports it. `packaging/searxng/install.sh` installs its complete source at the pinned commit (`packaging/searxng/SOURCE`) and its own virtual environment from `packaging/searxng/requirements.lock`. The lock is hash-verified, Linux-only, and identical for x86_64 and aarch64, and every version equals the official image of the same commit. Grenslan runs SearXNG only as a confined child process, through its HTTP interface on a Unix socket.

SearXNG itself: version `2026.12.1+21ec6283b`, commit `21ec6283bd8708c3a8c732a6e3d2bcc232957bba`, license AGPL-3.0-or-later. The installed tree keeps the full source, including `LICENSE`, as the corresponding source for the bundled build (S6).

Its environment, from installed metadata on 2026-12-03 (Python 3.15.2, Linux x86_64). Every version equals the official image `searxng/searxng@sha256:d33fb80abb0cfc1fcb131d2d6eb85f9de0db11c6b0c37b173f2131611cc5566e`, which runs the same commit on Python 3.14.8. SearXNG's own CI (`local/searxng/src/.github/workflows/integration.yml`) runs its tests on a matrix of Python 3.11, 3.12, 3.13 and 3.14, and its `setup.py` declares `python_requires=">=3.10"` with classifiers up to 3.13; on 3.15 it is verified only by Grenslan's own SearXNG tests and gates.

| Package | Version | Declared license |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| babel | 2.18.0 | BSD-3-Clause |
| blinker | 1.9.0 | MIT License |
| certifi | 2026.11.20 | MPL-2.0 |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| curl_cffi | 0.17.0 | MIT |
| flask | 3.1.3 | BSD-3-Clause |
| flask-babel | 4.0.0 | BSD-3-Clause |
| granian | 2.8.9 | BSD-3-Clause |
| isodate | 0.7.2 | BSD License |
| itsdangerous | 2.2.0 | BSD License |
| jinja2 | 3.1.6 | BSD License |
| lxml | 6.1.3 | BSD-3-Clause |
| markdown-it-py | 4.3.0 | MIT License |
| markupsafe | 3.0.4 | BSD-3-Clause |
| mdurl | 0.1.2 | MIT License |
| msgspec | 0.22.0 | BSD-3-Clause |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| pygments | 2.21.0 | BSD-2-Clause |
| python-dateutil | 3.0.0 | Dual License |
| pytz | 2026.6 | MIT |
| pyyaml | 6.0.4 | MIT |
| rich | 15.0.0 | MIT |
| setproctitle | 1.3.8 | BSD-3-Clause |
| shellingham | 1.5.4 | ISC License |
| six | 1.17.0 | MIT |
| typer | 0.29.1 | MIT |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| valkey | 6.1.1 | MIT |
| werkzeug | 3.1.9 | BSD-3-Clause |
| whitenoise | 6.12.0 | MIT |

### Libraries compiled into SearXNG's wheels

Several wheels in the lock contain compiled third-party libraries, statically linked, with no separate shared objects. Each extension module links only the system C runtime dynamically (`libc`, `libm`, `libpthread`, `librt`, `libdl`, `libgcc_s`). The libraries below were identified on 2026-11-27, and again for the wheels that changed with SearXNG 2026.12.1 on 2026-12-03 (the cp315 builds), by three means:
- the build paths, version strings and exported symbols in the installed x86_64 binaries;
- the wheels' own license files and SBOM;
- the build pins of the releases they come from.

**curl_cffi 0.17.0:** `_wrapper.abi3t-x86_64-linux-gnu.so` (from the `cp315-abi3.abi3t` wheel) is libcurl-impersonate v2.3.1 (github.com/lexiforest/curl-impersonate), pinned in curl_cffi's `Makefile` and `scripts/build.py`. The wheel ships only curl_cffi's own MIT `LICENSE`.

| Library | Version | License |
|---|---|---|
| curl (with curl-impersonate patches) | 8.23.0 | curl (MIT-style) |
| BoringSSL | commit `156c7b75ae9b8c3b3f847acf264f17594c3859fb` | Apache-2.0, with ISC and OpenSSL/SSLeay-derived portions |
| nghttp2 | 1.63.0 | MIT |
| ngtcp2 | 1.20.0 | MIT |
| nghttp3 | 1.15.0 | MIT |
| brotli | 1.2.1 | MIT |
| zstd | 1.5.7 | BSD-3-Clause (dual with GPL-2.0; used under BSD) |
| zlib | 1.3.1 | Zlib |
| c-ares | 1.34.9 | MIT |
| libidn2 | 2.3.7 | LGPL-3.0-or-later OR GPL-2.0-or-later |
| libunistring subset, embedded in libidn2 | from libidn2 2.3.7 | LGPL-3.0-or-later OR GPL-2.0-or-later |

**lxml 6.1.3:** the wheel's `LICENSES.txt` lists the bundled libraries and their licenses.

| Library | Version | License |
|---|---|---|
| libxml2 | 2.14.6 | MIT |
| libxslt and libexslt | 1.1.43 | MIT |
| zlib | 1.3.2 | Zlib |
| GNU libiconv | 1.18 | LGPL-2.1-or-later |

**Other wheels:**

| Wheel | Bundled library | License |
|---|---|---|
| granian 2.8.9 | 145 Rust crates, listed in the wheel's CycloneDX SBOM (`granian-2.8.9.dist-info/sboms/`) | All permissive: MIT and/or Apache-2.0 (most), plus BSD-2-Clause, BSD-3-Clause, ISC, 0BSD, Unlicense-or-MIT, Unicode-3.0 and Apache-2.0 WITH LLVM-exception. Every crate declares a license. |
| pyyaml 6.0.4 | libyaml 0.2.6 | MIT |
| pydantic-core 2.50.5 | 101 Rust crates, from its SBOM (the same wheel version as in Grenslan's environment) | Permissive |
| cffi 2.1.1 | libffi 3.4.6, the version cffi's Linux release workflow builds | MIT |

msgspec, markupsafe and setproctitle contain only their own code.

### Distribution obligations

- **Permissive components** (MIT, BSD, Apache-2.0, ISC, Zlib, curl and the Rust crates) require their copyright and license notices to accompany the binaries. The wheels ship only their own package's license, so the container must carry a third-party notices file covering the libraries above. That includes the Granian crate notices and the BoringSSL `LICENSE`. Apache-2.0 components also need any `NOTICE` files.
- **`python-dateutil`** (Apache-2.0 and BSD-3-Clause) and **`certifi`** (MPL-2.0, unmodified CA bundle) need their notices. MPL-2.0 also requires the source to be available, and it is the published package.
- **SearXNG** (AGPL-3.0-or-later): the complete source is installed alongside it (S6).
- **LGPL components statically linked:** libidn2 and its libunistring subset in curl_cffi, and GNU libiconv in lxml. The LGPL permits static linking, but anyone receiving the binary must be able to rebuild it with a modified version of the library. In practice that means providing:
  - the library's source;
  - the source and build scripts of the program it is linked into (curl_cffi and curl-impersonate, lxml);
  - the LGPL text.

  The official SearXNG image ships the same wheels. Grenslan meets this obligation by publishing the source, as recorded under "Source for bundled components" below.

### Source for bundled components

Decided by the maintainer on 2026-12-14: Grenslan distributes the recipe for its images (the Dockerfiles), not built images. Whoever publishes an image built from the recipe conveys the binaries in it and carries the source obligations below; the locks and fetch scripts in `packaging/` let them meet those obligations.

Decided by the maintainer on 2026-11-27: each release publishes the source of every component in the bundled SearXNG as a release asset on the GitHub Releases page, next to the container image it belongs to. It stays available for as long as that image is offered. That meets the AGPL and LGPL obligations for SearXNG, libidn2, libunistring and libiconv, and it lets anyone audit, modify or rebuild any part.

The source is not included in the container or committed to the repository. The basis:
- The obligation falls on whoever conveys the binaries. The repository contains no third-party binaries: `install.sh` fetches them at build time.
- GPL-3.0 §6(d) (applied by AGPL-3.0, and by LGPL-3.0 §4(d)) and LGPL-2.1 §6(d) let a distributor offer the source from the same place as the binary, or from another server with clear directions beside the binary.
- MPL-2.0 §3.2 requires telling recipients how to obtain the source.

The container must therefore carry:
- the license texts: AGPL-3.0, GPL-3.0, LGPL-3.0, LGPL-2.1 and MPL-2.0;
- the permissive notices listed above;
- a statement of where the release's source is published.

Anyone who redistributes an image they built has the same obligation for their copy.

SearXNG's own source is installed with it (S6). Everything else is pinned by URL and SHA-256 in three locks under `packaging/searxng/`, and `fetch-sources.sh OUTDIR` downloads and verifies it into one source directory:

| Directory | Lock | Contents |
|---|---|---|
| `native/` | `sources.lock`, maintained by hand | Libraries compiled into the wheels: libcurl-impersonate v2.3.1 with curl, BoringSSL, nghttp2, ngtcp2, nghttp3, brotli, zstd, zlib, c-ares and libidn2 (whose archive includes its libunistring subset); libxml2, libxslt, zlib and GNU libiconv for lxml; libyaml and libffi |
| `python/` | `sources-python.lock`, generated | The PyPI source distribution of every package in `requirements.lock` |
| `crates/` | `sources-crates.lock`, generated | Every crate in Granian's `Cargo.lock` (188), the same set `cargo vendor` uses, so Granian can be rebuilt on any platform |

`lock-sources.py` regenerates the two generated locks from `requirements.lock` and Granian's source distribution. Run it whenever the SearXNG pin changes.

Where each hash comes from:
- Python packages: PyPI's published hashes.
- Registry crates: the checksums in `Cargo.lock`.
- curl-impersonate's dependencies: its own `CMakeLists.txt`, and for libidn2 its `scripts/build-libidn2.sh`.
- libidn2 and libiconv: computed after checking their GNU signatures with `gpgv`. They were signed by Simon Josefsson and Bruno Haible respectively.
- The remaining native archives and the three git-sourced crates (`interprocess`, `pyo3-log`, `tls-listener`): computed from GitHub archives of their release tag or locked commit. GitHub does not guarantee that such archives stay byte-identical. If one ever changes, the fetch fails and its hash must be checked again.

pip is not pinned. It comes with whichever Python creates the environment, and container packaging deals with it.

The browser's Debian packages are pinned the same way, in `packaging/debian/`. `sources.lock` (generated by `lock.py sources` from `packages.lock`) pins, for each of the 115 source packages behind the 176 binary packages, its `.dsc` and every file the `.dsc` lists. Each file's SHA-256 comes from the `.dsc`'s `Checksums-Sha256`, and the `.dsc`'s own from the file served; each URL is the snapshot.debian.org address of that exact file, which keeps serving it after Debian's archive moves on. `fetch-sources.sh OUTDIR` downloads and verifies them. Verification on 2026-12-14: all 250 files (1.2 GB, most of it Chromium's source) downloaded and matched their hashes; a file whose hash differs stops the run with status 1 and is removed (`tests/unit/packaging/test_debian_locks.py`). The GPL and LGPL code among them (for example in GLib, ALSA, libmpg123 and LAME) is what makes offering this source an obligation for whoever publishes a built image.

Verification on 2026-11-27:
- All 238 archives downloaded into the three directories (102 MB native, 28 MB Python, 43 MB crates) and matched their hashes. `SHA256SUMS` rechecked clean.
- A second run kept every file.
- Running the generator a second time produced identical locks.
- Each of these stopped the run with status 1 and left no files behind:
  - a wrong pinned hash;
  - a path escaping its directory (`native/../x`);
  - an unknown directory;
  - a malformed hash;
  - an `http` URL.

Verification on 2026-12-03, for SearXNG 2026.12.1: `fetch-sources.sh` downloaded all 242 archives (17 native, 103 MB; 37 Python, 30 MB; 188 crates, 43 MB), and each matched its hash. `SHA256SUMS` rechecked clean. The new native archives (curl-impersonate v2.3.1, curl 8.23.0, brotli 1.2.1, c-ares 1.34.9) were checked against the hashes in curl-impersonate's `CMakeLists.txt` at v2.3.1, except curl-impersonate's own archive, which is hashed from the GitHub tag archive. `notices.py collect` run a second time produced identical output, and `notices.py check` passed for both 3.15 environments.

## Security advisory reviews

- idna 3.20, a direct dependency since 2026-12-20 (host names in their browser form), checked that day against the GitHub Advisory Database (`gh api "/advisories?ecosystem=pip&affects=idna"`). Two advisories are known, and 3.20 is outside each affected range: GHSA-65pc-fj4g-8rjx (crafted input to `idna.encode()` bypassing the CVE-2024-3651 fix, fixed in 3.15) and GHSA-jjg7-2v4v-x38h (denial of service from crafted input, fixed in 3.7). Host names longer than 1024 characters are refused before IDNA processing.
- dnspython 2.9.2, checked 2026-11-29 against the GitHub Advisory Database (`gh api "/advisories?ecosystem=pip&affects=dnspython"`). Three advisories are known, and 2.9.2 is outside each affected range: GHSA-vvf4-9x63-8xvv (excessive memory and CPU use, fixed in 2.9.2), GHSA-45c3-73f7-pv4m (`dns.name.from_wire_parser()` CPU use, fixed in 2.9.0) and GHSA-3rq5-2g8h-59hc (TuDoor, fixed in 2.6.1). 2.9.2 was the latest release on PyPI that day. It is installed without extras, so it brings no further dependency.
