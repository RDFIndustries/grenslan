#!/usr/bin/env bash
# Check the Debian packages the release image installed against packages.lock.
#
# BEFORE is dpkg-query's list from before the install, in lock.py's format.
# Fails, naming each one, when a package was added or changed that the lock
# does not list at that exact version, when a locked package is missing, when
# a package listed in BEFORE is no longer installed, or when an added package
# has no /usr/share/doc/<package>/copyright.
#
# Usage: check-packages.sh BEFORE [LOCK]
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: $0 BEFORE [LOCK]" >&2
    exit 2
fi
before=$1
lock=${2:-$(cd "$(dirname "$0")" && pwd)/packages.lock}
doc=${DEBIAN_DOC_ROOT:-/usr/share/doc}

now=$(dpkg-query -W -f '${Package} ${Version} ${source:Package} ${source:Version}\n' | sort -u)
added=$(comm -13 <(sort -u "$before") <(printf '%s\n' "$now") | sed '/^$/d')
locked=$(grep -v -e '^#' -e '^[[:space:]]*$' "$lock" | tr -s ' ' | sort -u)

status=0
while read -r line; do
    [[ -z "$line" ]] && continue
    echo "installed but not in $(basename "$lock"): $line" >&2
    status=1
done < <(comm -23 <(printf '%s\n' "$added") <(printf '%s\n' "$locked"))
while read -r line; do
    [[ -z "$line" ]] && continue
    echo "in $(basename "$lock") but not installed: $line" >&2
    status=1
done < <(comm -13 <(printf '%s\n' "$added") <(printf '%s\n' "$locked"))
while read -r package; do
    [[ -z "$package" ]] && continue
    echo "removed by the install: $package" >&2
    status=1
done < <(comm -23 <(cut -d ' ' -f 1 "$before" | sed '/^$/d' | sort -u) <(printf '%s\n' "$now" | cut -d ' ' -f 1 | sort -u))
while read -r package _; do
    [[ -z "$package" ]] && continue
    if [[ ! -f "$doc/$package/copyright" ]]; then
        echo "no copyright file for $package ($doc/$package/copyright)" >&2
        status=1
    fi
done <<< "$added"
exit $status
