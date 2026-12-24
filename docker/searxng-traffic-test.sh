#!/usr/bin/env bash
# Network inspection of the bundled SearXNG's outbound traffic (ARCHITECTURE.md §16.6; T-479).
#
# Usage: docker/searxng-traffic-test.sh [IMAGE]    (default grenslan:dev)
#
# Needs a connection to the internet: it runs real searches. Runs the service with the
# connected example profile on Docker's default bridge, and a capture container that shares
# its network namespace and records every packet on its interface (tcpdump; analyzed with
# tshark, both from Debian, in a throwaway image built here). A client inside the service's
# container sends web searches limited to the bundled SearXNG over the loopback interface, so
# the capture holds only what leaves the container. The capture must show:
#
#   - DNS questions only for the hosts the SearXNG network scope lists;
#   - TLS connections only to those hosts (by server name), on port 443, to addresses those
#     names resolved to, and at least one of them, so SearXNG's engines were reached;
#   - no plaintext HTTP, no other UDP than DNS, and the search terms nowhere in clear text.
#
# The two searches are sent SEARCH_PAUSE_SECONDS apart (default 45): live engines refuse a host
# that sends requests quickly. Do not run this test repeatedly in a short time.
#
# Everything is removed on exit. Prints PASS or FAIL for each check and exits non-zero if any
# fails.

set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
profiles="$here/../examples/profiles"
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
prefix=grenslan-traffic-$suffix
inspector=grenslan-traffic-inspector:$suffix
work=$(mktemp -d)
failures=0
# The hosts the connected profile's searxng_engines scope lists.
allowed=(www.bing.com search.yahoo.com www.google.com)
query="lighthouse keepers of the nineteenth century"

