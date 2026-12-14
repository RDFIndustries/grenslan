#!/usr/bin/env bash
# Persistent configuration survives container replacement (T-436).
#
# Usage: docker/container-replacement-test.sh [IMAGE]    (default grenslan:dev)
#
# Starts container A from the image with its configuration and TLS material
# mounted read-only, records what an authenticated consumer sees, writes a
# marker into A's writable temporary space, removes A and starts container B
# from the same image and mounts. From an untrusted probe container it then
# checks that B authenticates the same credential, reports the same
# capabilities, still refuses an unknown credential, and keeps nothing of
# A's temporary state. Everything runs on a temporary internal Docker network
# with no route out, and is removed on exit. Prints PASS or FAIL for each
# check and exits non-zero if any check fails.
set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
network=grenslan-replace-$suffix
server=grenslan-replace-server-$suffix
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

mkdir -p "$work/etc" "$work/secrets" "$work/tls"
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$work/tls:/out" --entrypoint grenslan "$image" \
    tls new --name grenslan --days 2 --ca-days 3 --output-dir /out/a >/dev/null 2>&1
docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/credential.txt" 2>/dev/null
token=$(sed -n 's/^token: //p' "$work/credential.txt")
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
  replace:
    application_id: replace
    token_sha256: "$token_sha"
    permissions: [capabilities_get, web_search]
    delegation: false
security_events: {max_events_per_window: 100, window_seconds: 60}
execution: {max_concurrent_per_application: 8, max_waiting: 32, max_wait_ms: 5000, max_operations: 256, max_operations_per_application: 64, max_retained_bytes: 33554432, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
YAML
cp "$here/../examples/providers.yaml" "$work/etc/providers.yaml"
chmod 0755 "$work" "$work/etc" "$work/secrets"
chmod 0644 "$work"/etc/* "$work"/secrets/* "$work/ca.pem"

docker network create --internal "$network" >/dev/null

# Starts the service as docker/README.md documents: read-only root, temporary
# space on a tmpfs, configuration and TLS material mounted read-only, and no
# volume of its own.
start() {
    docker run -d --name "$server" --hostname grenslan --network "$network" --network-alias grenslan \
        --read-only --tmpfs /tmp:rw,nosuid,nodev,size=64m --cap-drop ALL --security-opt no-new-privileges \
        --security-opt "seccomp=$here/seccomp.json" \
        -v "$work/etc:/etc/grenslan:ro" -v "$work/secrets:/run/secrets:ro" "$image" >/dev/null
}

# Prints "<HTTP status> <capabilities JSON>" for capabilities_get with the
# bearer token $1, over HTTPS verified against the CA. Request IDs and times
# are removed, so two answers from the same configuration compare equal.
capabilities() {
    docker run --rm --network "$network" --user 20000:20000 --cap-drop ALL --security-opt no-new-privileges \
        -v "$work/ca.pem:/ca.pem:ro" --entrypoint python "$image" -I -c '
import http.client, json, ssl, sys, time
context = ssl.create_default_context(cafile="/ca.pem")
for attempt in range(60):
    try:
        connection = http.client.HTTPSConnection("grenslan", 8443, context=context, timeout=10)
        connection.request(
            "POST", "/api/v1/tools/capabilities_get", body="{}",
            headers={"Authorization": "Bearer " + sys.argv[1], "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        body = json.loads(response.read())
        break
    except (OSError, http.client.HTTPException):
        time.sleep(1)
else:
    sys.exit(3)
result = body.get("result") or {}
print(response.status, json.dumps(result.get("capabilities"), sort_keys=True))
' "$1"
}

# Prints "present" or "absent" for the marker in the running container's
# temporary space; prints nothing if the container cannot be reached.
marker() {
    docker exec "$server" python -I -c 'import pathlib; print("present" if pathlib.Path("/tmp/replacement-marker").exists() else "absent")' 2>/dev/null
}

set +e

start
before=$(capabilities "$token")
[[ "$before" == 200\ \[* ]]; result $? "container A authenticates the credential and reports its capabilities"

docker exec "$server" python -I -c 'import pathlib; pathlib.Path("/tmp/replacement-marker").write_text("A")'
[[ "$(marker)" == present ]]; result $? "container A keeps a marker in its temporary space"
first_image=$(docker inspect "$server" --format '{{.Image}}')
first_id=$(docker inspect "$server" --format '{{.Id}}')

docker rm -f "$server" >/dev/null
start
second_id=$(docker inspect "$server" --format '{{.Id}}')
[[ "$first_id" != "$second_id" ]]; result $? "container B is a new container, not a restart of A"
[[ "$(docker inspect "$server" --format '{{.Image}}')" == "$first_image" ]]; result $? "the same image runs both containers"

after=$(capabilities "$token")
[[ "$after" == 200\ \[* ]]; result $? "container B authenticates the same credential"
[[ "$after" == "$before" ]]; result $? "container B reports the same capabilities as A"

refused=$(capabilities "unknown-token-$suffix")
[[ "$refused" == 401\ * ]]; result $? "container B refuses an unknown credential"

[[ "$(marker)" == absent ]]; result $? "container B is running and has none of A's temporary state"

if [[ $failures -gt 0 ]]; then
    echo "$failures check(s) failed"
    docker logs "$server" 2>&1 | tail -20
    exit 1
fi
echo "all checks passed"
