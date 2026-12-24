#!/usr/bin/env bash
# Run the browser-marked gate tests in the browser test image under the
# worker confinement flags, record the run in evidence/browser/, and merge it
# into the gate evidence report. A second run repeats the fail-closed test of
# gate R-G15 under the no-browser-sandbox seccomp variant (docker/seccomp.py),
# which lacks Chromium's sandbox rules; the first run skips that test.
# The test image adds test tools and the alternative browsers to the release image and is for local validation
# only; it must not be published. Needs Docker.
# Usage: scripts/browser-gates.sh [extra pytest arguments ...]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

docker build -f docker/Dockerfile -t grenslan:gate .
# The alternative browsers (Clearcote's open build and Brave Origin) are installed so that gate R-G23 runs them
# through the registered provider; like the rest of this image they are for local validation only.
docker build -f docker/Dockerfile.browser-test \
    --build-arg INSTALL_CLEARCOTE=1 --build-arg INSTALL_BRAVE_ORIGIN=1 -t grenslan:browser-test .

mkdir -p evidence/browser
# The container user (10001) must be able to write the results; the directory holds only this run's output.
chmod 0777 evidence/browser
# A run that fails before pytest starts must not leave an earlier run's results
# to be reported under this run's environment record.
rm -f evidence/browser/results.json evidence/browser/environment.json \
    evidence/browser/results-no-browser-sandbox.json evidence/browser/environment-no-browser-sandbox.json \
    evidence/browser/seccomp-no-browser-sandbox.json
VARIANT_PROFILE=evidence/browser/seccomp-no-browser-sandbox.json
python3 docker/seccomp.py --variant no-browser-sandbox --output "$VARIANT_PROFILE"

# Only tests, scripts and pyproject.toml are mounted, so modules that read other
# repository files at import time cannot be collected here. They carry the
# gates F-G01, F-G02, F-G16, F-G19 and F-G20, which scripts/check.sh runs.
# Every gate with browser-marked tests. The host run below covers every gate.
BROWSER_GATES=(
    R-G03 R-G04 R-G05 R-G06 R-G07 R-G08 R-G09 R-G10 R-G11 R-G14 R-G15 R-G16 R-G17
    R-G18 R-G19 R-G20 R-G21 R-G22 R-G23 R-G24 R-G25 I-G02
)

IGNORED=(
    --ignore=tests/integration/gates/test_independent_client.py
    --ignore=tests/unit/contracts
    --ignore=tests/unit/packaging
)

# /run is a small writable tmpfs for HOME and decoy files: the worker's private
# root replaces /tmp and /dev/shm, so tests need a writable place outside them.
# It adds no privilege. /tmp holds the workers' directories and the artifact
# stores; it is sized for the large-download tests of gate R-G10, which hold a
# download in a worker's downloads/ while earlier ones are retained as artifacts.
# A tmpfs takes memory only for what is written to it.
STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

RUN=(
    docker run --rm
    --network none --read-only
    --tmpfs /tmp:rw,nosuid,nodev,size=2g --shm-size=256m
    --tmpfs /run:rw,nosuid,nodev,size=16m,mode=1777 -e HOME=/run
    --cap-drop ALL --security-opt no-new-privileges
    --user 10001:10001 --security-opt seccomp=docker/seccomp.json
    -v "$ROOT/pyproject.toml:/src/pyproject.toml:ro"
    -v "$ROOT/tests:/src/tests:ro"
    -v "$ROOT/scripts:/src/scripts:ro"
    -v "$ROOT/examples:/src/examples:ro"
    -v "$ROOT/evidence/browser:/results"
    -w /src
    grenslan:browser-test
    pytest -p no:cacheprovider "${BROWSER_GATES[@]/#/--gate=}" --run-slow -q
    --gate-results=/results/results.json "${IGNORED[@]}" "$@"
)

status=0
"${RUN[@]}" || status=$?
IMAGE_ID="$(docker image inspect --format '{{.Id}}' grenslan:browser-test)"

# record OUTPUT PROFILE DATE COMMAND...: write a run's environment record.
record() {
    local output="$1" profile="$2" date="$3"
    shift 3
    IMAGE_ID="$IMAGE_ID" COMMAND="$*" DATE="$date" OUTPUT="$output" \
    PROFILE_DIGEST="sha256:$(sha256sum "$profile" | cut -d' ' -f1) ($profile)" \
    python3 -c '
import json, os
record = {
    "image": os.environ["IMAGE_ID"],
    "command": os.environ["COMMAND"],
    "date": os.environ["DATE"],
    "seccomp profile": os.environ["PROFILE_DIGEST"],
}
with open(os.environ["OUTPUT"], "w", encoding="utf-8") as out:
    json.dump(record, out, indent=1)
    out.write("\n")
'
}
record evidence/browser/environment.json docker/seccomp.json "$STARTED" "${RUN[@]}"

VARIANT_STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
VARIANT_RUN=(
    docker run --rm
    --network none --read-only
    --tmpfs /tmp:rw,nosuid,nodev,size=512m --shm-size=256m
    --tmpfs /run:rw,nosuid,nodev,size=16m,mode=1777 -e HOME=/run
    -e GRENSLAN_SECCOMP_VARIANT=no-browser-sandbox
    --cap-drop ALL --security-opt no-new-privileges
    --user 10001:10001 --security-opt "seccomp=$VARIANT_PROFILE"
    -v "$ROOT/pyproject.toml:/src/pyproject.toml:ro"
    -v "$ROOT/tests:/src/tests:ro"
    -v "$ROOT/scripts:/src/scripts:ro"
    -v "$ROOT/examples:/src/examples:ro"
    -v "$ROOT/evidence/browser:/results"
    -w /src
    grenslan:browser-test
    pytest -p no:cacheprovider --gate=R-G15 -q
    --gate-results=/results/results-no-browser-sandbox.json
    tests/integration/browser/test_browser_isolation.py::test_without_the_sandbox_rules_the_worker_fails_closed
)
variant_status=0
"${VARIANT_RUN[@]}" || variant_status=$?
record evidence/browser/environment-no-browser-sandbox.json "$VARIANT_PROFILE" "$VARIANT_STARTED" "${VARIANT_RUN[@]}"

for run in results results-no-browser-sandbox; do
    if [ ! -f "evidence/browser/$run.json" ]; then
        echo "browser-gates: the container run for $run.json wrote no results; no gate evidence was produced" >&2
        rm -f evidence/browser/environment.json evidence/browser/environment-no-browser-sandbox.json
        exit 1
    fi
done

# Merge both container runs' results with a host run of every retrieval gate and
# write the milestone's gate evidence report. The exit status is non-zero unless both container
# runs passed and every gate was demonstrated (a gate left NOT RUN or BLOCKED is not).
gate_status=0
scripts/gate-evidence.sh --milestone retrieval \
    --require-demonstrated \
    --import-results evidence/browser/results.json \
    --import-environment evidence/browser/environment.json \
    --import-results evidence/browser/results-no-browser-sandbox.json \
    --import-environment evidence/browser/environment-no-browser-sandbox.json || gate_status=$?
if [ "$status" -ne 0 ]; then
    exit "$status"
fi
if [ "$variant_status" -ne 0 ]; then
    exit "$variant_status"
fi
exit "$gate_status"