cleanup() {
    docker ps -aq --filter "name=$prefix" | xargs -r docker rm -f >/dev/null 2>&1 || true
    docker rmi -f "$inspector" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

result() {
    if [[ $1 == 0 ]]; then echo "PASS  $2"; else echo "FAIL  $2"; failures=$((failures + 1)); fi
}

grenslan() {
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$work:/work" --entrypoint grenslan "$image" "$@"
}

docker build -q -t "$inspector" - >/dev/null <<'EOF'
FROM debian:trixie
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tcpdump tshark \
    && rm -rf /var/lib/apt/lists/*
EOF

mkdir -p "$work/etc" "$work/secrets" "$work/capture"
grenslan tls new --name localhost --days 2 --ca-days 3 --output-dir /work/ingress >/dev/null
docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/credential.txt"
token=$(sed -n 's/^token: //p' "$work/credential.txt")
cp "$work/ingress/server.pem" "$work/secrets/grenslan_tls_cert.pem"
cp "$work/ingress/server.key" "$work/secrets/grenslan_tls_key.pem"
cat > "$work/etc/service.yaml" <<EOF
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
  inspector:
    application_id: inspector
    token_sha256: "$(sed -n 's/^token_sha256: //p' "$work/credential.txt")"
    permissions: [web_search, capabilities_get]
    delegation: false
security_events: {max_events_per_window: 100, window_seconds: 60}
execution: {max_concurrent_per_application: 4, max_waiting: 8, max_wait_ms: 5000, max_operations: 16, max_operations_per_application: 8, max_retained_bytes: 1048576, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
EOF
cp "$work/ingress/ca.pem" "$work/secrets/ca.pem"
find "$work" -type d -exec chmod 0755 {} +
find "$work" -type f -exec chmod 0644 {} +
chmod 0777 "$work/capture"

docker run -d --name "$prefix-service" \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --cap-drop ALL --security-opt no-new-privileges \
    --security-opt "seccomp=$here/seccomp.json" \
    -v "$work/etc/service.yaml:/etc/grenslan/service.yaml:ro" \
    -v "$profiles/connected.yaml:/etc/grenslan/providers.yaml:ro" \
    -v "$work/secrets:/run/secrets:ro" "$image" >/dev/null

set +e

started=1
for _ in $(seq 1 180); do
    if docker exec "$prefix-service" python -I -c 'import socket; socket.create_connection(("127.0.0.1", 8443), 1)' \
        >/dev/null 2>&1; then started=0; break; fi
    [[ $(docker inspect -f '{{.State.Running}}' "$prefix-service") == true ]] || break
    sleep 1
done
[[ $started == 0 ]] || docker logs "$prefix-service" 2>&1 | tail -20
result $started "the service starts with the connected profile"

# Capture from here on: everything the service's namespace sends or receives on its interface.
docker run -d --name "$prefix-capture" --network "container:$prefix-service" \
    --cap-drop ALL --cap-add NET_RAW --cap-add NET_ADMIN -v "$work/capture:/capture" \
    --entrypoint tcpdump "$inspector" -i eth0 -U -n -Z root -w /capture/traffic.pcap >/dev/null
sleep 3

docker exec -e TOKEN="$token" -e QUERY="$query" -e PAUSE="${SEARCH_PAUSE_SECONDS:-45}" "$prefix-service" python -I -c '
import http.client, json, os, ssl, sys, time
context = ssl.create_default_context(cafile="/run/secrets/ca.pem")
answers = []
for page in range(2):
    # Live engines count requests by address and refuse a host that sends them quickly.
    if page:
        time.sleep(float(os.environ["PAUSE"]))
    connection = http.client.HTTPSConnection("localhost", 8443, context=context, timeout=120)
    body = {"query": os.environ["QUERY"], "providers": ["searxng_bundled"], "max_results": 10}
    connection.request("POST", "/api/v1/tools/web_search", body=json.dumps(body),
                       headers={"Authorization": "Bearer " + os.environ["TOKEN"], "Content-Type": "application/json"})
    answers.append(json.loads(connection.getresponse().read()))
statuses = [answer.get("status") for answer in answers]
print("search statuses:", statuses, "results:", [len((a.get("result") or {}).get("results", [])) for a in answers])
for answer in answers:
    for issue in answer.get("issues", []):
        print("issue:", issue.get("code"), issue.get("message", "")[:200])
# Live engines may refuse this host (rate limits, CAPTCHA); what is inspected is that SearXNG reached them.
reached = [
    answer.get("status") in ("completed", "partial")
    or any("upstream engine" in issue.get("message", "") for issue in answer.get("issues", []))
    for answer in answers
]
sys.exit(0 if all(reached) else 1)
' > "$work/search.out" 2>&1
status=$?
sed 's/^/    /' "$work/search.out"
if [[ $status != 0 ]]; then
    docker logs "$prefix-service" 2>&1 | grep -iE "searxng|provider|engine" | grep -v uvicorn.access | tail -15 | sed 's/^/    service: /'
fi
result $status "web searches through the bundled SearXNG are answered with results or the engines' own refusals"

sleep 3
docker logs "$prefix-capture" 2>&1 | tail -3 | sed 's/^/    capture: /'
docker stop -t 5 "$prefix-capture" >/dev/null

# analyze FILTER FIELDS...: one line per matching packet, fields separated by spaces.
analyze() {
    local filter=$1
    shift
    docker run --rm --network none -v "$work/capture:/capture:ro" --entrypoint tshark "$inspector" \
        -r /capture/traffic.pcap -Y "$filter" -T fields -E separator=' ' "${@/#/-e}" 2>/dev/null
}

packets=$(docker run --rm --network none -v "$work/capture:/capture:ro" --entrypoint tshark "$inspector" \
    -r /capture/traffic.pcap -q -z io,stat,0 2>/dev/null | awk '/<>/ {print $6}')
echo "    captured packets: ${packets:-0}"
(( ${packets:-0} > 0 ))
result $? "the capture holds the container's traffic"

names=$(analyze 'dns.flags.response == 0' dns.qry.name | sort -u)
servers=$(analyze 'tls.handshake.type == 1' tls.handshake.extensions_server_name | sort -u)
echo "    DNS questions: $(tr '\n' ' ' <<< "$names")"
echo "    TLS server names: $(tr '\n' ' ' <<< "$servers")"

within() {
    local value
    while read -r value; do
        [[ -z $value ]] && continue
        [[ " ${allowed[*]} " == *" $value "* ]] || { echo "    outside the scope: $value"; return 1; }
    done <<< "$1"
}

within "$names"
result $? "DNS questions name only the hosts SearXNG's network scope lists"
within "$servers" && [[ -n $servers ]]
result $? "TLS connections go only to those hosts, and SearXNG's engines were reached"

resolved=$(analyze 'dns.flags.response == 1' dns.a dns.aaaa | tr ' ,' '\n\n' | sort -u)
outside=$(analyze 'tcp.flags.syn == 1 && tcp.flags.ack == 0' ip.dst ipv6.dst tcp.dstport | while read -r address port; do
    [[ $port == 443 ]] && grep -qxF "$address" <<< "$resolved" || echo "$address:$port"
done)
[[ -z $outside ]] || echo "    unexpected connections: $(tr '\n' ' ' <<< "$outside")"
[[ -z $outside ]]
result $? "every connection is to port 443 of an address those names resolved to"

plaintext=$(analyze 'http.request || (udp && !dns)' frame.number | wc -l)
[[ $plaintext == 0 ]]
result $? "no plaintext HTTP and no UDP other than DNS"

clear=0
for word in lighthouse keepers nineteenth; do
    if docker run --rm --network none -v "$work/capture:/capture:ro" --entrypoint tcpdump "$inspector" \
        -A -r /capture/traffic.pcap 2>/dev/null | grep -qi "$word"; then clear=1; echo "    in clear text: $word"; fi
done
[[ $clear == 0 ]]
result $? "the search terms appear nowhere in clear text"

echo
if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
