#!/usr/bin/env bash
#
# Turn a snapshot directory into release assets.
#
# A GitHub release asset may not exceed 2 GB and a country's index is larger
# than that, so what gets published is a tar split into parts, with the
# checksums that let a consumer know they reassembled it correctly. Nothing
# here talks to GitHub: it writes files and prints the release notes to go
# with them.
#
#   scripts/pack-snapshot.sh pl-2026-09-24
#
set -euo pipefail

SNAPSHOT=${1:-}
if [ -z "$SNAPSHOT" ]; then
    echo "usage: $0 <snapshot-name> [source-dir] [output-dir]" >&2
    exit 2
fi

# A published snapshot is named <country>-<date> and lives in a directory
# named for that country; that is the convention the export command follows.
# everything before the date: pl-2026-09-24 is in pl, a state's
# us-ca-2026-10-18 in us-ca
SOURCE=${2:-local/snapshots/${SNAPSHOT%-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]}}
OUTPUT=${3:-dist/snapshots/$SNAPSHOT}

# 1.9 GB, leaving room under GitHub's 2 GB limit for nothing in particular --
# the limit is on the asset, and a part that lands exactly on it is a bad bet.
PART_SIZE=${PART_SIZE:-1900M}

if [ ! -d "$SOURCE" ]; then
    echo "no such directory: $SOURCE" >&2
    echo "pass the snapshot directory as the second argument if it is elsewhere" >&2
    exit 1
fi

# The repository manifest lists every snapshot in the directory. Publishing a
# directory that holds two of them ships both, and a consumer who wanted one
# country gets a manifest announcing another whose files they did not ask for.
python3 - "$SOURCE" "$SNAPSHOT" <<'PY'
import glob, json, os, sys

source, wanted = sys.argv[1], sys.argv[2]
def generation(path):
    # index-10 is newer than index-3, and sorts before it as text
    suffix = os.path.basename(path).split('-', 1)[1]
    return int(suffix) if suffix.isdigit() else -1


manifests = [p for p in glob.glob(os.path.join(source, 'index-*')) if generation(p) >= 0]
if not manifests:
    sys.exit('{} is not a snapshot repository: no index-N manifest'.format(source))

latest = max(manifests, key=generation)
held = json.load(open(latest)).get('snapshots') or []
names = [s.get('name') for s in held]
if wanted not in names:
    sys.exit('{} holds {}, not {}'.format(source, ', '.join(names) or 'nothing', wanted))
if len(names) > 1:
    sys.exit(
        '{} holds {} snapshots: {}. Publishing it publishes all of them. '
        'Snapshot one country per directory.'.format(source, len(names), ', '.join(names)))
# 1 is SUCCESS in the manifest (0 in progress, 2 failed, 3 partial): another
# cannot be restored, and packed, its database would be dropped after it
state = held[names.index(wanted)].get('state')
if state is not None and state != 1:
    sys.exit('{} is not a whole snapshot (its state in {} is {}, not 1, SUCCESS): it is not packed'.format(
        wanted, os.path.basename(latest), state))
PY

# The registers its country's import adds addresses from besides OSM
# (registries), credited as their licence asks: by the country, and never
# left out unsaid -- a pack that cannot tell is not packed, and
# before the minutes of packing it.
COUNTRY_TOKEN=${SNAPSHOT%-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]}
if [ -z "${PYTHON:-}" ] && [ -x .venv/bin/python ]; then PYTHON=.venv/bin/python; fi
# GeoDjango's libraries, from the wheels where the system has none: Django
# opens them to name the importers, as repair-packs.sh does
WHEELS=$("${PYTHON:-python3}" -c "import sysconfig; print(sysconfig.get_paths()['purelib'])" 2>/dev/null || true)
if [ -n "$WHEELS" ] && ! ldconfig -p 2>/dev/null | grep -q 'libgdal\.so'; then
    export GDAL_LIBRARY_PATH=${GDAL_LIBRARY_PATH:-$(ls "$WHEELS"/pyogrio.libs/libgdal*.so* 2>/dev/null | head -1)}
    export GEOS_LIBRARY_PATH=${GEOS_LIBRARY_PATH:-$(ls "$WHEELS"/shapely.libs/libgeos_c*.so* 2>/dev/null | head -1)}
    export LD_LIBRARY_PATH=$WHEELS/shapely.libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
