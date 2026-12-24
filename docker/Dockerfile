# syntax=docker/dockerfile:1
#
# Grenslan release image recipe: the service with bundled SearXNG as a
# separately supervised, namespace-confined process (AD-423, SEARXNG-EGRESS.md
# S1 to S4), the browser worker's Chromium from Debian (PC-026), and the PDF
# layout and OCR components: Docling with its pinned layout and table-structure
# models, and Tesseract with its English and script-detection data. Grenslan
# distributes this recipe, not a built image; whoever publishes an image built
# from it conveys its Debian packages and offers their source (docker/README.md,
# packaging/debian/fetch-sources.sh). Build from the repository root:
#
#   docker build -f docker/Dockerfile -t grenslan:dev .
#
# TESSERACT_LANGUAGES adds Tesseract language data from Debian, by Debian's
# language code (for example --build-arg TESSERACT_LANGUAGES="deu fra"); see
# docker/README.md.
#
# Run it with Grenslan's seccomp profile; see docker/README.md.
#
# Every build-time download (the base images, Debian packages, Python wheels, SearXNG's
# source and the layout models) can instead come from a bundle fetched in advance, so
# the image builds with no network: scripts/offline-bundle.sh fetches the bundle and
# builds from it (docker/README.md, "Building offline").

ARG PYTHON_IMAGE=python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f

FROM ${UV_IMAGE} AS uv

# The offline bundle; empty unless the build is given one with --build-context bundle=DIR.
FROM scratch AS bundle

