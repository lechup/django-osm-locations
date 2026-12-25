#!/usr/bin/env bash
# pack_check_ci.sh <old pack> <new pack> <check dir>: what .github/workflows/pack-check.yml runs.
#
# Each pack in turn, the old one first, as the queue's judge does: it draws the
# sample and the new one is asked the same. A pack is downloaded from its
# release a part at a time into tar (one part on disk at once, checked against
# SHA256SUMS before it is read), restored, its unpacked repository deleted once
# restored, asked the API check, and deleted. The cluster on $OPENSEARCH reads
# $SNAPSHOTS as /snapshots; Django is configured by DJANGO_SETTINGS_MODULE.
set -euo pipefail
OLD=$1 NEW=$2 DIR=$3
REPO=${REPO:-lechup/django-osm-locations}
OPENSEARCH=${OPENSEARCH:-http://localhost:59201}
SNAPSHOTS=${SNAPSHOTS:-/mnt/snapshots}
DOWNLOADS=${DOWNLOADS:-/mnt/downloads}
mkdir -p "$DIR"

step() { echo "=== $* $(date -u '+%F %T') UTC"; }
iso_of() { echo "${1%-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]}"; }
room() { df -h / "$SNAPSHOTS" | tail -n +2; }

forget() {  # forget <iso>: its repository, registered and unpacked
    curl -s -XDELETE "$OPENSEARCH/_snapshot/locations-$1" >/dev/null || true
    rm -rf "${SNAPSHOTS:?}/$1"
}

wipe() {  # wipe <iso>: no index of a pack left, nor its repository
    local indexes
    indexes=$(curl -fsS "$OPENSEARCH/_cat/indices/locations-*?h=index" | paste -sd, -)
    if [ -n "$indexes" ]; then
        curl -fsS -XDELETE "$OPENSEARCH/$indexes" >/dev/null
    fi
    forget "$1"
}

restore() {  # restore <pack>
    local pack=$1 iso dl part
    iso=$(iso_of "$pack")
    dl=$DOWNLOADS/$pack
    wipe "$iso"
    mkdir -p "$dl"
    gh release download "$pack" -R "$REPO" -p SHA256SUMS -D "$dl" --clobber
    step "$pack: $(awk '$2 ~ /\.part[0-9]+$/' "$dl/SHA256SUMS" | wc -l) parts"
    for part in $(awk '$2 ~ /\.part[0-9]+$/ {print $2}' "$dl/SHA256SUMS" | sort); do
        # stdout is the stream tar reads: nothing else goes there
        gh release download "$pack" -R "$REPO" -p "$part" -D "$dl" --clobber >&2
        (cd "$dl" && awk -v p="$part" '$2 == p' SHA256SUMS | sha256sum --quiet -c - >&2)
        cat "$dl/$part"
        rm "$dl/$part"
    done | tar -xzf - -C "$SNAPSHOTS"
    room
    step "$pack: restoring"
    python -m django locations_import_snapshot "$pack"
    for _ in $(seq 1 180); do
        curl -fsS "$OPENSEARCH/_cluster/health/locations-*?filter_path=status" | grep -q green && break
        sleep 10
    done
    curl -fsS "$OPENSEARCH/_cat/indices/locations-*?h=index,docs.count,store.size&v"
    # restored: the repository is not read again, and its room is the next pack's
    forget "$iso"
    room
}

check() {  # check <pack> <old|new>
    restore "$1"
    step "$1: the API check"
    python -m django locations_check_pack "$(iso_of "$1")" "$2" --only api --dir "$DIR"
    wipe "$(iso_of "$1")"
}

room
check "$OLD" old
check "$NEW" new
step "done"
