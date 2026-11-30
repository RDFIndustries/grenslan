#!/usr/bin/env bash
# Disposable browser-runtime preflight spikes. Each runs inside the spike
# container (Dockerfile.spike) with no network, a read-only root, no
# capabilities and no-new-privileges, under a seccomp profile chosen per
# spike, and prints a JSON result block. Not Grenslan service code or
# conformance evidence.
#
# b0 control relay (harness check)   b1 pin and integrity   b2 sandbox
# b3 seccomp rules   b4 confined egress   b5 limits
# b6-control  connect over the control socket's ws+unix:// URL
# b7-root     the worker in a private mount namespace and pivoted root
#
# Building the image downloads Playwright, its headless Chromium shell and
# Debian packages once; nothing is downloaded when a spike runs.
#
# Usage: run.sh b0|b1|b2|b3|b4|b5|b6-control|b7-root|all   (from any directory)
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../../../.." && pwd)
PLAYWRIGHT_VERSION=1.65.2
IMAGE=grenslan:browser-spike

build_image() {
  docker build -q -f "$ROOT/docker/Dockerfile" -t grenslan:browser-spike-base "$ROOT" >/dev/null
  docker build -q -f "$HERE/Dockerfile.spike" --build-arg "PLAYWRIGHT_VERSION=$PLAYWRIGHT_VERSION" \
    -t "$IMAGE" "$ROOT" >/dev/null
  echo "--- image $(docker image inspect -f '{{.Id}}' "$IMAGE")"
}

# Run a command in the spike container under the seccomp profile in file $1.
in_container() {
  profile=$1
  shift
  docker run --rm --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m --shm-size=256m \
    --cap-drop ALL --security-opt no-new-privileges --user 10001:10001 \
    --security-opt "seccomp=$profile" ${EXTRA_DOCKER_ARGS:-} \
    -v "$HERE:/spike:ro" -v "$ROOT/tests/support:/support:ro" -v "$ROOT/docker:/docker:ro" \
    -e PYTHONPATH=/spike:/support -e SPIKE_PROFILE="$(basename "$profile" .json)" \
    -w /spike "$IMAGE" "$@"
}

# Seccomp profiles for the spikes, written to $PROFILES by seccomp_variants.py.
make_profiles() {
  if [ -f "$HERE/seccomp_variants.py" ]; then
    python3 "$HERE/seccomp_variants.py" "$PROFILES"
  else
    cp "$ROOT/docker/seccomp.json" "$PROFILES/shipped.json"
  fi
}

run() {
  case $1 in
    b0) in_container "$PROFILES/shipped.json" python relay_check.py ;;
    b1) in_container "$PROFILES/shipped.json" python pin_spike.py ;;
    b2) for p in candidate shipped no-userns; do
          in_container "$PROFILES/$p.json" python sandbox_spike.py
        done ;;
    b3-trace) in_container "$PROFILES/diagnostic.json" python seccomp_spike.py --trace ;;
    b3) for p in "$PROFILES"/candidate.json "$PROFILES"/without-*.json; do
          in_container "$p" python seccomp_spike.py
        done ;;
    b4) in_container "$PROFILES/candidate.json" python egress_spike.py ;;
    harness) in_container "$PROFILES/shipped.json" python harness_check.py ;;
    b4-proxy) in_container "$PROFILES/candidate.json" python proxy_check.py ;;
    b5) EXTRA_DOCKER_ARGS="--memory=4g --memory-swap=4g" in_container "$PROFILES/candidate.json" python limits_spike.py ;;
    b5-control) EXTRA_DOCKER_ARGS="--memory=4g --memory-swap=4g" in_container "$PROFILES/candidate.json" \
          python limits_spike.py --memory-control ;;
    b6-control) in_container "$PROFILES/candidate.json" python control_spike.py ;;
    b7-root) for p in private-root candidate; do
          EXTRA_DOCKER_ARGS="--tmpfs /run:rw,nosuid,nodev,mode=1777,size=1m" \
            in_container "$PROFILES/$p.json" python private_root_spike.py
        done ;;
    all) for spike in harness b0 b1 b3 b2 b4-proxy b4 b5; do echo "=== $spike"; run $spike; done ;;
    *) echo "usage: run.sh b0|b1|b2|b3|b4|b5|b6-control|b7-root|all" >&2; exit 2 ;;
  esac
}

(
  PROFILES=$(mktemp -d)
  trap 'rm -rf "$PROFILES"' EXIT
  build_image
  make_profiles
  run "${1:?usage: run.sh b0|b1|b2|b3|b4|b5|b6-control|b7-root|all}"
)
