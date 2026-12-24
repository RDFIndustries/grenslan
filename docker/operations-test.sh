#!/usr/bin/env bash
# Operating the built image: configuration backup and restore, the upgrade check, a
# damaged configuration, container replacement and graceful shutdown (AD-414; T-436,
# T-445, T-447).
#
# Usage: docker/operations-test.sh [IMAGE]    (default grenslan:dev)
#
# 1. Backs up a deployment's configuration with `grenslan config backup`, run from the
#    image with the configuration mounted read-only, and an operator's passphrase file.
# 2. Restores it into empty directories with `grenslan config restore --root /`, and
#    checks that the files are those saved, that the image's `check-config` accepts them,
#    and that a container started on them authorizes the same credential and offers the
#    same capabilities as one started on the originals, while an unknown one is refused.
# 3. A damaged archive and a wrong passphrase are reported and write nothing.
# 4. The upgrade check: `check-config` names a file whose config_version the image does
#    not read, and a service started on a damaged configuration reports it and never
#    binds its port.
# 5. Graceful shutdown: `docker stop` during a long document read answers it
#    interrupted, the service exits 0, and a container started again keeps nothing.
# It also checks that the image includes no database server (T-435).
#
# Everything runs on a temporary internal Docker network with no route out, and is
# removed on exit. Prints PASS or FAIL for each check and exits non-zero if any fails.

set -euo pipefail

image=${1:-grenslan:dev}
here=$(cd "$(dirname "$0")" && pwd)
suffix=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
network=grenslan-operations-$suffix
prefix=grenslan-operations-$suffix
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

# as_operator ARGS...: a one-off container of the image as the invoking user, with no network.
as_operator() {
    docker run --rm --network none --user "$(id -u):$(id -g)" --entrypoint grenslan "$@"
}

# The original deployment, created with the image itself.
mkdir -p "$work/original/etc" "$work/original/secrets" "$work/client" "$work/backup"
as_operator -v "$work:/work" "$image" tls new --name grenslan --days 2 --ca-days 3 --output-dir /work/tls >/dev/null
docker run --rm --network none --entrypoint grenslan "$image" credential new > "$work/credential.txt"
token=$(sed -n 's/^token: //p' "$work/credential.txt")
token_sha=$(sed -n 's/^token_sha256: //p' "$work/credential.txt")
cp "$work/tls/server.pem" "$work/original/secrets/grenslan_tls_cert.pem"
cp "$work/tls/server.key" "$work/original/secrets/grenslan_tls_key.pem"
cp "$work/tls/ca.pem" "$work/client/ca.pem"
cp "$here/profile_client.py" "$work/client/"
cp "$here/../examples/profiles/offline.yaml" "$work/original/etc/providers.yaml"
cat > "$work/original/etc/service.yaml" <<EOF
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
    application_id: operations
    token_sha256: "$token_sha"
    permissions: [capabilities_get, artifact_get, upload, document_read, document_find, image_ocr, operation_status]
    delegation: false
