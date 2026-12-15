#!/usr/bin/env bash
# Download the source of every Debian package the release image's browser
# stage installs (packages.lock) into OUTDIR and verify each SHA-256 against
# sources.lock. Whoever publishes an image built from this recipe offers these
# files with it (docs/implementation/DEPENDENCIES.md, "Source for bundled
# components").
#
# Any mismatch or download failure stops the script with a non-zero status and
# removes the file. A file already present is kept only if its hash matches;
# otherwise it is removed before it is fetched again, and a download is moved
# into place only once it matches. SHA256SUMS is removed at the start and
# written only on success, alongside copies of both locks.
#
# Usage: fetch-sources.sh OUTDIR [SOURCES_LOCK]
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: $0 OUTDIR [SOURCES_LOCK]" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
out=$1
lock=${2:-$here/sources.lock}
mkdir -p "$out"

# verify FILE SHA256: whether OUTDIR/FILE has that hash.
verify() {
    echo "$2  $1" | (cd "$out" && sha256sum --check --quiet --status -)
}

trap 'rm -f "$out/SHA256SUMS.partial" "$out"/*.part' EXIT
rm -f "$out/SHA256SUMS"
: > "$out/SHA256SUMS.partial"
count=0
while read -r source version name sha url; do
    [[ -z "$source" || "$source" == \#* ]] && continue
    if [[ ! "$name" =~ ^[A-Za-z0-9][A-Za-z0-9_.+~-]*$ ]]; then
        echo "invalid file name in $lock: $name" >&2
        exit 1
    fi
    if [[ ! "$sha" =~ ^[0-9a-f]{64}$ ]]; then
        echo "invalid sha256 in $lock for $name" >&2
        exit 1
    fi
    if [[ ! "$url" =~ ^https://snapshot\.debian\.org/file/[0-9a-f]{40}$ ]]; then
        echo "invalid url in $lock for $name" >&2
        exit 1
    fi
    if [[ -e "$out/$name" ]] && verify "$name" "$sha"; then
        :
    else
        rm -f "$out/$name"
        echo "fetching $name ($source $version)"
        curl --fail --location --silent --show-error --proto '=https' --proto-redir '=https' --tlsv1.2 \
            --output "$out/$name.part" "$url"
        if ! verify "$name.part" "$sha"; then
            echo "hash mismatch for $name; removed" >&2
            exit 1
        fi
        mv "$out/$name.part" "$out/$name"
    fi
    echo "$sha  $name" >> "$out/SHA256SUMS.partial"
    count=$((count + 1))
done < "$lock"
cp "$lock" "$out/sources.lock"
cp "$here/packages.lock" "$out/packages.lock"
mv "$out/SHA256SUMS.partial" "$out/SHA256SUMS"
echo "$count files verified in $out"
