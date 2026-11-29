#!/usr/bin/env bash
# Disposable direct-acquisition preflight spikes. Each runs on loopback (or
# inside a private network namespace) with throwaway material, and prints a
# JSON result block. Not Grenslan service code or conformance evidence.
#
# s1 streaming capture   s2 content decoding   s3 pool isolation
# s4 resolver (secure DNS and domain routes)   s5 public plain HTTP for retrieval
#
# s2 and s4 evaluate packages that are not Grenslan dependencies (brotli,
# dnspython). They are installed into a virtual environment created in a
# temporary directory and deleted on exit; uv.lock and the project environment
# are not touched. Installing them downloads them once from the package index.
#
# Usage: run.sh s1|s2|s3|s4|s5|all   (from any directory)
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../../../.." && pwd)
export PYTHONPATH="$ROOT/src:$ROOT/tests/support:$HERE"

project_python() {
  (cd "$ROOT" && uv run --locked python "$@")
}

# Run a spike in a throwaway venv holding the locked project and test dependencies plus extra packages.
# With IN_NAMESPACE=1 the spike runs inside a new unprivileged user and network namespace whose
# loopback interface also carries 10.0.0.5; nothing in it can leave the host.
evaluation_python() (
  packages=$1
  shift
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  (cd "$ROOT" && uv export --locked --no-emit-project --no-hashes -q -o "$work/requirements.txt")
  uv venv -q "$work/venv" --python "$(cd "$ROOT" && uv run --locked python -c 'import sys; print(sys.executable)')"
  uv pip install -q --python "$work/venv/bin/python" -r "$work/requirements.txt" $packages
  echo "--- evaluated packages ($packages)"
  for package in $packages; do
    uv pip show --python "$work/venv/bin/python" "$package" | grep -E '^(Name|Version|License|Requires):' || true
    "$work/venv/bin/python" - "$package" <<'EOF'
import sys
from importlib.metadata import distribution
dist = distribution(sys.argv[1])
licences = [f for f in (dist.files or []) if "licen" in str(f).lower() or "copying" in str(f).lower()]
print("Licence-Expression:", dist.metadata.get("License-Expression"))
print("Classifiers:", [c for c in dist.metadata.get_all("Classifier") or [] if c.startswith("License")])
for f in licences:
    print(f"--- {f}\n" + f.read_text()[:400])
EOF
  done
  if [ "${IN_NAMESPACE:-0}" = 1 ]; then
    unshare --map-root-user --net sh -c 'ip link set lo up && ip addr add 10.0.0.5/32 dev lo && exec "$@"' \
      sh "$work/venv/bin/python" "$@"
  else
    "$work/venv/bin/python" "$@"
  fi
)

run() {
  case $1 in
    s1) project_python "$HERE/stream_capture_spike.py" ;;
    s2) evaluation_python "brotli" "$HERE/decoding_spike.py" ;;
    s3) project_python "$HERE/pool_isolation_spike.py" ;;
    s4) IN_NAMESPACE=1 evaluation_python "dnspython" "$HERE/resolver_spike.py" ;;
    s5) project_python "$HERE/public_http_spike.py" ;;
    *) echo "unknown spike: $1" >&2; exit 2 ;;
  esac
}

case ${1:?usage: run.sh s1|s2|s3|s4|s5|all} in
  all) for spike in s1 s2 s3 s4 s5; do echo "=== $spike"; run "$spike"; done ;;
  *) run "$1" ;;
esac