security_events: {max_events_per_window: 100, window_seconds: 60}
execution: {max_concurrent_per_application: 8, max_waiting: 32, max_wait_ms: 5000, max_operations: 256, max_operations_per_application: 64, max_retained_bytes: 33554432, operation_lifetime_ms: 600000, cancel_grace_ms: 2000, shutdown_grace_ms: 10000}
EOF
printf 'an operator passphrase for this test\n' > "$work/passphrase"
chmod 0755 "$work" "$work/original" "$work/original/etc" "$work/original/secrets" "$work/client" "$work/backup"
chmod 0600 "$work/passphrase"
chmod 0644 "$work"/original/etc/* "$work"/original/secrets/* "$work"/client/*

docker network create --internal "$network" >/dev/null

# start NAME DEPLOYMENT: the service on the network, with that deployment's files mounted read-only.
start() {
    docker run -d --name "$prefix-$1" --hostname grenslan --network "$network" --network-alias grenslan \
        --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --cap-drop ALL --security-opt no-new-privileges \
        --security-opt "seccomp=$here/seccomp.json" \
        -v "$work/$2/etc:/etc/grenslan:ro" -v "$work/$2/secrets:/run/secrets:ro" "$image" >/dev/null
}

ready() {
    for _ in $(seq 1 120); do
        if docker exec "$prefix-$1" python -I -c 'import socket; socket.create_connection(("127.0.0.1", 8443), 1)' \
            >/dev/null 2>&1; then return 0; fi
        if [[ $(docker inspect -f '{{.State.Running}}' "$prefix-$1") != true ]]; then break; fi
        sleep 1
    done
    return 1
}

# consumer CHECK [TOKEN]: the client in an untrusted probe container.
consumer() {
    docker run --rm --network "$network" --user 20000:20000 --cap-drop ALL --security-opt no-new-privileges \
        -v "$work/client:/client:ro" -e GRENSLAN_URL=https://grenslan:8443 -e TOKEN="${2:-$token}" \
        -e CA=/client/ca.pem --entrypoint python "$image" -I /client/profile_client.py "$1"
}

set +e

# 1. Backup, from the image, with the configuration read-only.
as_operator -v "$work/original/etc:/etc/grenslan:ro" -v "$work/original/secrets:/run/secrets:ro" \
    -v "$work/backup:/backup" -v "$work/passphrase:/passphrase:ro" "$image" \
    config backup --output /backup/config.backup --passphrase-file /passphrase
result $? "config backup writes an archive from the image"
[[ $(stat -c %a "$work/backup/config.backup") == 600 ]]; result $? "the archive is owner-only"
! grep -aq "BEGIN EC PRIVATE KEY\|BEGIN PRIVATE KEY\|$token_sha" "$work/backup/config.backup"
result $? "the archive shows no private key or credential digest"

# 2. Restore into empty directories, as onto a new host.
mkdir -p "$work/restored/etc" "$work/restored/secrets"
chmod 0755 "$work/restored" "$work/restored/etc" "$work/restored/secrets"
as_operator -v "$work/restored/etc:/etc/grenslan" -v "$work/restored/secrets:/run/secrets" \
    -v "$work/backup:/backup:ro" -v "$work/passphrase:/passphrase:ro" "$image" \
    config restore /backup/config.backup --root / --passphrase-file /passphrase >/dev/null
result $? "config restore writes the files back from the image"
diff -r "$work/original" "$work/restored" >/dev/null
result $? "the restored files are the saved ones"
as_operator -v "$work/restored/etc:/etc/grenslan:ro" -v "$work/restored/secrets:/run/secrets:ro" "$image" \
    check-config >/dev/null
result $? "the image's check-config accepts the restored configuration"

start original original
ready original
before=$(consumer capabilities)
docker rm -f "$prefix-original" >/dev/null
start restored restored
ready restored
after=$(consumer capabilities)
[[ -n "$before" && "$before" == "$after" ]]
result $? "a container on the restored configuration authorizes the same credential and offers the same capabilities"
consumer capabilities "unknown-token-$suffix" >/dev/null 2>&1
[[ $? != 0 ]]; result $? "it still refuses an unknown credential"
docker rm -f "$prefix-restored" >/dev/null

# 3. A damaged archive and a wrong passphrase write nothing.
cp "$work/backup/config.backup" "$work/backup/damaged.backup"
printf '\x00' | dd of="$work/backup/damaged.backup" bs=1 seek=300 conv=notrunc status=none
printf 'not the passphrase\n' > "$work/wrong-passphrase"
chmod 0600 "$work/wrong-passphrase"
for case in damaged wrong; do
    archive=/backup/config.backup passphrase=/passphrase
    [[ $case == damaged ]] && archive=/backup/damaged.backup
    [[ $case == wrong ]] && passphrase=/wrong
    mkdir -p "$work/$case/etc" "$work/$case/secrets"
    output=$(as_operator -v "$work/$case/etc:/etc/grenslan" -v "$work/$case/secrets:/run/secrets" \
        -v "$work/backup:/backup:ro" -v "$work/passphrase:/passphrase:ro" -v "$work/wrong-passphrase:/wrong:ro" "$image" \
        config restore "$archive" --root / --passphrase-file "$passphrase" 2>&1)
    status=$?
    label="a damaged archive"
    [[ $case == wrong ]] && label="a wrong passphrase"
    [[ $status != 0 && $output == *"damaged or the passphrase is wrong"* && $(find "$work/$case" -type f | wc -l) == 0 ]]
    result $? "$label is reported and nothing is written"
done

# The image ships no database server, so the mounted configuration is all the state a
# deployment keeps (T-435).
docker run --rm --network none --entrypoint bash "$image" -c '
    ! dpkg-query -W -f "\${Package}\n" | grep -Eiq "postgres|mysql|mariadb"
    ! command -v postgres pg_ctl initdb mysqld mariadbd >/dev/null
    ! /opt/grenslan/venv/bin/python -I -c "import psycopg" 2>/dev/null
    ! /opt/grenslan/venv/bin/python -I -c "import psycopg2" 2>/dev/null'
result $? "the image includes no database server"

# 4. The upgrade check, and a damaged configuration at startup.
mkdir -p "$work/older/etc"
cp -r "$work/original/secrets" "$work/older/secrets"
cp "$work/original/etc/providers.yaml" "$work/older/etc/"
sed 's/^config_version: "1.0"/config_version: "0.9"/' "$work/original/etc/service.yaml" > "$work/older/etc/service.yaml"
chmod 0755 "$work/older" "$work/older/etc"
chmod 0644 "$work/older/etc"/*
output=$(as_operator -v "$work/older/etc:/etc/grenslan:ro" -v "$work/older/secrets:/run/secrets:ro" "$image" \
    check-config 2>&1)
[[ $? != 0 && $output == *"version 0.9 is not one this release reads (1.0)"* ]]
result $? "check-config names a configuration version the image does not read"
head -c 200 "$work/original/etc/service.yaml" > "$work/older/etc/service.yaml"
start damaged older
[[ $(timeout 120 docker wait "$prefix-damaged") == 1 ]]
result $? "a service on a damaged configuration stops before serving"
docker logs "$prefix-damaged" 2>&1 | grep -q "/etc/grenslan/service.yaml"
result $? "and reports the damaged file"
docker rm -f "$prefix-damaged" >/dev/null

# 5. Graceful shutdown during a long read.
start shutdown original
ready shutdown
consumer long-read > "$work/long-read.log" 2>&1 &
reader=$!
for _ in $(seq 1 60); do grep -q "^started" "$work/long-read.log" && break; sleep 1; done
sleep 5
docker stop -t 60 "$prefix-shutdown" >/dev/null
wait $reader
result $? "docker stop answers a document read in progress interrupted"
[[ $(docker inspect -f '{{.State.ExitCode}}' "$prefix-shutdown") == 0 ]]
result $? "the service exits 0"
docker start "$prefix-shutdown" >/dev/null
ready shutdown
[[ $(consumer capabilities) == "$before" ]]
result $? "a container started again serves the same consumer"
docker rm -f "$prefix-shutdown" >/dev/null

echo
if ((failures)); then
    echo "$failures check(s) failed"
    exit 1
fi
echo "all checks passed"