fi
PARENT=$(dirname "$SOURCE")
NAME=$(basename "$SOURCE")
# The pack's NOTICE: OSM's attribution, and each register's credit, licence,
# data and their date, as their licences ask. Inside the pack, where it is
# unpacked, and beside its parts; written here and not in the snapshot's
# directory, which is the cluster's. One the directory holds, of a pack
# unpacked there, is left out of the tar
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
REGISTERS=$(DJANGO_SETTINGS_MODULE=${DJANGO_SETTINGS_MODULE:-local.settings} "${PYTHON:-python3}" -c 'import sys, django; django.setup()
from django_osm_locations.registries import credited, notice, snapshot_registries
token, name, out = sys.argv[1:4]
# what its snapshot says of its registers, in the cluster it was exported to
try:
    found = snapshot_registries(token, name)
except Exception as exc:
    found = None
    print("{}: its registers could not be read from the cluster ({}), credited by its country, "
          "with no dates".format(name, exc), file=sys.stderr)
else:
    if found is None:
        print("{}: its snapshot does not say which registers its houses come from, credited by "
              "its country, with no dates".format(name), file=sys.stderr)
text = notice(token, name, found)
with open(out, "w", encoding="utf-8") as file:
    file.write(text)
print(credited(token, found))' "$COUNTRY_TOKEN" "$SNAPSHOT" "$STAGE/NOTICE") || {
    echo "could not tell which registers $COUNTRY_TOKEN's addresses come from, or write its NOTICE:" >&2
    echo "run it with the PYTHON of the checkout that built it" >&2
    exit 1
}

rm -rf "$OUTPUT"
mkdir -p "$OUTPUT"

echo "packing $SOURCE"
tar -C "$PARENT" --exclude="$NAME/NOTICE" -cf - "$NAME" -C "$STAGE" NOTICE \
        --transform "s,^NOTICE\$,$NAME/NOTICE," \
    | gzip -6 \
    | split -b "$PART_SIZE" -d -a 2 - "$OUTPUT/$SNAPSHOT.tar.gz.part"

( cd "$OUTPUT" && sha256sum "$SNAPSHOT".tar.gz.part* > SHA256SUMS )
cp "$STAGE/NOTICE" "$OUTPUT/NOTICE"

# What built it, for the notes: the same code that exported it, as the pack's
# own metadata says (locations_import_snapshot --list shows that too).
BUILT=$("${PYTHON:-python3}" -c 'import django_osm_locations as p; print("Built with django-osm-locations {}; needs django-osm-locations {} or later to load.".format(p.__version__, p.PACKS_LOAD_WITH))' 2>/dev/null || true)

echo
du -ch "$OUTPUT/$SNAPSHOT".tar.gz.part* | tail -1
echo "assets in $OUTPUT"
echo
echo "--- release notes ---"
cat <<NOTES
OpenSearch snapshot of the $NAME index, ready to restore. No OSM extract, no
import, no PostGIS.
${BUILT:+
$BUILT
}
Download every part, check them, and restore:

    sha256sum -c SHA256SUMS
    mkdir -p local/snapshots
    cat $SNAPSHOT.tar.gz.part* | tar -xzf - -C local/snapshots
    make load-snapshot $SNAPSHOT

Countries merge: load another one afterwards and both are searched together.

Derived from OpenStreetMap data and published under the Open Database
License. © OpenStreetMap contributors.${REGISTERS:+
$REGISTERS}

NOTICE, beside the parts and inside the pack, gives the licences and credits
of its data.
NOTES