# Build tooling only; also used by docker/offline-install-test.sh.
FROM ${PYTHON_IMAGE} AS tools
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN --mount=type=bind,from=bundle,target=/bundle \
    if [[ -d /bundle/debian/tools ]]; then \
        (cd /bundle/debian/tools && sha256sum --check --quiet SHA256SUMS) \
        && apt-get install -y --no-install-recommends /bundle/debian/tools/*.deb; \
    else \
        apt-get update && apt-get install -y --no-install-recommends git ca-certificates; \
    fi \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never

# The layout and table-structure models, fetched from their pinned commits and checked against their digests. Only
# the pin list and the fetch script enter this stage, so a source change does not download them again.
FROM tools AS models
WORKDIR /src
COPY src/grenslan/__init__.py src/grenslan/__init__.py
COPY src/grenslan/extraction/__init__.py src/grenslan/extraction/layout_models.py src/grenslan/extraction/layout_models.json \
    src/grenslan/extraction/
COPY scripts/fetch_layout_models.py scripts/
RUN --mount=type=bind,from=bundle,target=/bundle \
    if [[ -d /bundle/models ]]; then mkdir -p /opt/grenslan && cp -r /bundle/models /opt/grenslan/models; \
    else PYTHONPATH=/src/src python3 scripts/fetch_layout_models.py /opt/grenslan/models; fi \
    && PYTHONPATH=/src/src python3 scripts/fetch_layout_models.py --verify /opt/grenslan/models \
    && chmod -R a+rX,go-w /opt/grenslan/models

FROM tools AS build
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY packaging ./packaging
COPY docker/NOTICE.md ./docker/NOTICE.md

# Grenslan: hash-locked runtime dependencies with the layout extra, then the project wheel, in a venv without pip.
# PyTorch's CPU builds come from PyTorch's index; every file is still checked against uv.lock's hash, so neither
# index can substitute one. From a bundle, the same files come from its wheelhouse, hashes still checked; the
# project wheel is built by uv's own build backend, which needs no download.
RUN --mount=type=bind,from=bundle,target=/bundle \
    if [[ -d /bundle/wheels/grenslan ]]; then \
        sources=(--offline --no-index --find-links /bundle/wheels/grenslan); build=(--offline --no-index); \
    else \
        sources=(--extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match); build=(); \
    fi \
    && uv export --frozen --no-dev --no-emit-project --extra layout --format requirements-txt \
        --output-file /tmp/requirements.txt \
    && python -m venv --without-pip /opt/grenslan/venv \
    && uv pip install --python /opt/grenslan/venv/bin/python --require-hashes --no-deps --compile-bytecode \
        "${sources[@]}" -r /tmp/requirements.txt \
    && uv build "${build[@]}" --wheel --out-dir /tmp/wheel \
    && uv pip install --python /opt/grenslan/venv/bin/python --no-deps --compile-bytecode /tmp/wheel/grenslan-*.whl

# SearXNG: pinned source and hash-locked environment, as a separate component. pip is removed afterwards. From a
# bundle, the source comes from its mirror (the commit still verified) and the wheels from its wheelhouse.
RUN --mount=type=bind,from=bundle,target=/bundle \
    if [[ -d /bundle/searxng.git ]]; then \
        export SEARXNG_GIT_URL=/bundle/searxng.git PIP_NO_INDEX=1 PIP_FIND_LINKS=/bundle/wheels/searxng; \
    fi \
    && packaging/searxng/install.sh /opt/grenslan/searxng /usr/local/bin/python3.15 \
    && /opt/grenslan/searxng/venv/bin/python -m pip uninstall --yes --quiet pip

# Notices: fail the build unless the committed notices cover exactly what is installed.
RUN python3 -I packaging/notices/notices.py check --site-packages \
        /opt/grenslan/venv/lib/python3.15/site-packages \
        /opt/grenslan/searxng/venv/lib/python3.15/site-packages \
    && doc=/opt/doc \
    && python3 -I packaging/notices/notices.py copy-python \
        --site-packages /opt/grenslan/venv/lib/python3.15/site-packages --output $doc/python/grenslan \
    && python3 -I packaging/notices/notices.py copy-python \
        --site-packages /opt/grenslan/searxng/venv/lib/python3.15/site-packages --output $doc/python/searxng \
    && cp -r packaging/notices/native packaging/notices/crates.txt $doc/ \
    && mkdir $doc/searxng \
    && cp /opt/grenslan/searxng/src/LICENSE /opt/grenslan/searxng/SOURCE $doc/searxng/ \
    && cp LICENSE $doc/LICENSE \
    && cp docker/NOTICE.md $doc/NOTICE.md

FROM ${PYTHON_IMAGE}
# Debian's Chromium headless shell for the browser worker, and Tesseract's English and script-detection data, at the
# versions packaging/debian/packages.lock pins with every package they bring; updating either is a change to that
# lock and to its version here. The build fails when Debian no longer offers a version, when the installed packages
# differ from the lock or lack their copyright files, or when the executable's SHA-256 is not the browser manifest's.
# Playwright's bundled Node.js needs libatomic1; the worker builds its trust store with libnss3-tools' certutil.
# Tesseract itself is the library inside the tesserocr wheel; only its data comes from Debian.
# The fonts are what pages are drawn with: DejaVu, Liberation (the metrics of Arial, Times New Roman and Courier New),
# Noto for other scripts and Noto Color Emoji. BROWSER_CJK_FONTS=0 leaves out the Chinese, Japanese and Korean
# fonts (about 90 MB); pages in those scripts are then drawn as empty boxes.
ARG CHROMIUM_HEADLESS_SHELL_VERSION=156.0.8078.159-1~deb13u1
ARG TESSERACT_DATA_VERSION=1:4.1.0-2
ARG TESSERACT_LANGUAGES=
ARG FONTS_DEJAVU_VERSION=2.37-8
ARG FONTS_LIBERATION_VERSION=1:2.1.5-3
ARG FONTS_NOTO_VERSION=20201225-2
ARG FONTS_NOTO_COLOR_EMOJI_VERSION=2.051-0+deb13u1
ARG FONTS_NOTO_CJK_VERSION=1:20240730+repack1-1
ARG BROWSER_CJK_FONTS=1
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
COPY packaging/debian/packages.lock packaging/debian/check-packages.sh src/grenslan/browser/browser.manifest.json \
    /tmp/browser/
RUN --mount=type=bind,from=bundle,target=/bundle \
    dpkg-query -W -f '${Package} ${Version} ${source:Package} ${source:Version}\n' | sort -u > /tmp/browser/before \
    && cjk=() && if [[ ${BROWSER_CJK_FONTS} == 1 ]]; then cjk=("fonts-noto-cjk=${FONTS_NOTO_CJK_VERSION}"); \
        else sed -i '/^fonts-noto-cjk /d' /tmp/browser/packages.lock; fi \
    && if [[ -d /bundle/debian/runtime ]]; then \
        (cd /bundle/debian/runtime && sha256sum --check --quiet SHA256SUMS) \
        && apt-get install -y --no-install-recommends /bundle/debian/runtime/*.deb; \
    else \
        apt-get update \
        && apt-get install -y --no-install-recommends libatomic1 libnss3-tools \
            "chromium-headless-shell=${CHROMIUM_HEADLESS_SHELL_VERSION}" \
            "tesseract-ocr-eng=${TESSERACT_DATA_VERSION}" "tesseract-ocr-osd=${TESSERACT_DATA_VERSION}" \
            "fonts-dejavu-core=${FONTS_DEJAVU_VERSION}" "fonts-dejavu-mono=${FONTS_DEJAVU_VERSION}" \
            "fonts-liberation=${FONTS_LIBERATION_VERSION}" "fonts-noto-core=${FONTS_NOTO_VERSION}" \
            "fonts-noto-color-emoji=${FONTS_NOTO_COLOR_EMOJI_VERSION}" "${cjk[@]}"; \
    fi \
    && bash /tmp/browser/check-packages.sh /tmp/browser/before /tmp/browser/packages.lock \
    && python3 -I -c 'import json, sys; [binary] = [f for f in json.load(open(sys.argv[1]))["files"] if f["role"] == "binary"]; print(binary["sha256"] + "  " + binary["path"])' \
        /tmp/browser/browser.manifest.json | sha256sum --check - \
    && languages=() && for language in ${TESSERACT_LANGUAGES}; do \
        [[ $language =~ ^[a-z_]+$ ]] || { echo "not a Tesseract language code: $language" >&2; exit 1; }; \
        languages+=("tesseract-ocr-${language}=${TESSERACT_DATA_VERSION}"); done \
    && if (( ${#languages[@]} )); then \
        dpkg-query -W -f '${Package} ${Version} ${source:Package} ${source:Version}\n' | sort -u > /tmp/browser/before \
        && if [[ -d /bundle/debian/languages ]]; then \
            (cd /bundle/debian/languages && sha256sum --check --quiet SHA256SUMS) \
            && apt-get install -y --no-install-recommends /bundle/debian/languages/*.deb; \
        else apt-get install -y --no-install-recommends "${languages[@]}"; fi \
        && printf '%s\n' "${languages[@]}" | sed -E 's/=(.*)/ \1 tesseract-lang \1/' | sort > /tmp/browser/languages.lock \
        && bash /tmp/browser/check-packages.sh /tmp/browser/before /tmp/browser/languages.lock; fi \
    && rm -rf /var/lib/apt/lists/* /tmp/browser \
    && install -d -m 0555 /opt/ms-playwright
# Playwright never downloads a browser here: the worker launches the manifest's executable by path, and Playwright's
# own browsers directory stays empty and read-only.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
# The runtime needs no package installer.
RUN python -m pip uninstall --yes --quiet pip \
    && groupadd --gid 10001 grenslan \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin grenslan
COPY --from=build /opt/grenslan /opt/grenslan
COPY --from=build /opt/doc /usr/share/doc/grenslan
COPY --from=models /opt/grenslan/models /opt/grenslan/models
# The component inventory of what this image holds; the build fails if a model file does not match its pin or a
# Debian package has no copyright file.
COPY packaging/inventory.py /tmp/inventory.py
RUN /opt/grenslan/venv/bin/python -I /tmp/inventory.py /usr/share/doc/grenslan/INVENTORY.md && rm /tmp/inventory.py
ENV PATH=/opt/grenslan/venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    GRENSLAN_SERVICE_CONFIG=/etc/grenslan/service.yaml \
    GRENSLAN_PROVIDER_CONFIG=/etc/grenslan/providers.yaml \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1
USER 10001:10001
EXPOSE 8443
# Healthy when the running service reports that a provider serves (GET /health, TOOL_CONTRACT TC-064). The check
# needs no credential: it asks the listener over loopback and requires the configured certificate.
HEALTHCHECK --interval=30s --timeout=15s --start-period=300s --start-interval=5s --retries=3 \
    CMD ["grenslan", "health"]
ENTRYPOINT ["grenslan"]
CMD ["serve"]
