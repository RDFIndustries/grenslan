#!/usr/bin/env bash
# Offline installation test (PRP-001 F-G19): installs Grenslan and the bundled
# SearXNG with no network, from approved, hash-verified dependencies
# prepared in advance.
#
# Usage: docker/offline-install-test.sh
#
# 1. Connected: builds the Dockerfile's "tools" stage (base image, git, uv),
#    downloads the hash-locked wheels of both environments (Grenslan's with
#    the layout extra) into a wheelhouse, builds Grenslan's wheel, mirrors
#    SearXNG's pinned commit into a local git repository, and fetches the
#    pinned layout and table-structure models.
# 2. Offline (--network none): installs both environments from those files
#    alone, with every hash and the SearXNG commit still verified. Then checks
#    the notices against what was installed, that both environments import
#    and run, and that the models verify against their digests and convert a
#    PDF page with layout and table structure, with nothing downloaded.
#
# Everything is created in a temporary directory and removed on exit.
# Prints PASS or FAIL for each step and exits non-zero on failure.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
tools=grenslan-tools:offline-test
failures=0
trap 'rm -rf "$work"' EXIT

result() {
    if [[ $1 == 0 ]]; then echo "PASS  $2"; else echo "FAIL  $2"; failures=$((failures + 1)); fi
}

as_me=(--user "$(id -u):$(id -g)" -e HOME=/tmp -v "$root:/src:ro" -v "$work:/work" -w /src)

# 1. Connected preparation.
docker build -q -f "$root/docker/Dockerfile" --target tools -t "$tools" "$root" >/dev/null
docker run --rm "${as_me[@]}" "$tools" sh -euc '
    mkdir -p /work/wheels/grenslan /work/wheels/searxng /work/project
    uv export --frozen --no-dev --no-emit-project --extra layout --format requirements-txt \
        --output-file /work/requirements.txt -q
    python -m pip download -q --disable-pip-version-check --no-deps --require-hashes \
        --extra-index-url https://download.pytorch.org/whl/cpu -r /work/requirements.txt -d /work/wheels/grenslan
    python -m pip download -q --disable-pip-version-check --no-deps --require-hashes \
        -r packaging/searxng/requirements.lock -d /work/wheels/searxng
    cp -r /src/pyproject.toml /src/uv.lock /src/README.md /src/LICENSE /src/src /work/project/
    uv build -q --wheel --out-dir /work/wheels/project /work/project
    commit=$(sed -n "s/^commit=//p" packaging/searxng/SOURCE)
    repository=$(sed -n "s/^repository=//p" packaging/searxng/SOURCE)
    git init -q --bare /work/searxng.git
    git -C /work/searxng.git fetch -q --depth 1 "$repository" "$commit"
    git -C /work/searxng.git update-ref refs/heads/pinned "$commit"
    PYTHONPATH=/src/src python3 scripts/fetch_layout_models.py /work/models >/dev/null 2>&1
'
echo "prepared: $(ls "$work/wheels/grenslan" | wc -l) Grenslan wheels, $(ls "$work/wheels/searxng" | wc -l) SearXNG wheels, SearXNG mirror"

# The checks report failures instead of stopping the script.
set +e

# 2. Offline installation.
docker run --rm --network none "${as_me[@]}" -e UV_OFFLINE=1 "$tools" sh -euc '
    python -m venv --without-pip /work/opt/venv
    uv pip install -q --python /work/opt/venv/bin/python --offline --no-index --find-links /work/wheels/grenslan \
        --require-hashes --no-deps -r /work/requirements.txt
    uv pip install -q --python /work/opt/venv/bin/python --offline --no-index --no-deps /work/wheels/project/grenslan-*.whl
'
result $? "Grenslan installs with no network from the hash-verified wheelhouse"

docker run --rm --network none "${as_me[@]}" -e SEARXNG_GIT_URL=/work/searxng.git -e PIP_NO_INDEX=1 \
    -e PIP_FIND_LINKS=/work/wheels/searxng "$tools" packaging/searxng/install.sh /work/opt/searxng /usr/local/bin/python3.15 \
    >/dev/null
result $? "SearXNG installs with no network from the local mirror (commit verified) and wheelhouse (hashes verified)"

docker run --rm --network none "${as_me[@]}" "$tools" python3 -I packaging/notices/notices.py check --site-packages \
    /work/opt/venv/lib/python3.15/site-packages /work/opt/searxng/venv/lib/python3.15/site-packages >/dev/null
result $? "the committed notices match the offline-installed packages"

docker run --rm --network none "${as_me[@]}" "$tools" sh -euc '
    /work/opt/venv/bin/grenslan --help >/dev/null
    /work/opt/venv/bin/python -I -c "import grenslan.server.runner, grenslan.searxng.provider"
    /work/opt/searxng/venv/bin/python -I -c "import sys; sys.path.insert(0, \"/work/opt/searxng/src\")
import searx.version, flask, lxml.etree, curl_cffi, msgspec; print(searx.version.VERSION_STRING)" \
        | grep -qx "$(sed -n "s/^version=//p" /work/opt/searxng/SOURCE)"
    /work/opt/searxng/venv/bin/granian --version >/dev/null
'
result $? "both offline installations import and run (Grenslan CLI, SearXNG at its pinned version, Granian)"

docker run --rm --network none "${as_me[@]}" -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 "$tools" sh -euc '
    /work/opt/venv/bin/python -I -c "
import io, sys
from pathlib import Path
import pymupdf
from grenslan.extraction.layout_models import verify
from docling.backend.docling_parse_backend import DoclingParseDocumentBackend
from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption

root = Path(\"/work/models\")
problems = verify(root)
if problems:
    sys.exit(\"; \".join(problems))
document = pymupdf.open()
page = document.new_page()
rows = [(\"Sample\", \"Mass\"), (\"A-1\", \"12.5\"), (\"B-1\", \"9.75\")]
for row, cells in enumerate(rows):
    for column, text in enumerate(cells):
        page.insert_text((72 + 120 * column, 100 + 20 * row), text)
options = PdfPipelineOptions(artifacts_path=root, do_ocr=False, do_table_structure=True)
converter = DocumentConverter(
    format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options, backend=DoclingParseDocumentBackend)}
)
result = converter.convert(DocumentStream(name=\"t.pdf\", stream=io.BytesIO(document.tobytes())))
assert result.status.name == \"SUCCESS\", result.status
assert \"Sample\" in result.document.export_to_markdown()
"
'
result $? "the layout models verify and convert a PDF page with no network"

docker image rm -f "$tools" >/dev/null 2>&1
if (( failures > 0 )); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
