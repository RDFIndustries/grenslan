#!/usr/bin/env bash
# Run the browser-marked gate tests in the browser test image under the
# worker confinement flags, record the run in evidence/browser/, and merge it
# into the gate evidence report.
# The test image contains the headless browser and is for local validation
# only; it must not be published (gap G11). Needs Docker.
# Usage: scripts/browser-gates.sh [extra pytest arguments ...]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

docker build -f docker/Dockerfile -t grenslan:gate .
docker build -f docker/Dockerfile.browser-test -t grenslan:browser-test .

mkdir -p evidence/browser
# The container user (10001) must be able to write the results; the directory holds only this run's output.
chmod 0777 evidence/browser
# A run that fails before pytest starts must not leave an earlier run's results
# to be reported under this run's environment record.
rm -f evidence/browser/results.json evidence/browser/environment.json

# Only tests, scripts and pyproject.toml are mounted, so modules that read other
# repository files at import time cannot be collected here. They carry the
# gates F-G01, F-G02, F-G16, F-G19 and F-G20, which scripts/check.sh runs.
IGNORED=(
    --ignore=tests/integration/gates/test_independent_client.py
    --ignore=tests/unit/contracts
    --ignore=tests/unit/packaging
)

# /run is a small writable tmpfs for HOME and decoy files: the worker's private
# root replaces /tmp and /dev/shm, so tests need a writable place outside them.
# It adds no privilege.
STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

RUN=(
    docker run --rm
    --network none --read-only
    --tmpfs /tmp:rw,nosuid,nodev,size=512m --shm-size=256m
    --tmpfs /run:rw,nosuid,nodev,size=16m,mode=1777 -e HOME=/run
    --cap-drop ALL --security-opt no-new-privileges
    --user 10001:10001 --security-opt seccomp=docker/seccomp.json
    -v "$ROOT/pyproject.toml:/src/pyproject.toml:ro"
    -v "$ROOT/tests:/src/tests:ro"
    -v "$ROOT/scripts:/src/scripts:ro"
    -v "$ROOT/evidence/browser:/results"
    -w /src
    grenslan:browser-test
    pytest -p no:cacheprovider --gate=R-G14 --gate=R-G15 --gate=R-G25 --run-slow -q
    --gate-results=/results/results.json "${IGNORED[@]}" "$@"
)

status=0
"${RUN[@]}" || status=$?

IMAGE_ID="$(docker image inspect --format '{{.Id}}' grenslan:browser-test)" \
COMMAND="${RUN[*]}" \
DATE="$STARTED" \
python3 -c '
import json, os
record = {"image": os.environ["IMAGE_ID"], "command": os.environ["COMMAND"], "date": os.environ["DATE"]}
with open("evidence/browser/environment.json", "w", encoding="utf-8") as out:
    json.dump(record, out, indent=1)
    out.write("\n")
'

if [ ! -f evidence/browser/results.json ]; then
    echo "browser-gates: the container run wrote no results; no gate evidence was produced" >&2
    rm -f evidence/browser/environment.json
    exit "$((status != 0 ? status : 1))"
fi

# Merge the container's results with a host run of the same gates and write the
# gate evidence report. The exit status is non-zero unless the container run
# passed and every gate was demonstrated (a gate left NOT RUN or BLOCKED is not).
gate_status=0
scripts/gate-evidence.sh --milestone retrieval --gate R-G14 --gate R-G15 --gate R-G25 \
    --require-demonstrated \
    --import-results evidence/browser/results.json \
    --import-environment evidence/browser/environment.json || gate_status=$?
if [ "$status" -ne 0 ]; then
    exit "$status"
fi
exit "$gate_status"
