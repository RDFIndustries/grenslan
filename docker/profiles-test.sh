#!/usr/bin/env bash
# Deployment profiles in the built image (ARCHITECTURE.md §16.5; T-384, T-449, T-465,
# T-466, T-473, T-474).
#
# Usage: docker/profiles-test.sh [IMAGE]    (default grenslan:dev)
#
# Runs the image with each example provider file in examples/profiles/ and checks,
# as a consumer over HTTPS with only the standard library (docker/profile_client.py):
#
#   offline        with --network none: a supplied PDF is read and an image recognized
#                  with nothing but the image's own components, and web search does not run.
#   connected      every component registers, including the pinned browser, and the
#                  research tools are enabled.
#   restricted     the same, and a destination no network scope lists is refused.
#   internal-only  an organization's own SearXNG (docker/internal_stub.py, verified with
#                  a private CA) answers web search, a listed internal site is retrieved,
#                  and an unlisted one is refused without being contacted.
#
# Every container except the offline one runs on a temporary internal Docker network
# with no route out. Everything is removed on exit. Prints PASS or FAIL for each check
# and exits non-zero if any check fails.

set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
profiles="$here/../examples/profiles"
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
network=grenslan-profiles-$suffix
prefix=grenslan-profiles-$suffix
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

# Throwaway material, created with the image itself: one CA for Grenslan's ingress and
# the internal services, as an organization's private CA would be.
mkdir -p "$work/etc" "$work/secrets" "$work/client"
grenslan tls new --name grenslan --name localhost --days 2 --ca-days 3 --output-dir /work/ingress >/dev/null
grenslan tls new --name searxng.internal.example --name docs.internal.example --name other.internal.example \
    --days 2 --ca-certificate /work/ingress/ca.pem --ca-key /work/ingress/ca.key --output-dir /work/internal >/dev/null
docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/credential.txt"
token=$(sed -n 's/^token: //p' "$work/credential.txt")
token_sha=$(sed -n 's/^token_sha256: //p' "$work/credential.txt")
cp "$work/ingress/server.pem" "$work/secrets/grenslan_tls_cert.pem"
cp "$work/ingress/server.key" "$work/secrets/grenslan_tls_key.pem"
cp "$work/ingress/ca.pem" "$work/secrets/internal_ca.pem"
cp "$work/ingress/ca.pem" "$work/client/ca.pem"
cp "$here/profile_client.py" "$here/internal_stub.py" "$work/client/"
cp "$work/internal/server.pem" "$work/internal/server.key" "$work/client/"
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
  consumer:
    application_id: profiles
    token_sha256: "$token_sha"
    permissions: [capabilities_get, web_search, web_open, browser_session_create, artifact_get, upload,
                  document_read, document_find, image_ocr, image_inspect]
    delegation: false
security_events: {max_events_per_window: 100, window_seconds: 60}
execution: {max_concurrent_per_application: 8, max_waiting: 32, max_wait_ms: 5000, max_operations: 256, max_operations_per_application: 64, max_retained_bytes: 33554432, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
EOF
chmod 0755 "$work" "$work/etc" "$work/secrets" "$work/client"
chmod 0644 "$work"/etc/* "$work"/secrets/* "$work"/client/*

docker network create --internal "$network" >/dev/null

# start NAME PROFILE [docker run options]: the service with one example provider file.
start() {
    local name=$1 profile=$2
    shift 2
    docker run -d --name "$prefix-$name" --hostname grenslan \
        --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --cap-drop ALL --security-opt no-new-privileges \
        --security-opt "seccomp=$here/seccomp.json" \
        -v "$work/etc/service.yaml:/etc/grenslan/service.yaml:ro" \
        -v "$profiles/$profile.yaml:/etc/grenslan/providers.yaml:ro" \
        -v "$work/secrets:/run/secrets:ro" -v "$work/client:/client:ro" "$@" "$image" >/dev/null
}

# ready NAME: waits until the service accepts connections on its port (or has exited).
ready() {
    for _ in $(seq 1 120); do
        if docker exec "$prefix-$1" python -I -c 'import socket; socket.create_connection(("127.0.0.1", 8443), 1)' \
            >/dev/null 2>&1; then return 0; fi
        if [[ $(docker inspect -f '{{.State.Running}}' "$prefix-$1") != true ]]; then break; fi
        sleep 1
    done
    docker logs "$prefix-$1" 2>&1 | tail -20 >&2
    return 1
}

# consumer NAME CHECK: runs the client in an untrusted probe container on the network.
consumer() {
    docker run --rm --network "$network" --user 20000:20000 --cap-drop ALL --security-opt no-new-privileges \
        -v "$work/client:/client:ro" -e GRENSLAN_URL=https://grenslan:8443 -e TOKEN="$token" -e CA=/client/ca.pem \
        --entrypoint python "$image" -I /client/profile_client.py "$2"
}

set +e

# Offline: no network at all; the client runs inside the service's own container.
start offline offline --network none
ready offline
result $? "offline: the service starts with no network"
docker exec -e GRENSLAN_URL=https://localhost:8443 -e TOKEN="$token" -e CA=/client/ca.pem "$prefix-offline" \
    python -I /client/profile_client.py offline
result $? "offline: supplied documents are read and recognized, and web search does not run"
docker logs "$prefix-offline" 2>&1 | grep -qiE "download|huggingface|Fetching"
[[ $? != 0 ]]; result $? "offline: nothing tried to download at startup or while processing"
docker rm -f "$prefix-offline" >/dev/null

# Connected and restricted: every component registers, on a network with no route out.
for profile in connected restricted; do
    start "$profile" "$profile" --network "$network" --network-alias grenslan
    docker exec "$prefix-$profile" grenslan check-config >/dev/null
    result $? "$profile: check-config accepts the profile in the image, the pinned browser included"
    ready "$profile"
    result $? "$profile: the service starts"
    consumer "$profile" "$profile"
    result $? "$profile: the consumer's checks pass"
    docker rm -f "$prefix-$profile" >/dev/null
done

# Internal-only: the organization's SearXNG and sites, verified with its private CA.
docker run -d --name "$prefix-internal" --network "$network" \
    --network-alias searxng.internal.example --network-alias docs.internal.example \
    --network-alias other.internal.example --sysctl net.ipv4.ip_unprivileged_port_start=0 \
    --user 20001:20001 --cap-drop ALL --security-opt no-new-privileges -v "$work/client:/client:ro" \
    --entrypoint python "$image" -I /client/internal_stub.py /client/server.pem /client/server.key >/dev/null
start internal-only internal-only --network "$network" --network-alias grenslan
ready internal-only
result $? "internal-only: the service starts"
consumer internal-only internal-only
result $? "internal-only: the internal SearXNG answers, a listed site is retrieved, an unlisted one refused"
docker logs "$prefix-internal" 2>&1 | grep -q "^request other.internal.example"
[[ $? != 0 ]]; result $? "internal-only: the unlisted site was never contacted"
docker logs "$prefix-internal" 2>&1 | grep -q "^request searxng.internal.example POST /search"
result $? "internal-only: the search went to the internal SearXNG"

echo
if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
