#!/usr/bin/env bash
# Building the release image with no network (AD-414; T-473, T-474).
#
# Usage: docker/offline-build-test.sh [CONNECTED_IMAGE]    (default grenslan:dev)
#
# Fetches a bundle with scripts/offline-bundle.sh, builds the image from it with
# scripts/offline-build.sh (no network for any build step, base images by a local tag
# no registry serves), and compares the result with CONNECTED_IMAGE, an image built
# from the same source with network access: the same Debian packages, the same Python
# packages in both environments, the same SearXNG commit and the same model digests.
# Removes the bundle and the image on exit. Prints PASS or FAIL for each check and
# exits non-zero if any fails.

set -euo pipefail

connected=${1:-grenslan:dev}
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
offline=grenslan-offline-test:$$
failures=0

cleanup() {
    docker image rm -f "$offline" >/dev/null 2>&1 || true
    docker images --format '{{.Repository}}:{{.Tag}}' | grep '^grenslan-offline/' | xargs -r docker image rm >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

result() {
    if [[ $1 == 0 ]]; then echo "PASS  $2"; else echo "FAIL  $2"; failures=$((failures + 1)); fi
}

# inventory IMAGE: what the image installed, in a form two builds can be compared by.
inventory() {
    docker run --rm --network none --entrypoint bash "$1" -c '
        dpkg-query -W -f "\${Package} \${Version}\n" | sort
        for venv in /opt/grenslan/venv /opt/grenslan/searxng/venv; do
            echo "== $venv"
            "$venv/bin/python" -I -c "import importlib.metadata as m; print(\"\n\".join(sorted(f\"{d.metadata[\"Name\"]} {d.version}\" for d in m.distributions())))"
        done
        cat /opt/grenslan/searxng/SOURCE
        cd /opt/grenslan/models && find . -type f -print0 | sort -z | xargs -0 sha256sum'
}

set +e
"$root/scripts/offline-bundle.sh" "$work/bundle"
result $? "the bundle is fetched on a connected machine"
"$root/scripts/offline-build.sh" "$work/bundle" "$offline" > "$work/build.log" 2>&1
status=$?
[[ $status == 0 ]] || tail -30 "$work/build.log"
result $status "the image builds from the bundle with no network"
[[ $status == 0 ]] && cmp -s <(inventory "$offline") <(inventory "$connected")
result $? "it installs exactly what the connected build installs"
docker run --rm --network none "$offline" --help >/dev/null
result $? "the offline-built image runs"

echo
if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
