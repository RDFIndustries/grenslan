#!/usr/bin/env bash
# The core functional and isolation tests of the built image, run one after another on the
# evidence host (ARCHITECTURE.md §16.6; T-467).
#
# Usage: docker/core-test.sh [IMAGE]    (default grenslan:dev)
#
# Runs, against the same image: smoke-test.sh (foundation container and confinement),
# profiles-test.sh (the four deployment profiles), operations-test.sh (backup, restore,
# upgrade check, shutdown), container-replacement-test.sh, certificate-restart-test.sh,
# client-test.sh (the consumer CLI), transport-test.sh (HTTPS only, private trust, outbound
# key exchange) and consumers-test.sh (four interfaces, three applications in isolation).
# Prints each test's result and the host it ran on, and exits non-zero if any fails.
#
# The tests that build an image (offline-build-test.sh, offline-install-test.sh) and those
# that need the internet (searxng-traffic-test.sh) are run separately.

set -uo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
tests=(smoke profiles operations container-replacement certificate-restart client transport consumers)
failed=()

echo "host: $(uname -srm); Docker $(docker version -f '{{.Server.Version}}' 2>/dev/null); image $image"
echo "image id: $(docker image inspect -f '{{.Id}}' "$image")"
for name in "${tests[@]}"; do
    start=$SECONDS
    output=$("$here/$name-test.sh" "$image" 2>&1)
    status=$?
    checks=$(grep -c '^PASS' <<< "$output")
    if [[ $status == 0 ]]; then
        echo "PASS  $name-test.sh ($checks checks, $((SECONDS - start)) s)"
    else
        echo "FAIL  $name-test.sh ($((SECONDS - start)) s)"
        grep -E '^(FAIL|failed)' <<< "$output" | sed 's/^/    /'
        failed+=("$name")
    fi
done

echo
if ((${#failed[@]})); then
    echo "${#failed[@]} test(s) failed: ${failed[*]}"
    exit 1
fi
echo "all ${#tests[@]} tests passed"
