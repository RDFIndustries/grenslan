# Notices for this image

Grenslan's own code is licensed under the Apache License 2.0 (`LICENSE`). Everything else in this image keeps its own license. The notices for each component are in this directory:

| Path | Contents |
|---|---|
| `LICENSE` | Grenslan, Apache-2.0 |
| `INVENTORY.md` | Every component this image holds, written when it was built: each Python package in both environments with its version and declared license, SearXNG's commit, each model file with its revision, SHA-256 and license, and each Debian package with its version and source package |
| `python/grenslan/` | The license files of every Python package in Grenslan's environment (`/opt/grenslan/venv`) |
| `python/searxng/` | The license files of every Python package in SearXNG's environment (`/opt/grenslan/searxng/venv`) |
| `searxng/` | SearXNG's license (AGPL-3.0-or-later) and `SOURCE`, which records the exact commit installed |
| `native/` | The license files of the native libraries compiled into those packages (OpenSSL, curl and its libraries, BoringSSL, libxml2, libxslt, zlib, libidn2, GNU libiconv, libyaml, libffi, c-ares), and Node.js's license, which covers the libraries compiled into the Node.js runtime bundled with Playwright |
| `crates.txt` | The license texts of the Rust crates compiled into those packages |

The base image (Debian and Python) carries its own notices: Debian packages in `/usr/share/doc/*/copyright`, and Python in `/usr/local/lib/python3.15/LICENSE.txt`. So do the Debian packages added for the browser and for Tesseract's language data (below).

Some of these components are licensed under the GNU AGPL, GPL or LGPL. Their full license texts are included above:

| License | Where its text is |
|---|---|
| AGPL-3.0 | `searxng/LICENSE` |
| GPL-3.0 | `native/libidn2-2.3.7.tar.gz/COPYING` |
| LGPL-3.0 | `native/libidn2-2.3.7.tar.gz/COPYING.LESSERv3`, and with the ClearURLs rules below |
| GPL-2.0 | `native/libidn2-2.3.7.tar.gz/COPYINGv2` |
| LGPL-2.1 | `native/libiconv-1.18.tar.gz/COPYING.LIB` |
| GPL-2.0-or-later (JBIG-KIT, in `tesserocr`'s wheel) | `native/jbigkit-2.1.tar.gz/COPYING` |
| GPL-3.0 with the GCC Runtime Library Exception (libgcc, libstdc++, libgomp and libgfortran, in `torch`'s and `opencv-python-headless`'s wheels) | `native/gcc-8.5.0.tar.xz/COPYING3` and `COPYING.RUNTIME` |
| LGPL-2.1 (libquadmath, in `scipy`'s and `opencv-python-headless`'s wheels) | `native/gcc-8.5.0.tar.xz/libquadmath/COPYING.LIB` |
| LGPL-2.1-or-later (FFmpeg, in `opencv-python-headless`'s wheel) | `python/grenslan/opencv-python-headless-5.1.0.95/LICENSE-3RD-PARTY.txt` |
| MPL-2.0 | `python/searxng/certifi-*/` |

## Browser

The browser worker runs Debian's `chromium-headless-shell` (`/usr/lib/chromium/chromium-headless-shell`), installed with the Debian packages it needs; `packaging/debian/packages.lock` in Grenslan's source lists each one at its exact version. Each package's notices are in `/usr/share/doc/<package>/copyright`; Chromium's, for example, in `/usr/share/doc/chromium-headless-shell/copyright`, which the browser manifest names `LicenseRef-Debian-chromium-headless-shell-copyright`. Playwright drives it; Playwright's license and the notices of the Node.js runtime and JavaScript it bundles are in `python/grenslan/playwright-*/`.

`docker/Dockerfile.browser-test` builds a local test image on top of this one, which may add alternative browsers for evaluation. That image is not to be published, and this notice set does not cover what it adds.

## PDF layout and OCR

The layout and table-structure models in `/opt/grenslan/models` are data, not software, and are licensed separately from the code that runs them:

| Files | Source | License |
|---|---|---|
| `docling-project--docling-layout-heron/` | https://huggingface.co/docling-project/docling-layout-heron, commit `8f39ad3c0b4c58e9c2d2c84a38465abf757272d8` | Apache-2.0 (text in `LICENSE`) |
| `docling-project--docling-models/model_artifacts/tableformer/accurate/` | https://huggingface.co/docling-project/docling-models, commit `fc0f2d45e2218ea24bce5045f58a389aed16dc23` | Community Data License Agreement – Permissive, Version 2.0, https://cdla.dev/permissive-2-0/ |

The fonts pages are drawn with (`/usr/share/fonts/`) come from Debian's `fonts-liberation`, `fonts-noto-core`, `fonts-noto-mono`, `fonts-noto-color-emoji` and, unless the image was built without it, `fonts-noto-cjk` packages, under the SIL Open Font License 1.1; their notices are in `/usr/share/doc/fonts-*/copyright`.

Tesseract's language data (`/usr/share/tesseract-ocr/`) comes from Debian's `tesseract-ocr-*` packages, Apache-2.0; their notices are in `/usr/share/doc/tesseract-ocr-<language>/copyright`. The Tesseract engine and the libraries bundled with it are in the `tesserocr` package; their notices are under `native/` and `python/grenslan/tesserocr-*/`.

## ClearURLs rules

The tracking-parameter rules in `/opt/grenslan/venv/lib/python3.15/site-packages/grenslan/search/clearurls/` are an unmodified copy of the ClearURLs rules database (https://github.com/ClearURLs/Rules), commit `7c30a16c37c13526bd43eead3135459e79975585`, SHA-256 `6778b151d3cc9f9e08a05b333f7268df835d0419d40ce7e6c3ad166ac507165d`. They are licensed under the LGPL-3.0; that directory holds `LICENSE` (LGPL-3.0), `COPYING` (GPL-3.0), `NOTICE.txt` and `SOURCE.json`. The file is distributed as published and is its own source.

## Data provider notices

The specialized discovery providers carry the notices their services ask for, in `/opt/grenslan/venv/lib/python3.15/site-packages/grenslan/discovery/`:
- `arxiv-notice.txt`: "Thank you to arXiv for use of its open access interoperability."
- `ncbi-notice.txt`: NCBI's disclaimer and copyright notice, https://www.ncbi.nlm.nih.gov/home/about/policies/

These services supply data, not software included in the image.

## Source

SearXNG's complete source, at the commit recorded in `searxng/SOURCE`, is installed in `/opt/grenslan/searxng/src`.

Grenslan distributes the recipe for this image (`docker/Dockerfile`), not a built image. Whoever distributes an image built from it offers, with that image, the source of every component: every Python package, every Rust crate and every native library compiled into them, and every Debian package added for the browser and for Tesseract's language data, including languages added with `TESSERACT_LANGUAGES`. This meets the source obligations of the AGPL, GPL and LGPL components and allows anyone to audit, modify or rebuild them.

Grenslan's own source is at https://github.com/RDFIndustries/grenslan. There, `packaging/searxng/fetch-sources.sh OUTDIR` assembles the source set for SearXNG's environment, and `packaging/debian/fetch-sources.sh OUTDIR` the source of those Debian packages, each verified against its pinned SHA-256.
