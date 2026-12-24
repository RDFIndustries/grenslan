#!/usr/bin/env bash
# Fetch everything the release image's build downloads, so that the image can then be
# built with no network by scripts/offline-build.sh (docker/README.md, "Building offline").
#
# Usage: scripts/offline-bundle.sh DIR
#
# Run it from this source tree on a connected machine with Docker. DIR must not exist.
# It receives:
#
#   images/         the pinned base images (Python and uv), saved by digest, with IMAGES
#                   naming each one's reference and image ID
#   debian/         the Debian packages each install step adds to the base image, as apt
#                   resolved them here (signatures checked by apt), with SHA256SUMS
#   wheels/         Grenslan's and SearXNG's locked wheels (hashes checked by pip)
#   searxng.git     a mirror of SearXNG's pinned commit
#   models/         the pinned layout and table-structure models (digests checked)
#
# Set TESSERACT_LANGUAGES as for the image build to include those languages' data.
# Set BROWSER_CJK_FONTS=0 to leave out the Chinese, Japanese and Korean fonts; the image must then be built
# with BUILD_ARGS="--build-arg BROWSER_CJK_FONTS=0".
# Copy DIR to the offline machine together with this source tree; the build checks
# each part again: package versions against packaging/debian/packages.lock, wheel
# hashes against uv.lock and the SearXNG lock, the SearXNG commit, and model digests.

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: $0 DIR" >&2
    exit 2
fi
root=$(cd "$(dirname "$0")/.." && pwd)
bundle=$1
if [[ -e $bundle ]]; then
    echo "error: $bundle already exists" >&2
    exit 1
fi
mkdir -p "$bundle"
bundle=$(cd "$bundle" && pwd)
dockerfile=$root/docker/Dockerfile
argument() { sed -n "s/^ARG $1=//p" "$dockerfile"; }
python_image=$(argument PYTHON_IMAGE)
uv_image=$(argument UV_IMAGE)
chromium=$(argument CHROMIUM_HEADLESS_SHELL_VERSION)
tesseract=$(argument TESSERACT_DATA_VERSION)
languages=${TESSERACT_LANGUAGES:-}
fonts=("fonts-dejavu-core=$(argument FONTS_DEJAVU_VERSION)" "fonts-dejavu-mono=$(argument FONTS_DEJAVU_VERSION)"
    "fonts-liberation=$(argument FONTS_LIBERATION_VERSION)" "fonts-noto-core=$(argument FONTS_NOTO_VERSION)"
    "fonts-noto-color-emoji=$(argument FONTS_NOTO_COLOR_EMOJI_VERSION)")
if [[ ${BROWSER_CJK_FONTS:-1} == 1 ]]; then fonts+=("fonts-noto-cjk=$(argument FONTS_NOTO_CJK_VERSION)"); fi
tools=grenslan-offline-tools:$$

cleanup() { docker image rm -f "$tools" >/dev/null 2>&1 || true; }
trap cleanup EXIT

# Base images, saved by digest, with each image's ID to check after loading.
mkdir -p "$bundle/images"
: > "$bundle/images/IMAGES"
for reference in "$python_image" "$uv_image"; do
    docker pull -q "$reference" >/dev/null
    name=${reference%%[:@]*}
    name=${name##*/}
    docker save -o "$bundle/images/$name.tar" "$reference"
    printf '%s %s %s\n' "$name" "$reference" "$(docker image inspect -f '{{.Id}}' "$reference")" >> "$bundle/images/IMAGES"
done
echo "images: $(cut -d' ' -f2 "$bundle/images/IMAGES" | tr '\n' ' ')"

# Debian packages: what each install step would add to the base image, downloaded by apt
# in that image. A step's packages are fetched together so that apt resolves them as the
# build's install does.
debian() {
    local step=$1
    shift
    mkdir -p "$bundle/debian/$step"
    docker run --rm --user 0:0 -v "$bundle/debian/$step:/out" "$python_image" bash -euo pipefail -c '
        apt-get update -qq
        apt-get install -qq -y --no-install-recommends --download-only "$@" >/dev/null
        cp /var/cache/apt/archives/*.deb /out/
        cd /out && sha256sum -- *.deb > SHA256SUMS
        chown -R '"$(id -u):$(id -g)"' /out' debian "$@"
    echo "debian/$step: $(find "$bundle/debian/$step" -name '*.deb' | wc -l) packages"
}
debian tools git ca-certificates
debian runtime libatomic1 libnss3-tools "chromium-headless-shell=$chromium" \
    "tesseract-ocr-eng=$tesseract" "tesseract-ocr-osd=$tesseract" "${fonts[@]}"
if [[ -n $languages ]]; then
    packages=()
    for language in $languages; do
        [[ $language =~ ^[a-z_]+$ ]] || { echo "not a Tesseract language code: $language" >&2; exit 1; }
        packages+=("tesseract-ocr-$language=$tesseract")
    done
    debian languages "${packages[@]}"
fi

# Wheels, the SearXNG mirror and the models, fetched with the image's own tools stage.
docker build -q -f "$dockerfile" --target tools -t "$tools" "$root" >/dev/null
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$root:/src:ro" -v "$bundle:/bundle" -w /src "$tools" \
    sh -euc '
    mkdir -p /bundle/wheels/grenslan /bundle/wheels/searxng
    uv export --frozen --no-dev --no-emit-project --extra layout --format requirements-txt \
        --output-file /tmp/requirements.txt -q
    python -m pip download -q --disable-pip-version-check --no-deps --require-hashes \
        --extra-index-url https://download.pytorch.org/whl/cpu -r /tmp/requirements.txt -d /bundle/wheels/grenslan
    python -m pip download -q --disable-pip-version-check --no-deps --require-hashes \
        -r packaging/searxng/requirements.lock -d /bundle/wheels/searxng
    commit=$(sed -n "s/^commit=//p" packaging/searxng/SOURCE)
    repository=$(sed -n "s/^repository=//p" packaging/searxng/SOURCE)
    git init -q --bare /bundle/searxng.git
    git -C /bundle/searxng.git fetch -q --depth 1 "$repository" "$commit"
    git -C /bundle/searxng.git update-ref refs/heads/pinned "$commit"
    PYTHONPATH=/src/src python3 scripts/fetch_layout_models.py /bundle/models >/dev/null
    PYTHONPATH=/src/src python3 scripts/fetch_layout_models.py --verify /bundle/models
'
echo "wheels: $(ls "$bundle/wheels/grenslan" | wc -l) Grenslan, $(ls "$bundle/wheels/searxng" | wc -l) SearXNG"
echo "bundle: $bundle ($(du -sh "$bundle" | cut -f1))"
