#!/usr/bin/env bash
# pack_check_ci.sh <old pack> <new pack> <check dir>: what .github/workflows/pack-check.yml runs.
#
# Each pack in turn, the old one first, as the queue's judge does: it draws the
# sample and the new one is asked the same. A pack is downloaded from its
# release a part at a time into tar (one part on disk at once, checked against
# SHA256SUMS before it is read), restored, its unpacked repository deleted once
# restored, asked the API check twice, and deleted. The first pass warms the
# cluster's JVM and caches, and is not kept: a fresh cluster's first answers
# are its slowest, and the old pack would be measured cold and the new one
# warm. The pass kept asks only the samples, drawn by the old pack's warm pass,
# so the two packs' measured passes ask the same things the same way.
#
# A pack's times judge nothing where its answers are not whole, and a search
# whose shards failed answers 200 with what the others found, fast. So the
# script fails -- and the old release is kept -- when a restore is not green
# in 30 minutes, or when the cluster turned a search away (the search thread
# pool's rejections) or a circuit breaker tripped during a measured pass.
# The cluster on $OPENSEARCH reads $SNAPSHOTS as /snapshots; Django is
# configured by DJANGO_SETTINGS_MODULE.
set -euo pipefail
OLD=$1 NEW=$2 DIR=$3
REPO=${REPO:-lechup/django-osm-locations}
OPENSEARCH=${OPENSEARCH:-http://localhost:59201}
SNAPSHOTS=${SNAPSHOTS:-/mnt/snapshots}
DOWNLOADS=${DOWNLOADS:-/mnt/downloads}
# a run of its own: the checks append, and the old pack replays samples found there
rm -rf "${DIR:?}"
mkdir -p "$DIR"
# the token handed to gh alone, and out of the environment Django and the
# package's dependencies inherit: tidiness, not a wall -- this shell's own
# /proc/<pid>/environ still holds it for the same user (contents:read only)
TOKEN=${GH_TOKEN:-}
unset GH_TOKEN
gh_() { GH_TOKEN=$TOKEN gh "$@"; }

step() { echo "=== $* $(date -u '+%F %T') UTC"; }
iso_of() { echo "${1%-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]}"; }
room() { df -h / "$SNAPSHOTS" | tail -n +2; }

refused() {  # the searches the cluster turned away and the breakers it tripped, so far, as one number
    curl -fsS "$OPENSEARCH/_nodes/stats/breaker,thread_pool?filter_path=nodes.*.thread_pool.search.rejected,nodes.*.breakers.*.tripped" |
        python3 -I -c 'import json, sys
total = 0
for node in json.load(sys.stdin).get("nodes", {}).values():
    total += node.get("thread_pool", {}).get("search", {}).get("rejected", 0)
    total += sum(b.get("tripped", 0) for b in node.get("breakers", {}).values())
print(total)'
}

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
    gh_ release download "$pack" -R "$REPO" -p SHA256SUMS -D "$dl" --clobber
    step "$pack: $(awk '$2 ~ /\.part[0-9]+$/' "$dl/SHA256SUMS" | wc -l) parts"
    for part in $(awk '$2 ~ /\.part[0-9]+$/ {print $2}' "$dl/SHA256SUMS" | sort); do
        # stdout is the stream tar reads: nothing else goes there
        gh_ release download "$pack" -R "$REPO" -p "$part" -D "$dl" --clobber >&2
        (cd "$dl" && awk -v p="$part" '$2 == p' SHA256SUMS | sha256sum --quiet -c - >&2)
        cat "$dl/$part"
        rm "$dl/$part"
    done | tar -xzf - -C "$SNAPSHOTS"
    # unpacked as this user, written to by the cluster's (it verifies a
    # repository by writing into it when it is registered)
    chmod -R a+rwX "${SNAPSHOTS:?}/$iso"
    room
    step "$pack: restoring"
    python -m django locations_import_snapshot "$pack"
    local health=
    for _ in $(seq 1 180); do
        health=$(curl -fsS "$OPENSEARCH/_cluster/health/locations-*?filter_path=status" || true)
        [[ $health == *green* ]] && break
        sleep 10
    done
    curl -fsS "$OPENSEARCH/_cat/indices/locations-*?h=index,health,docs.count,store.size&v"
    if [[ $health != *green* ]]; then
        # a shard not there, and what it holds is not answered: fast, and partial
        curl -fsS "$OPENSEARCH/_cat/shards/locations-*?h=index,shard,prirep,state,unassigned.reason&v" | grep -v STARTED || true
        echo "$pack: not green after 30 minutes (${health:-no answer}): its answers would be partial" >&2
        exit 1
    fi
    # restored: the repository is not read again, and its room is the next pack's
    forget "$iso"
    room
}

check() {  # check <pack> <old|new>
    local iso warm=$DIR/warm-$2
    iso=$(iso_of "$1")
    restore "$1"
    mkdir -p "$warm"
    # what the measured pass will ask: the samples, once the old pack drew them
    cp "$DIR"/samples-*.json "$warm"/ 2>/dev/null || true
    step "$1: a pass to warm the cluster, not kept"
    python -m django locations_check_pack "$iso" "$2" --only api --dir "$warm" >/dev/null
    cp "$warm"/samples-*.json "$DIR"/
    step "$1: the API check"
    local before after
    before=$(refused)
    python -m django locations_check_pack "$iso" "$2" --only api --dir "$DIR"
    after=$(refused)
    if [ "$after" -gt "$before" ]; then
        echo "$1: the cluster turned away searches or tripped a breaker $((after - before)) times in its check: its times judge nothing" >&2
        exit 1
    fi
    wipe "$iso"
}

room
check "$OLD" old
check "$NEW" new
step "done"
