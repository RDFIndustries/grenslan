#!/usr/bin/env bash
# Licenses, notices, inventory and source availability in the built image (ARCHITECTURE.md
# §16.6; T-460, T-476, T-480).
#
# Usage: docker/notices-test.sh [IMAGE]    (default grenslan:dev)
#
# Runs docker/notices_check.py inside the image with no network: every Python package of both
# environments, every Debian package and every model file is accounted for in
# /usr/share/doc/grenslan/INVENTORY.md at the version installed, with its license files or
# copyright file; the model files match their pinned SHA-256; SearXNG's complete source is in
# the image; and NOTICE.md says where every component's source is. Also checks that the
# repository's README links to the notices, the inventory and the source tools.
#
# Prints PASS or FAIL for each check and exits non-zero if any fails.

set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/.." && pwd)
failures=0

result() {
    if [[ $1 == 0 ]]; then echo "PASS  $2"; else echo "FAIL  $2"; failures=$((failures + 1)); fi
}

set +e

out=$(docker run --rm --network none --read-only --user 0:0 --cap-drop ALL --security-opt no-new-privileges \
    -v "$here/notices_check.py:/check/notices_check.py:ro" \
    --entrypoint /opt/grenslan/venv/bin/python "$image" -I /check/notices_check.py 2>&1)
status=$?
[[ $status == 0 ]] || echo "$out" | tail -5
result $status "the image's notices, licenses, inventory and source match what it holds ($(grep -c '^ok:' <<< "$out") checks)"

missing=()
for target in LICENSE docker/NOTICE.md docs/implementation/DEPENDENCIES.md RELEASE-NOTES.md \
    packaging/searxng/fetch-sources.sh packaging/debian/fetch-sources.sh; do
    [[ -e $root/$target ]] || missing+=("$target (absent)")
    grep -qF "($target)" "$root/README.md" || grep -qF "\`$target\`" "$root/README.md" || missing+=("$target (not linked)")
done
[[ ${#missing[@]} == 0 ]] || printf '    %s\n' "${missing[@]}"
[[ ${#missing[@]} == 0 ]]
result $? "the README links the license, notices, inventory, release notes and source tools"

echo
if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
