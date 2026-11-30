#!/usr/bin/env bash
# Run the browser-marked gate tests in the browser test image under the
# worker confinement flags, and record the run in evidence/browser/.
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

# Only tests, scripts and pyproject.toml are mounted, so modules that read other
# repository files at import time cannot be collected here; none is gate evidence for these gates.
IGNORED=(
    --ignore=tests/integration/gates/test_independent_client.py
    --ignore=tests/unit/contracts
    --ignore=tests/unit/packaging
)

RUN=(
    docker run --rm
    --network none --read-only
    --tmpfs /tmp:rw,nosuid,nodev,size=512m --shm-size=256m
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
DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
python3 -c '
import json, os
record = {"image": os.environ["IMAGE_ID"], "command": os.environ["COMMAND"], "date": os.environ["DATE"]}
with open("evidence/browser/environment.json", "w", encoding="utf-8") as out:
    json.dump(record, out, indent=1)
    out.write("\n")
'
exit "$status"
