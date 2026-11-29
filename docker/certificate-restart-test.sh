#!/usr/bin/env bash
# Certificate replacement without an image rebuild (PRP-001 F-G03, T-429).
#
# Usage: docker/certificate-restart-test.sh [IMAGE]    (default grenslan:dev)
#
# Starts the image with certificate A mounted, replaces the mounted files
# with certificate B from the same throwaway CA, restarts the container and
# checks from an untrusted probe container that the service now presents B,
# still verified against the CA, and that a client without the CA is
# refused. Everything runs on a temporary internal Docker network with no
# route out, and is removed on exit. Prints PASS or FAIL for each check and
# exits non-zero if any check fails.
set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
network=grenslan-certs-$suffix
server=grenslan-certs-server-$suffix
work=$(mktemp -d)
failures=0

cleanup() {
    docker rm -f "$server" >/dev/null 2>&1 || true
    docker network rm "$network" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

result() {
    if [[ $1 == 0 ]]; then echo "PASS  $2"; else echo "FAIL  $2"; failures=$((failures + 1)); fi
}

issue() {
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$work/tls:/out" --entrypoint grenslan "$image" \
        tls new --name grenslan --days 2 "${@:2}" --output-dir "/out/$1" >/dev/null 2>&1
}

mkdir -p "$work/etc" "$work/secrets" "$work/tls"
issue a --ca-days 3
issue b --ca-certificate /out/a/ca.pem --ca-key /out/a/ca.key
docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/credential.txt" 2>/dev/null
token_sha=$(sed -n 's/^token_sha256: //p' "$work/credential.txt")
cp "$work/tls/a/server.pem" "$work/secrets/grenslan_tls_cert.pem"
cp "$work/tls/a/server.key" "$work/secrets/grenslan_tls_key.pem"
cp "$work/tls/a/ca.pem" "$work/ca.pem"
cat > "$work/etc/service.yaml" <<YAML
config_version: "1.0"
listen: {host: 0.0.0.0, port: 8443}
tls:
  certificate_file: /run/secrets/grenslan_tls_cert.pem
  private_key_file: /run/secrets/grenslan_tls_key.pem
ingress:
  allowed_hosts: [grenslan]
  allowed_origins: []
  max_request_bytes: 1048576
  argument_limits: {max_string_chars: 65536, max_array_items: 1000, max_depth: 32}
tools: {profile: full}
credentials:
  certs:
    application_id: certs
    token_sha256: "$token_sha"
    permissions: [capabilities_get]
    delegation: false
security_events: {max_events_per_window: 100, window_seconds: 60}
execution: {max_concurrent_per_application: 8, max_waiting: 32, max_wait_ms: 5000, max_operations: 256, max_operations_per_application: 64, max_retained_bytes: 33554432, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
YAML
cp "$here/../examples/providers.yaml" "$work/etc/providers.yaml"
chmod 0755 "$work" "$work/etc" "$work/secrets"
chmod 0644 "$work"/etc/* "$work"/secrets/* "$work/ca.pem"

docker network create --internal "$network" >/dev/null
docker run -d --name "$server" --hostname grenslan --network "$network" --network-alias grenslan \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=64m --cap-drop ALL --security-opt no-new-privileges \
    --security-opt "seccomp=$here/seccomp.json" \
    -v "$work/etc:/etc/grenslan:ro" -v "$work/secrets:/run/secrets:ro" "$image" >/dev/null

# Prints the SHA-256 of the certificate the service presents, verified against
# the CA when $1 is "verified"; exits non-zero if the handshake fails.
presented() {
    docker run --rm --network "$network" --user 20000:20000 --cap-drop ALL --security-opt no-new-privileges \
        -v "$work/ca.pem:/ca.pem:ro" --entrypoint python "$image" -I -c '
import hashlib, socket, ssl, sys, time
context = ssl.create_default_context(cafile="/ca.pem" if sys.argv[1] == "verified" else None)
for attempt in range(60):
    try:
        with socket.create_connection(("grenslan", 8443), timeout=5) as raw:
            with context.wrap_socket(raw, server_hostname="grenslan") as tls:
                print(hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest())
                sys.exit(0)
    except ssl.SSLError:
        sys.exit(2)
    except OSError:
        time.sleep(1)
sys.exit(3)
' "$1"
}

fingerprint() {
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$work/tls:/tls:ro" --entrypoint python "$image" -I -c '
import hashlib, ssl, sys
print(hashlib.sha256(ssl.PEM_cert_to_DER_cert(open(sys.argv[1]).read())).hexdigest())
' "/tls/$1/server.pem"
}

set +e

before=$(presented verified)
[[ -n "$before" && "$before" == "$(fingerprint a)" ]]; result $? "the service presents certificate A, verified by the CA"

cp "$work/tls/b/server.pem" "$work/secrets/grenslan_tls_cert.pem"
cp "$work/tls/b/server.key" "$work/secrets/grenslan_tls_key.pem"
chmod 0644 "$work"/secrets/*
docker restart "$server" >/dev/null
after=$(presented verified)
[[ -n "$after" && "$after" == "$(fingerprint b)" ]]; result $? "after replacing the mounted files and restarting, it presents certificate B"

image_id=$(docker inspect "$server" --format '{{.Image}}')
[[ "$image_id" == "$(docker image inspect "$image" --format '{{.Id}}')" ]]; result $? "the same image serves both certificates (no rebuild)"

presented system >/dev/null 2>&1
[[ $? == 2 ]]; result $? "a client without the CA refuses the replaced certificate"

if [[ $failures -gt 0 ]]; then
    echo "$failures check(s) failed"
    docker logs "$server" 2>&1 | tail -20
    exit 1
fi
echo "all checks passed"
