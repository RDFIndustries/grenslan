#!/usr/bin/env bash
# Build the release image with no network, from a bundle made by scripts/offline-bundle.sh
# (docker/README.md, "Building offline").
#
# Usage: scripts/offline-build.sh BUNDLE [TAG]    (default grenslan:dev)
#
# Loads the bundle's base images and checks their image IDs, then builds with the bundle
# as the "bundle" build context, the base images by local tag, and no network for any
# build step. Other build arguments can be passed in BUILD_ARGS, for example
# BUILD_ARGS="--build-arg TESSERACT_LANGUAGES=deu" (the bundle must include them).

set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: $0 BUNDLE [TAG]" >&2
    exit 2
fi
root=$(cd "$(dirname "$0")/.." && pwd)
bundle=$(cd "$1" && pwd)
tag=${2:-grenslan:dev}

arguments=()
while read -r name reference id; do
    docker load -q -i "$bundle/images/$name.tar" >/dev/null
    actual=$(docker image inspect -f '{{.Id}}' "$id" 2>/dev/null || true)
    if [[ $actual != "$id" ]]; then
        echo "error: the bundle's $name image is not $reference ($id)" >&2
        exit 1
    fi
    # A local tag that no registry serves, so the build can only use the loaded image.
    docker tag "$id" "grenslan-offline/$name:${id#sha256:}"
    case $name in
        python) arguments+=(--build-arg "PYTHON_IMAGE=grenslan-offline/$name:${id#sha256:}") ;;
        uv) arguments+=(--build-arg "UV_IMAGE=grenslan-offline/$name:${id#sha256:}") ;;
        *) echo "error: unexpected image $name in the bundle" >&2; exit 1 ;;
    esac
done < "$bundle/images/IMAGES"

# shellcheck disable=SC2086 # BUILD_ARGS is split into arguments on purpose.
docker build --network none --build-context "bundle=$bundle" "${arguments[@]}" ${BUILD_ARGS:-} \
    -f "$root/docker/Dockerfile" -t "$tag" "$root"
