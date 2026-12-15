#!/usr/bin/env bash
# Evaluates the alternative Chromium-family browsers (Clearcote's open build and
# Brave Origin) in the confined browser worker, alongside Debian's headless
# shell from the release image as the control (docs/implementation/RETRIEVAL-VALIDATION.md §37).
#
# Builds grenslan:gate and the browser test image with both alternatives
# (grenslan:browser-alt, local use only; never publish it), then runs the
# tests marked "alternative" under the shipped seccomp profile, and the
# fail-closed test under the profile without the browser sandbox's rules.
# Each test's observations are appended to
# evidence/browser/alternatives/results.jsonl.
#
# Usage: scripts/alternative-browsers.sh [extra pytest arguments]
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

docker build -q -f docker/Dockerfile -t grenslan:gate . >/dev/null
docker build -q -f docker/Dockerfile.browser-test \
    --build-arg INSTALL_CLEARCOTE=1 --build-arg INSTALL_BRAVE_ORIGIN=1 \
    -t grenslan:browser-alt . >/dev/null
echo "image $(docker image inspect --format '{{.Id}}' grenslan:browser-alt)"

OUT=evidence/browser/alternatives
mkdir -p "$OUT"
: >"$OUT/results.jsonl"
# The tests run as user 10001 in the container and append to the results.
chmod 0777 "$OUT"
chmod 0666 "$OUT/results.jsonl"
VARIANT_PROFILE="$OUT/seccomp-no-browser-sandbox.json"
python3 docker/seccomp.py --variant no-browser-sandbox --output "$VARIANT_PROFILE"

# run PROFILE [ENV...] -- PYTEST ARGS: the container flags of scripts/browser-gates.sh.
run() {
    local profile="$1"
    shift
    local env=()
    while [ "$1" != -- ]; do env+=(-e "$1"); shift; done
    shift
    docker run --rm \
        --network none --read-only \
        --tmpfs /tmp:rw,nosuid,nodev,size=2g --shm-size=256m \
        --tmpfs /run:rw,nosuid,nodev,size=16m,mode=1777 -e HOME=/run \
        --cap-drop ALL --security-opt no-new-privileges \
        --user 10001:10001 --security-opt "seccomp=$profile" \
        -e GRENSLAN_EVALUATION_RESULTS=/results/results.jsonl "${env[@]}" \
        -v "$ROOT/pyproject.toml:/src/pyproject.toml:ro" \
        -v "$ROOT/tests:/src/tests:ro" \
        -v "$ROOT/$OUT:/results" \
        -w /src \
        grenslan:browser-alt \
        pytest -p no:cacheprovider -m alternative -q "$@"
}

status=0
run docker/seccomp.json -- tests/integration/browser "$@" || status=$?
run "$VARIANT_PROFILE" GRENSLAN_SECCOMP_VARIANT=no-browser-sandbox -- \
    tests/integration/browser -k fails_closed_without_the_sandbox_rules "$@" || status=$?
exit "$status"
