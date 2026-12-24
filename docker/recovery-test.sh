#!/usr/bin/env bash
# Provider recovery in the image (PROVIDER_CONTRACT.md PC-010; T-525).
#
# Usage: docker/recovery-test.sh [IMAGE]    (default grenslan:dev)
#
# Needs a connection to the internet: it runs real searches. Runs the service with the
# connected example profile and provider checks every 5 s, kills the bundled SearXNG's
# processes inside the container, and expects, with the container never restarted:
#
#   - the service to report the instance unavailable, and a search limited to it to fail;
#   - the service to start SearXNG again by itself, and such a search to be answered again.
#
# Everything is removed on exit. Prints PASS or FAIL for each check and exits non-zero if any
# fails.

set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
profiles="$here/../examples/profiles"
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
name=grenslan-recovery-$suffix
work=$(mktemp -d)
failures=0

cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

result() {
    if [[ $1 == 0 ]]; then echo "PASS  $2"; else echo "FAIL  $2"; failures=$((failures + 1)); fi
}

grenslan() {
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$work:/work" --entrypoint grenslan "$image" "$@"
}

mkdir -p "$work/etc" "$work/secrets"
grenslan tls new --name localhost --days 2 --ca-days 3 --output-dir /work/ingress >/dev/null
docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/credential.txt"
token=$(sed -n 's/^token: //p' "$work/credential.txt")
cp "$work/ingress/server.pem" "$work/secrets/grenslan_tls_cert.pem"
cp "$work/ingress/server.key" "$work/secrets/grenslan_tls_key.pem"
cp "$work/ingress/ca.pem" "$work/secrets/ca.pem"
cat > "$work/etc/service.yaml" <<YAML
config_version: "1.0"
listen: {host: 0.0.0.0, port: 8443}
tls:
  certificate_file: /run/secrets/grenslan_tls_cert.pem
  private_key_file: /run/secrets/grenslan_tls_key.pem
ingress:
  allowed_hosts: [localhost]
  allowed_origins: []
  max_request_bytes: 1048576
  argument_limits: {max_string_chars: 65536, max_array_items: 1000, max_depth: 32}
tools: {profile: basic}
credentials:
  operator:
    application_id: operator
    token_sha256: "$(sed -n 's/^token_sha256: //p' "$work/credential.txt")"
    permissions: [web_search, capabilities_get]
    delegation: false
security_events: {max_events_per_window: 100, window_seconds: 60}
execution: {max_concurrent_per_application: 4, max_waiting: 8, max_wait_ms: 5000, max_operations: 16, max_operations_per_application: 8, max_retained_bytes: 1048576, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
YAML
{ cat "$profiles/connected.yaml"; printf 'health: {check_interval_ms: 5000}\n'; } > "$work/etc/providers.yaml"
find "$work" -type d -exec chmod 0755 {} +
find "$work" -type f -exec chmod 0644 {} +

docker run -d --name "$name" \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --cap-drop ALL --security-opt no-new-privileges \
    --security-opt "seccomp=$here/seccomp.json" \
    -v "$work/etc/service.yaml:/etc/grenslan/service.yaml:ro" \
    -v "$work/etc/providers.yaml:/etc/grenslan/providers.yaml:ro" \
    -v "$work/secrets:/run/secrets:ro" "$image" >/dev/null

set +e

# logged PATTERN SECONDS: wait until the service's log has a line matching PATTERN.
logged() {
    for _ in $(seq 1 "$2"); do
        docker logs "$name" 2>&1 | grep -qE "$1" && return 0
        sleep 1
    done
    return 1
}

# search: 0 when a search limited to the bundled SearXNG is answered with results or the engines' own
# refusals, 1 when the instance does not serve it.
search() {
    docker exec -e TOKEN="$token" "$name" python -I -c '
import http.client, json, os, ssl, sys
context = ssl.create_default_context(cafile="/run/secrets/ca.pem")
connection = http.client.HTTPSConnection("localhost", 8443, context=context, timeout=120)
body = {"query": "lighthouse keepers", "providers": ["searxng_bundled"], "max_results": 5}
connection.request("POST", "/api/v1/tools/web_search", body=json.dumps(body),
                   headers={"Authorization": "Bearer " + os.environ["TOKEN"], "Content-Type": "application/json"})
answer = json.loads(connection.getresponse().read())
issues = [(issue.get("code"), issue.get("message", "")[:160]) for issue in answer.get("issues", [])]
print("    search:", answer.get("status"), issues)
# Live engines may refuse this host (rate limits, CAPTCHA); what matters is that SearXNG was asked.
served = answer.get("status") in ("completed", "partial") or any("upstream engine" in m for _, m in issues)
sys.exit(0 if served else 1)
'
}

started=1
for _ in $(seq 1 180); do
    if docker exec "$name" python -I -c 'import socket; socket.create_connection(("127.0.0.1", 8443), 1)' \
        >/dev/null 2>&1; then started=0; break; fi
    [[ $(docker inspect -f '{{.State.Running}}' "$name") == true ]] || break
    sleep 1
done
[[ $started == 0 ]] || docker logs "$name" 2>&1 | tail -20
result $started "the service starts with the connected profile"

search
result $? "a search through the bundled SearXNG is answered before the failure"

docker exec "$name" python -I -c '
import os, signal
killed = 0
for entry in os.listdir("/proc"):
    if not entry.isdigit() or int(entry) == os.getpid():
        continue
    try:
        with open(f"/proc/{entry}/cmdline", "rb") as file:
            command = file.read()
    except OSError:
        continue
    if b"searx.webapp" in command or b"granian" in command:
        try:
            os.kill(int(entry), signal.SIGKILL)
            killed += 1
        except OSError:
            pass
print("    killed SearXNG processes:", killed)
raise SystemExit(0 if killed else 1)
'
result $? "the bundled SearXNG's processes are killed inside the container"

logged 'provider searxng_bundled: (ready|degraded) -> unavailable' 60
result $? "the service reports the instance unavailable within its check interval"

if search; then status=1; else status=0; fi
result $status "a search limited to the instance fails while it is unavailable"

logged 'provider searxng_bundled: (serving again|unavailable -> (ready|degraded))' 120
status=$?
[[ $status == 0 ]] || docker logs "$name" 2>&1 | grep -i provider | tail -15 | sed 's/^/    service: /'
result $status "the service starts SearXNG again by itself"

search
result $? "a search through the bundled SearXNG is answered again"

[[ $(docker inspect -f '{{.RestartCount}} {{.State.Running}}' "$name") == "0 true" ]]
result $? "the container was never restarted"

docker logs "$name" 2>&1 | grep -E 'provider searxng_bundled' | sed 's/^/    service: /'

if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
