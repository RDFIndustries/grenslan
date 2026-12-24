#!/usr/bin/env bash
# Independent consumers and isolation in the built image (ARCHITECTURE.md §16.2; T-385,
# T-420, T-450, T-482, T-491, T-492, T-494, T-495).
#
# Usage: docker/consumers-test.sh [IMAGE]    (default grenslan:dev)
#
# Runs the service with the internal-only example profile beside an organization's internal
# SearXNG and site (docker/internal_stub.py), and three application credentials (qor,
# mnemosyne, zygos) that name their users. From a separate unprivileged container,
# docker/consumers_client.py:
#
#   equivalence  calls tools of every milestone over MCP, REST, the Grenslan SDK and the
#                `grenslan` CLI, and compares the four answers and each download path;
#   isolation    has users alice and bob of each application, all with agent researcher,
#                search, open, find, download, upload and read asynchronously at the same
#                time with no inference configured, then try each other's operations and
#                artifacts.
#
# Everything runs on a temporary internal Docker network with no route out and is removed on
# exit. Prints PASS or FAIL for each check and exits non-zero if any fails.

set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
profiles="$here/../examples/profiles"
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
network=grenslan-consumers-$suffix
prefix=grenslan-consumers-$suffix
work=$(mktemp -d)
failures=0

cleanup() {
    docker ps -aq --filter "name=$prefix" | xargs -r docker rm -f >/dev/null 2>&1 || true
    docker network rm "$network" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

result() {
    if [[ $1 == 0 ]]; then echo "PASS  $2"; else echo "FAIL  $2"; failures=$((failures + 1)); fi
}

grenslan() {
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$work:/work" --entrypoint grenslan "$image" "$@"
}

permissions=$(python3 -c 'import json, sys; print(", ".join(sorted(json.load(open(sys.argv[1]))["tools"])))' \
    "$here/../docs/contracts/TOOL_SCHEMAS.json")

mkdir -p "$work/etc" "$work/secrets" "$work/client" "$work/trust"
grenslan tls new --name grenslan --name localhost --days 2 --ca-days 3 --output-dir /work/ingress >/dev/null
grenslan tls new --name searxng.internal.example --name docs.internal.example \
    --days 2 --ca-certificate /work/ingress/ca.pem --ca-key /work/ingress/ca.key --output-dir /work/internal >/dev/null
cp "$work/ingress/server.pem" "$work/secrets/grenslan_tls_cert.pem"
cp "$work/ingress/server.key" "$work/secrets/grenslan_tls_key.pem"
cp "$work/ingress/ca.pem" "$work/secrets/internal_ca.pem"
cp "$work/ingress/ca.pem" "$work/trust/ca.pem"
cp "$here/consumers_client.py" "$here/internal_stub.py" "$work/internal/server.pem" "$work/internal/server.key" \
    "$work/client/"

credentials=""
declare -A tokens
for application in qor mnemosyne zygos; do
    docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/$application.txt"
    tokens[$application]=$(sed -n 's/^token: //p' "$work/$application.txt")
    credentials+="  $application:
    application_id: $application
    token_sha256: \"$(sed -n 's/^token_sha256: //p' "$work/$application.txt")\"
    permissions: [$permissions, upload, browser_render]
    delegation: true
"
done
cat > "$work/etc/service.yaml" <<EOF
config_version: "1.0"
listen: {host: 0.0.0.0, port: 8443}
tls:
  certificate_file: /run/secrets/grenslan_tls_cert.pem
  private_key_file: /run/secrets/grenslan_tls_key.pem
ingress:
  allowed_hosts: [grenslan, localhost]
  allowed_origins: []
  max_request_bytes: 33554432
  argument_limits: {max_string_chars: 65536, max_array_items: 1000, max_depth: 32}
tools: {profile: full}
credentials:
$credentials
security_events: {max_events_per_window: 1000, window_seconds: 60}
execution: {max_concurrent_per_application: 8, max_waiting: 64, max_wait_ms: 60000, max_operations: 256, max_operations_per_application: 64, max_retained_bytes: 33554432, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
EOF
find "$work" -type d -exec chmod 0755 {} +
find "$work" -type f -exec chmod 0644 {} +

docker network create --internal "$network" >/dev/null
docker run -d --name "$prefix-internal" --network "$network" \
    --network-alias searxng.internal.example --network-alias docs.internal.example \
    --sysctl net.ipv4.ip_unprivileged_port_start=0 --user 20001:20001 --cap-drop ALL \
    --security-opt no-new-privileges -v "$work/client:/client:ro" \
    --entrypoint python "$image" -I /client/internal_stub.py /client/server.pem /client/server.key >/dev/null
docker run -d --name "$prefix-service" --hostname grenslan --network "$network" --network-alias grenslan \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --cap-drop ALL --security-opt no-new-privileges \
    --security-opt "seccomp=$here/seccomp.json" \
    -v "$work/etc/service.yaml:/etc/grenslan/service.yaml:ro" \
    -v "$profiles/internal-only.yaml:/etc/grenslan/providers.yaml:ro" \
    -v "$work/secrets:/run/secrets:ro" "$image" >/dev/null

set +e

started=1
for _ in $(seq 1 120); do
    if docker exec "$prefix-service" python -I -c 'import socket; socket.create_connection(("127.0.0.1", 8443), 1)' \
        >/dev/null 2>&1; then started=0; break; fi
    [[ $(docker inspect -f '{{.State.Running}}' "$prefix-service") == true ]] || break
    sleep 1
done
[[ $started == 0 ]] || docker logs "$prefix-service" 2>&1 | tail -20
result $started "the service starts with three applications' credentials"

# probe CHECK: the consumers in an unprivileged container on the network.
probe() {
    docker run --rm --network "$network" --user 20000:20000 --cap-drop ALL --security-opt no-new-privileges \
        --read-only --tmpfs /tmp:rw,nosuid,nodev,size=256m -e HOME=/tmp -e TMPDIR=/tmp \
        -v "$work/client:/client:ro" -v "$work/trust:/trust:ro" \
        -e GRENSLAN_URL=https://grenslan:8443 -e CA=/trust/ca.pem \
        -e QOR_TOKEN="${tokens[qor]}" -e MNEMOSYNE_TOKEN="${tokens[mnemosyne]}" -e ZYGOS_TOKEN="${tokens[zygos]}" \
        --entrypoint python "$image" -I /client/consumers_client.py "$1"
}

probe equivalence > "$work/equivalence.out" 2>&1
status=$?
[[ $status == 0 ]] || tail -8 "$work/equivalence.out"
result $status "MCP, REST, the SDK and the CLI give equivalent answers and the same downloaded bytes"
echo "    $(grep -c '^ok:' "$work/equivalence.out") assertions"

probe isolation > "$work/isolation.out" 2>&1
status=$?
[[ $status == 0 ]] || tail -8 "$work/isolation.out"
result $status "three applications' identically named users research concurrently and see only their own work"
echo "    $(grep -c '^ok:' "$work/isolation.out") assertions"

for application in qor mnemosyne zygos; do
    if grep -rqF -- "${tokens[$application]}" "$work"/*.out; then leaked=1; else leaked=0; fi
    [[ $leaked == 0 ]]
    result $? "$application's token appears in no client output"
done

echo
if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
