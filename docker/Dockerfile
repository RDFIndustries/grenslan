# syntax=docker/dockerfile:1
#
# Grenslan release image recipe: the service with bundled SearXNG as a
# separately supervised, namespace-confined process (AD-423, SEARXNG-EGRESS.md
# S1 to S4), and the browser worker's Chromium from Debian (PC-026). Grenslan
# distributes this recipe, not a built image; whoever publishes an image built
# from it conveys its Debian packages and offers their source (docker/README.md,
# packaging/debian/fetch-sources.sh). Build from the repository root:
#
#   docker build -f docker/Dockerfile -t grenslan:dev .
#
# Run it with Grenslan's seccomp profile; see docker/README.md.

ARG PYTHON_IMAGE=python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f

FROM ${UV_IMAGE} AS uv

# Build tooling only; also used by docker/offline-install-test.sh.
FROM ${PYTHON_IMAGE} AS tools
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never

FROM tools AS build
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY packaging ./packaging
COPY docker/NOTICE.md ./docker/NOTICE.md

# Grenslan: hash-locked runtime dependencies, then the project wheel, in a venv without pip.
RUN uv export --frozen --no-dev --no-emit-project --format requirements-txt --output-file /tmp/requirements.txt \
    && python -m venv --without-pip /opt/grenslan/venv \
    && uv pip install --python /opt/grenslan/venv/bin/python --require-hashes --no-deps --compile-bytecode \
        -r /tmp/requirements.txt \
    && uv build --wheel --out-dir /tmp/wheel \
    && uv pip install --python /opt/grenslan/venv/bin/python --no-deps --compile-bytecode /tmp/wheel/grenslan-*.whl

# SearXNG: pinned source and hash-locked environment, as a separate component. pip is removed afterwards.
RUN packaging/searxng/install.sh /opt/grenslan/searxng /usr/local/bin/python3.15 \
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
# Debian's Chromium headless shell for the browser worker, at the version packaging/debian/packages.lock pins with
# every package it brings; updating it is a change to that lock and to this version. The build fails when Debian
# no longer offers the version, when the installed packages differ from the lock or lack their copyright files, or
# when the executable's SHA-256 is not the browser manifest's. Playwright's bundled Node.js needs libatomic1; the
# worker builds its trust store with libnss3-tools' certutil.
ARG CHROMIUM_HEADLESS_SHELL_VERSION=156.0.8078.149-1~deb13u1
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
COPY packaging/debian/packages.lock packaging/debian/check-packages.sh src/grenslan/browser/browser.manifest.json \
    /tmp/browser/
RUN dpkg-query -W -f '${Package} ${Version} ${source:Package} ${source:Version}\n' | sort -u > /tmp/browser/before \
    && apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 libnss3-tools \
        "chromium-headless-shell=${CHROMIUM_HEADLESS_SHELL_VERSION}" \
    && rm -rf /var/lib/apt/lists/* \
    && bash /tmp/browser/check-packages.sh /tmp/browser/before /tmp/browser/packages.lock \
    && python3 -I -c 'import json, sys; [binary] = [f for f in json.load(open(sys.argv[1]))["files"] if f["role"] == "binary"]; print(binary["sha256"] + "  " + binary["path"])' \
        /tmp/browser/browser.manifest.json | sha256sum --check - \
    && rm -rf /tmp/browser \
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
ENV PATH=/opt/grenslan/venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    GRENSLAN_SERVICE_CONFIG=/etc/grenslan/service.yaml \
    GRENSLAN_PROVIDER_CONFIG=/etc/grenslan/providers.yaml
USER 10001:10001
EXPOSE 8443
ENTRYPOINT ["grenslan"]
CMD ["serve"]
