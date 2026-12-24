#!/usr/bin/env bash
# The consumer CLI in the built image, as a client of another container's service
# (docs/implementation/CLIENTS.md; T-385, T-483, T-502).
#
# Usage: docker/client-test.sh [IMAGE]    (default grenslan:dev)
#
# Starts the service from IMAGE with the offline profile, then runs the image's own
# `grenslan` consumer commands from a separate, unprivileged container on a temporary
# internal network, with a client file and an owner-only token file. Checks that:
#   - `grenslan tools` lists the credential's tools;
#   - an uploaded PDF is read with `grenslan call document_read`;
#   - `grenslan artifact get` writes exactly the uploaded bytes and
#     `grenslan artifact release` releases the artifact;
#   - a client trusting another CA, and one given an http:// URL, get no answer and
#     exit 3, with no fallback;
#   - the token appears in no output.
# Removes everything on exit. Prints PASS or FAIL for each check.

set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
network=grenslan-client-$suffix
prefix=grenslan-client-$suffix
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

as_me() {
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$work:/work" --entrypoint "$@"
}

mkdir -p "$work/etc" "$work/secrets" "$work/client"
as_me grenslan "$image" tls new --name grenslan --days 2 --ca-days 3 --output-dir /work/tls >/dev/null 2>&1
as_me grenslan "$image" tls new --name grenslan --days 2 --ca-days 3 --output-dir /work/stranger >/dev/null 2>&1
docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/credential.txt" 2>/dev/null
token=$(sed -n 's/^token: //p' "$work/credential.txt")
token_sha=$(sed -n 's/^token_sha256: //p' "$work/credential.txt")
cp "$work/tls/server.pem" "$work/secrets/grenslan_tls_cert.pem"
cp "$work/tls/server.key" "$work/secrets/grenslan_tls_key.pem"
cp "$work/tls/ca.pem" "$work/client/ca.pem"
cp "$work/stranger/ca.pem" "$work/client/stranger.pem"
printf '%s\n' "$token" > "$work/client/token"
cp "$here/../examples/profiles/offline.yaml" "$work/etc/providers.yaml"
cat > "$work/etc/service.yaml" <<EOF
config_version: "1.0"
listen: {host: 0.0.0.0, port: 8443}
tls:
  certificate_file: /run/secrets/grenslan_tls_cert.pem
  private_key_file: /run/secrets/grenslan_tls_key.pem
ingress:
  allowed_hosts: [grenslan]
  allowed_origins: []
  max_request_bytes: 33554432
  argument_limits: {max_string_chars: 65536, max_array_items: 1000, max_depth: 32}
tools: {profile: full}
credentials:
  consumer:
    application_id: clients
    token_sha256: "$token_sha"
    permissions: [capabilities_get, upload, artifact_get, artifact_release, document_read]
    delegation: false
security_events: {max_events_per_window: 100, window_seconds: 60}
execution: {max_concurrent_per_application: 8, max_waiting: 32, max_wait_ms: 5000, max_operations: 256, max_operations_per_application: 64, max_retained_bytes: 33554432, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
EOF
cat > "$work/client/client.toml" <<EOF
[profiles.default]
url = "https://grenslan:8443"
ca_file = "/client/ca.pem"
token_file = "/client/token"

[profiles.stranger]
url = "https://grenslan:8443"
ca_file = "/client/stranger.pem"
token_file = "/client/token"

[profiles.plain]
url = "http://grenslan:8443"
token_file = "/client/token"
EOF
# The probe runs as uid 20000, which must own the token file it reads.
chmod 0755 "$work" "$work/etc" "$work/secrets"
chmod 0777 "$work/client"
chmod 0644 "$work"/etc/* "$work"/secrets/* "$work/client/ca.pem" "$work/client/stranger.pem" "$work/client/client.toml"
docker run --rm --network none --user 0:0 -v "$work/client:/client" --entrypoint bash "$image" \
    -c 'chown 20000:20000 /client/token && chmod 0600 /client/token'

docker network create --internal "$network" >/dev/null
docker run -d --name "$prefix-service" --hostname grenslan --network "$network" --network-alias grenslan \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --cap-drop ALL --security-opt no-new-privileges \
    --security-opt "seccomp=$here/seccomp.json" \
    -v "$work/etc:/etc/grenslan:ro" -v "$work/secrets:/run/secrets:ro" "$image" >/dev/null
for _ in $(seq 1 120); do
    docker exec "$prefix-service" python -I -c 'import socket; socket.create_connection(("127.0.0.1", 8443), 1)' \
        >/dev/null 2>&1 && break
    sleep 1
done

# consumer ARGS...: the image's grenslan command in an unprivileged probe container.
consumer() {
    docker run --rm --network "$network" --user 20000:20000 --cap-drop ALL --security-opt no-new-privileges \
        -v "$work/client:/client" -e GRENSLAN_CLIENT_CONFIG=/client/client.toml -w /client \
        --entrypoint grenslan "$image" "$@"
}

set +e
consumer tools > "$work/tools.json" 2> "$work/tools.err"
status=$?
python3 -c 'import json, sys; names = {c["name"] for c in json.load(open(sys.argv[1]))["result"]["capabilities"]}; sys.exit(0 if {"document_read", "upload"} <= names else 1)' "$work/tools.json"
[[ $status == 0 && $? == 0 ]]; result $? "grenslan tools lists the credential's tools"

docker run --rm --network none --user 20000:20000 -v "$work/client:/client" --entrypoint python "$image" -I -c '
import pymupdf
document = pymupdf.open()
document.new_page().insert_text((72, 100), "Client report: every reading in range.", fontsize=14)
document.save("/client/report.pdf")'
consumer upload /client/report.pdf > "$work/upload.json" 2>&1
uri=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["artifact"]["uri"])' "$work/upload.json")
result $? "grenslan upload stores the file"
consumer call document_read "{\"artifact_uri\": \"$uri\"}" > "$work/read.json" 2>&1
[[ $? == 0 ]] && grep -q "every reading in range" "$work/read.json"
result $? "grenslan call document_read reads it"
consumer artifact get "$uri" --output /client/copy.pdf > "$work/get.json" 2>&1 \
    && docker run --rm --network none --user 20000:20000 -v "$work/client:/client" --entrypoint bash "$image" \
        -c 'cmp -s /client/report.pdf /client/copy.pdf && [[ $(stat -c %a /client/copy.pdf) == 600 ]]'
status=$?
[[ $status == 0 ]] || cat "$work/get.json"
result $status "grenslan artifact get writes exactly the uploaded bytes, owner-only"
consumer artifact release "$uri" > "$work/release.json" 2>&1
result $? "grenslan artifact release releases it"

for name in stranger plain; do
    consumer tools --profile "$name" > "$work/$name.out" 2> "$work/$name.err"
    [[ $? == 3 && ! -s "$work/$name.out" ]]
    result $? "a $name profile gets no answer and no fallback"
done
! grep -rqF "$token" "$work"/*.json "$work"/*.err "$work"/*.out
result $? "the token appears in no output"

echo
if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
