# Published packs

Building a country from scratch costs hours: downloading the extract,
importing it, clipping borders to the coastline, recalculating slugs and
ancestry, and indexing (see [Measurements](development.md#building-and-loading)).
If all you want is to search, a published pack skips every step of it. A pack
is an OpenSearch snapshot of one country's indexes; restored into a cluster,
it serves the [API](api.md) with no OSM extract, no import and no rows in
PostGIS.

The short way to load one is the [quick start](../README.md#quick-start-serve-a-published-pack);
this page is the long way, and the way a pack is made, checked and published.

## The pack index

The [pack index](https://github.com/lechup/django-osm-locations/releases/tag/packs)
lists every published pack: the day it was built, the version of this package
that built it, the oldest version that can load it, and its size. A pack is
deleted, release and tag, once a newer one of its country is published, so
the index is the current pack of each country; one still up beside its
successor is listed apart. `packs.json` on the same release holds it as data,
with a short `quality` for each pack that was checked, and `history.jsonl` a
line for every pack it has listed, with its `quality.json`. A pack's release
is deleted when it is replaced; its line stays, so what every published pack
measured can be compared with any other, across versions of this package.

Every pack is a release of its own, tagged `<iso>-<date>`: `pl-2026-12-22` is
Poland's pack built that day, from OpenStreetMap extracts no newer: the
build uses whatever extracts are already downloaded (see
[Updating to newer OSM data](building.md#updating-to-newer-osm-data)). `<iso>` is the country's ISO
3166-1 alpha-2 code in lower case, or `us-<state>` for a state of the United
States (see [Countries packed in parts](#countries-packed-in-parts)).

## What a pack contains

A pack's release has:

| Asset | What it is |
|---|---|
| `<iso>-<date>.tar.gz.part00`, `part01`, … | one gzipped tar, split into parts of 1900 MiB, as a GitHub release asset may not exceed 2 GB and a large country is bigger than that |
| `SHA256SUMS` | the checksums of the parts |
| `quality.json` | what the [check](#checking-a-pack) measured of it, where it was checked |

The tar holds one directory, `<iso>/`, and that directory is an OpenSearch
filesystem snapshot repository with one snapshot in it, named as the release
is. The snapshot holds the country's indexes, one per location type:
`locations-places-pl-<stamp>` and so on (a state of the United States has no
country index; see [below](#countries-packed-in-parts)). Each index is merged
into one segment before it is snapshotted, with no deleted document left in
it: a document written again after indexing stays in its old segment,
deleted, and still counts in the term statistics the scores are built from.

From 0.2.4 the snapshot also records what made it: the package, its version,
the oldest version that can load it, and the commit it was built from (and
whether the working tree differed from it).

Each country is a directory of its own, and that is not tidiness. A
filesystem repository keeps one manifest at its root naming every snapshot in
it, so two countries in one repository are not two downloads: no subset of
that directory restores either one alone.

## Loading a pack

### Download, check, unpack

```bash
gh release download pl-2026-12-22 -R lechup/django-osm-locations -D downloads/pl-2026-12-22
cd downloads/pl-2026-12-22
sha256sum -c SHA256SUMS                                   # check what you downloaded
sudo rm -rf /srv/snapshots/pl                             # an older pack of the country, if any
cat pl-2026-12-22.tar.gz.part* | sudo tar -xzf - -C /srv/snapshots   # unpacks /srv/snapshots/pl
sudo chown -R 1000:1000 /srv/snapshots/pl                 # OpenSearch's uid: it writes there
```

A newer pack of a country goes into an empty directory, not over the older
one. A repository is read from the highest `index-N` it holds, and an older
pack's can be the higher — one repaired in place is — so the newer pack would
be in the directory and not found. What the older pack restored stays
searchable without its directory.

OpenSearch writes into the repository when it registers it (it verifies the
directory with test files), so the unpacked directory must be writable by the
uid it runs as, 1000 in the official image. Where it is not, registering fails
with an error that reads as `path.repo` missing.

The pack name is an example; take the current one from the
[pack index](#the-pack-index). Any HTTP client does instead of `gh`: the
assets are at
`https://github.com/lechup/django-osm-locations/releases/download/<pack>/<asset>`.

### Where the cluster reads snapshots

OpenSearch reads snapshots only under a directory named in its own
configuration before it starts, `path.repo`; it will not take a directory at
call time. The loader looks under `/snapshots` by default (`--root`), so the
cluster needs `path.repo: /snapshots`, and the directory you unpacked into
has to be that directory as the cluster sees it — in a container, a bind
mount of `/srv/snapshots` on `/snapshots`. `docker-compose.local.yml` does
this with `./local/snapshots`.

The pack then lies at `<root>/<iso>`, and the loader takes the directory name
from the pack's name: `pl-2026-12-22` is in `pl`, a state's `us-ca-2026-10-18`
in `us-ca`. `--in <directory>` overrides it if you unpacked somewhere else.

### What loading does

```bash
python manage.py locations_import_snapshot pl-2026-12-22   # that pack
python manage.py locations_import_snapshot pl              # undated: the newest unpacked in pl
python manage.py locations_import_snapshot --list --in pl  # what that directory holds, and what built it
```

```mermaid
flowchart TD
    A["locations_import_snapshot pl-2026-12-22"] --> B["Register the directory as repository locations-pl"]
    B --> C{"Needs a newer version of this package?"}
    C -->|yes| D["Refused, unless told to ignore the version"]
    C -->|no| E["Restore, renamed to this site's index prefix"]
    E --> F["Wait until every primary shard is back"]
    F --> G["Add the indexes to the aliases"]
    G --> H["Delete the older pack of the same country"]
```

The restore itself is one API call. What the command adds is what that call
does not do: the repository has to be found first, the restore has to be
waited for — the call returns long before the shards are back — aliases are
not restored, and a second country must join the first rather than replace
it.

Loading waits for every shard to be copied back before it touches an alias,
printing its progress once a minute (Germany took about half an hour; see
[Measurements](development.md#building-and-loading)). A newer pack of a country
already loaded replaces the older one only then, so the older one answers
searches until the newer one can. A restore that stalls, on a disk past
OpenSearch's watermark for instance, stops with the cluster's reason and leaves
the aliases as they were. A pack whose indexes are all in the cluster already
is reported as loaded and left alone; one with only some of them is refused
until those are deleted.

In this repository's checkout the same is `make load-snapshot pl-2026-12-22`
(or `pl`, or `us`), with the pack unpacked into `local/snapshots`, and
`make snapshots pl` lists a directory. Those run against the local stack
described in [Development](development.md#two-stacks).

## Versions

Every pack carries the version of this package that built it and the oldest
that can load it, `PACKS_LOAD_WITH` in `django_osm_locations/__init__.py`.
`locations_import_snapshot` prints both, and refuses a pack that needs a newer
version than the one installed; `--ignore-version` loads it regardless, though
what an older reader makes of a newer index is not known -- and leaves out
its indexes of a type this version does not know. Packs made before
0.2.4 say nothing and load as before; every one of them loads with 0.2.0 or
later. A version it cannot read (`latest`) is one it does not know, and is
refused the same way.

A restore makes an index of every name a snapshot holds, so only a pack is
loaded: a snapshot taken whole (`SUCCESS`), all of whose indexes are named as
a pack's are, `<prefix>-<type>-[<token>-]<stamp>`, of the types this version
knows; one of a country no importer of this version makes (`PACK_TOKENS`)
is said, a newer version's country, and loads. One holding any other name is
refused before
anything is restored, the names given: a foreign or crafted one would make
another application's indexes in the cluster, or another site's of a stamp
to come. A pack whose name or directory says a part -- `de-2026-12-20`, a
directory `us-ca` -- holds that part's indexes alone, and its states of
`PACK_TOKENS` (`us` may hold `us-ca`'s), since loading a part replaces the one
loaded before: a
`de` pack of Poland's indexes would replace Poland, and an index of
everything in it would not be replaced by the next `de` pack (the next
replaces a part's indexes by their token). The directory is asked too, since
the snapshot's name is the pack's own. One of all, or of a name of the
operator's own (`eu-...` is no part), holds what was exported;
`locations_export_snapshot` refuses a name the loader would, before it merges
anything -- and indexes it would, of names no pack has or two of a type and
part (a group country built twice) -- and `--any-part` loads one made
before, whatever part it says. A
stamp is a time that is, an hour ahead at most (the clock of the machine
that built it), not one to come, which the cleanup would keep as the newest
build. Of a prefix more than one way -- a newer type's name holding a known
one's, `places-streets` -- a pack is refused, rather than read under the
wrong prefix; a prefix is one OpenSearch allows (`położenia` and `loc@prod`
are), with nothing a terminal would run. Nor is a pack bigger than this
package makes one: of an index of more than one shard (as the index's own
metadata in it says, which is what a restore makes), of two of a type and
part, or of more indexes than this version's types of its every country
could be -- a restore takes its shards from the cluster's limit, which every
other application shares. Only the names checked are restored, without the settings of
where their shards may go and how they recover, blocks, pipelines, hiding,
lifecycle policies, slow logs, what is read at start, the shards a write
waits for, scoring of its own, how shards are stored and their translog --
none of which this package sets -- and with this package's replicas (none):
a crafted pack's would leave the shards unassigned or unopened, the indexes
unwritable, unsearchable, unlisted or deleted, log every search, or run a
scoring script of its own at every search, in the cluster. Its analysis
and its mapping are its own, as they must be -- a pack of an older version
is searched with what it was indexed with, and 0.2, 0.4.0 and 0.4.24 each
analysed text otherwise -- and so are the limits of a search
(`index.max_*`): a crafted pack's analyser, a pattern of its own, would run
at every search of its indexes. Load packs of a source you trust: the
releases of this repository, downloaded with `gh release download` and
checked with `sha256sum -c SHA256SUMS`, as above. What a pack says of itself is printed with
nothing a terminal would run. And one whose indexes did not all go
under an alias, so that it would not be searched, says so and fails, rather
than report the aliases serving.

`PACKS_LOAD_WITH` is raised with any change an older reader would get wrong, a
mapping or the pack's layout. It has been 0.2.0 since the mappings last
changed.

### What an older pack lacks

Loading is one thing and answering as well as a new pack is another. A newer
reader asks for fields an older pack does not have, and finds nothing in them:

| Field | Since | Without it |
|---|---|---|
| `name.words`, `names_all.words`, `place_names` | 0.2.0 | a word typed whole counts no more than a prefix; the city typed is not told from the region named after it |
| `osm.merged_*_ids` | 0.2.0 | old `<name>-<OSM id>` slugs of merged rows are not followed |
| `place_population` | 0.3.0 | streets, districts and addresses do not rank by their town |
| `names['und-Latn']`, `ancestry_latin` | 0.4.5 | names in another script are not found in Latin letters |
| `postal_names` | 0.4.8 | a street is not found by the post town its houses name |
| `former_slugs` | 0.4.22 | a slug an earlier pack gave is not followed |
| `postcodes` | 0.4.28 | a postcode alone, or `?postcode=`, finds the houses only, not their streets, towns and districts |

A pack built before a fix to the recalculation or the mapping can be repaired
without the database it came from: `scripts/repair-packs.sh` restores each
pack in `dist/snapshots` (or those named) into an empty cluster, runs
`locations_repair_ancestry`, `locations_repair_search_fields`,
`locations_repair_addresses`, `locations_repair_slugs` and
`locations_repair_twins` on its live indexes, and packs it again under the
same name; the old pack is kept until the new one's checksums verify. Each
repair finds nothing to do in a pack that has it already. They bring back the
whole-word fields and `place_names`, the ancestry, addresses and twins as the
recalculation now makes them; Latin names, post towns, former slugs and the
postcodes of streets and places need a build. `locations_repair_merged_ids <country> <extract.osm.pbf>` gives a pack
the merged rows' OSM ids, read from the extract it was built from; the script
does not run it. The script needs the local stack's OpenSearch and empties it.

## Several countries, one search

Countries are published separately and merge by alias. Load Poland, then
Denmark, and both sit under the same aliases and are searched as one. That is
an ordinary OpenSearch alias over several indexes, so nothing in the query
layer knows about it.

```mermaid
flowchart LR
    API["the API"] --> AP["alias locations-places"]
    API --> AS["alias locations-streets"]
    AP --> PPL["locations-places-pl-STAMP"]
    AP --> PDK["locations-places-dk-STAMP"]
    AS --> SPL["locations-streets-pl-STAMP"]
    AS --> SDK["locations-streets-dk-STAMP"]
```

The same holds for the other four types. Two things follow, and both matter:

* **Merge by alias, never by reindexing several countries into one index.** A
  document's `_id` is its PostGIS primary key, unique per country and not
  across them, so one country would overwrite the other.
* **An index alone is read-only.** `locations_update` and the
  `locations_recalculate_*` commands all work on PostGIS, which a pack does
  not carry. To update between releases, or to extend the data,
  [build the country](building.md) yourself.

And one warning: `locations_reindex` without `--country` — which is also what
`locations_update`, `make reindex` and `make process` run — rebuilds every type
from the database and would take **every** other index off the aliases, packs
included. It stops instead, naming them, unless `--replace-all` (see
[Rebuilding the index](building.md#rebuilding-the-index)). After one with
`--replace-all`, or a rollback, the pack's indexes stay in the cluster under no
alias, and loading the pack again says so rather than load it: delete every
index of it, as the message names them, and load it again.

## Several sites, one cluster

A pack is restored under the loading site's
`LOCATIONS_OPENSEARCH_INDEX_PREFIX`, not the prefix it was packed under
(`locations`). A site that serves only Germany from the cluster that serves
Poland to another site sets its own prefix, `locations-de`, and loads its pack
there. `locations-places-de-…` comes back as `locations-de-places-de-…`, under
`locations-de-places`. The Polish site's aliases never see it, and a newer
German pack replaces only the older German one.

## Countries packed in parts

The United States is imported, packed and loaded a state at a time: 50
states, the District of Columbia, Puerto Rico and the US Virgin Islands, each a
pack named `us-<postal code>-<date>`, `us-ca-2026-10-18`. A state's pack has
no country index — 53 packs each carrying "United States" with its own
state's border would be 53 countries once loaded together — so the country is
a pack of its own, `us-<date>`, built from the loaded states' borders:

```bash
python manage.py locations_import_snapshot --group us --host-root /srv/snapshots   # every us-* unpacked there, and us
```

That is all loading takes: the `us` pack is the country. Building the country
is for whoever packs the states, and only where no `us` pack is loaded or
unpacked: `locations_build_group_country` puts its country index beside any
under the alias, retiring none — two United States answer — and `--snapshot`
writes into the `us` repository, where a pack unpacked there would then hold
two snapshots, and `pack-snapshot.sh` refuses it.

```bash
python manage.py locations_import_snapshot --group us --host-root /srv/snapshots   # the states only: no us there
python manage.py locations_build_group_country united-states --snapshot          # the country, from the states loaded
```

`--group us` (or the undated name `us`) loads every directory `us` and `us-*`
under `--host-root`, the snapshots root as this machine sees it
(`local/snapshots` by default, as the local stack mounts it). A newer pack of
one state replaces only that state. `locations_build_group_country` indexes
the country document and puts it under the aliases; with `--snapshot` it also
snapshots it as `us-<date>`, ready to pack. A border built from fewer states
is a smaller country, which it says rather than refuses.

## Making a pack

[`make country-db <country>`](building.md#make-country-db) makes the pack at
the end of a build. By hand, from live indexes:

```bash
python manage.py locations_export_snapshot pl --name pl-2026-12-22   # make snapshot ISO=pl names it by the day
./scripts/pack-snapshot.sh pl-2026-12-22                             # make pack pl-2026-12-22
```

`locations_export_snapshot` snapshots what the aliases point at for that
country, after merging each index into one segment, into a repository of its
own under `--root` (`<root>/pl`); without a country it takes everything under
the aliases, which is what a single-country deployment wants. The name
defaults to the country and the date. An older snapshot in that repository is
deleted first, as [the steps by hand](building.md#the-steps-by-hand) say, or the
pack script refuses the directory.

`pack-snapshot.sh <name> [snapshot directory] [output directory]` reads the
snapshot directory as this machine sees it, `local/snapshots/<iso>` unless
given, and writes `dist/snapshots/<name>/` unless given: the parts and
`SHA256SUMS`. It refuses a directory holding more than one snapshot rather than
quietly publishing both, and prints release notes: the commands to load the
pack, the version that built it and the attribution the licence asks for.
Nothing in it talks to GitHub.

## Checking a pack

A new pack of a country is put beside the one it replaces before it is
published: both are restored and asked the same questions. This is the
checkout's way, after `make country-db`, against its local stack, which
mounts `local/snapshots` as `/snapshots` (with `DJANGO_SETTINGS_MODULE=local.settings`).
The cluster holds nothing else while it runs — the counts, the dump and the
answers read the whole aliases, so another country loaded would be counted
with this one — and the checks start from an empty directory, as
`locations_check_pack` adds to its results and reuses a sample it finds:

```bash
make local-up                                                  # country-db stopped its OpenSearch
loaded=$(curl -s '127.0.0.1:59201/_cat/indices/locations-*?h=index' | paste -sd, -)
[ -n "$loaded" ] && curl -s -XDELETE "127.0.0.1:59201/$loaded"     # nothing else loaded
rm -rf check/pl && mkdir -p check/pl/geo
rm -rf local/snapshots/pl                                      # the old pack, downloaded as above
cat downloads/pl-2026-12-17/pl-2026-12-17.tar.gz.part* | tar -xzf - -C local/snapshots
python -m django locations_import_snapshot pl-2026-12-17
python -m django locations_check_pack pl old --dir check/pl    # the old pack loaded: draws the sample
python -m django locations_dump_pack check/pl/geo/pl-2026-12-17.jsonl.gz
rm -rf local/snapshots/pl                                      # the new pack into an empty directory
cat dist/snapshots/pl-2026-12-22/pl-2026-12-22.tar.gz.part* | tar -xzf - -C local/snapshots
python -m django locations_import_snapshot pl-2026-12-22       # replaces it
python -m django locations_check_pack pl new --dir check/pl    # the new one: asked the same
python -m django locations_dump_pack check/pl/geo/pl-2026-12-22.jsonl.gz
python -m django locations_check_geonames cities500.txt check/pl/geo check/pl/geonames.json
cp local/logs/coverage-pl.json local/logs/recalculate-pl.log check/pl/   # written by the build
cp local/logs/build-pl.log check/pl/run.log                    # its output, if kept (below)
python -m django locations_compare_packs pl pl-2026-12-17 pl-2026-12-22 check/pl   # exit 0: publish, 1: hold
```

How long each step of the build took is read from `run.log`, the build's own
output (`make country-db poland 2>&1 | tee local/logs/build-pl.log`), and how
long each phase of the recalculation took from `recalculate-pl.log`, both in
the check directory; without them `quality.json` has no timings.

```mermaid
flowchart TD
    O["Old pack loaded: check_pack old, dump_pack"] --> N["New pack loaded: check_pack new, dump_pack"]
    N --> G["check_geonames over both dumps"]
    G --> J{"compare_packs"}
    J -->|"exit 0: publish"| R["Release by hand"]
    J -->|"exit 1: hold"| H["Read the reasons, then fix or decide"]
    R --> Q["pack_quality.py upload"]
    Q --> V["Download the release, sha256sum -c"]
    V --> D["Delete the replaced release and its tag"]
    D --> I["pack_index.py --publish"]
```

`locations_check_pack` asks the loaded pack every endpoint of the API and a
person's searches in its ten largest cities. The pack checked first draws a
city's districts, streets and addresses into `samples-*.json`; the other is
asked of the same ones, found again by their OSM ids. Poland and seventeen
rich European countries are asked more, written out by hand in `quality/known.py`:
the capital, cities by their other names, districts, streets and addresses
everyone knows there, and the ways people there type an address -- "Str." for
Straße, "1e" for Eerste, a street of Brussels in one of its two languages, the
number before the street in Britain. A new failure among them holds a pack, as
one among the API's other fixed questions does. The API is asked with a
search time limit of 10 s where its own (`LOCATIONS_SEARCH_TIMEOUT`, 2 s by
default) is shorter: an answer cut short at 2 s is what was found in the
time, not what the pack holds, and the build machine's load moves the time it
takes. A longer limit, or none, is kept.

`locations_check_geonames` looks for every town of GeoNames over 1,000 people
(`cities500.txt`, from download.geonames.org/export/dump/) in each pack's dump;
the dumps have to be named `<pack>.jsonl.gz`.
- A town is found under one of its names, as long as it is within 5 km, 10 km from 10,000 people, or inside the border's box. The name is folded:
  - without accents or the dot of St.;
  - with an apostrophe dropped or read as a space;
  - with Sankt and Saint as St;
  - with its words together or apart (Torredelcampo is Torre del Campo);
  - without a leading article (O Porto do Son is Porto do Son).
- A place whose name only begins or ends with a missing town's does not make the town found. It may be the town under a longer name (Caravaca de la Cruz, Stutzheim-Offenheim, Brick Township), or it may be all that is left of a town lost (Ljungby kommun, Komorów-Wieś), and no list of words tells the two apart.
  - Such a place within 1 km, or inside its box with the centre within 5 km, is noted beside the missing town (`longer_name`) for whoever reads the list.
  - It is noted only for towns under 50,000 people, and not where the other words make another place: East Hanover, Wola Wielka, Praha 1, Brno-střed, Metz of Montigny-lès-Metz, Argyll and Bute.
- `quality.json` gives how many of the missing are noted this way (`missing_under_longer_name`). The found share and the namesakes, and so the judge, go by the same name only.

`locations_compare_packs` holds a pack that lost documents, towns or answers
the old one had, or whose regions or municipalities cover less than 99.5% of
the country (`locations_check_coverage`, which the build runs after the clip;
without its report in the directory the pack is held as not measured). It
prints PUBLISH or HOLD with the reasons and writes `quality.json` beside the
checks: counts, GeoNames, the API's failures by area, searches found first
and in the first twenty, coverage, how long each step of the build took -- of
the new pack and of the old -- and the verdict.

### On GitHub's runner

The build machine's load moves the answer times the check records: the same
listing of Germany's 20 million addresses took 2022 ms during the build and
1275 ms the next morning. The `pack-check` workflow asks a pack's API on
GitHub's runner instead, the old pack and the new one in turn on one machine,
and writes their answer times side by side into its summary
(`scripts/pack_latency.py`), the check's files as an artifact.

It fails when the new pack's search p95 is more than 1.5 times the old one's
(`SEARCH_P95_AT_MOST`) and 50 ms slower or more (`SEARCH_P95_MS_ALLOWED`): a
small pack's p95 of 30 to 50 ms moved between 0.66x and 1.15x in seven runs
of Liechtenstein's against itself, and 27 against 41 ms is 1.52x and nothing
anyone would notice. Only search is judged: it is asked hundreds of times
a check, 686 in Germany's, and two runs of one pack gave it 1.00x and 0.90x.
The other endpoints' few answers moved between 0.73x and 1.00x in the first
of those runs, so they are in the table only.

It fails too where it cannot judge the times:

- a check without search times, or the two checks' numbers of search
  answers more than 10% apart;
- a search answered with an error in either check: 500 and up, or not
  answered whole by the cluster (cut at the time limit, some shards failed,
  a request that raised, which the check's client counts). Errors come back
  at other times than whole answers.
- a restore not green in 30 minutes, or, during a measured pass, a search
  the cluster turned away or a circuit breaker tripped: a search whose
  shards failed answers with what the others found.

The two packs must be one country's, the old one not the newer. A pack with
fewer than 20 search answers in either check, where none of the above holds,
passes without its times judged, and says so: the Vatican's 7 are answered in
a few ms. An error, or numbers of answers apart (7 against 6 is), still fail
it, as they do any pack.

It is run once the new pack is public, as a draft is not downloaded by its
tag, and before the release it replaces is deleted: the old release goes only
when the run passes (see Publishing a pack). It sets `LOCATIONS_CHECK_TIMES`,
under which the API check's views send no request again: a request retried
after a 503 or a reset connection would be timed as a whole answer. The
build machine's checks, which judge no times, keep the client's retries.

```sh
gh workflow run pack-check.yml -f old=de-2026-12-14 -f new=de-2026-12-25
gh workflow run pack-check.yml -f old=de-2026-12-25 -f new=de-2026-12-25   # the spread
```

Each pack is downloaded from its release a part at a time into `tar`, checked
against its `SHA256SUMS`, restored and deleted (`scripts/pack_check_ci.sh`).
Each is asked twice: the first pass warms the cluster and is not kept, as a
fresh cluster's first answers are its slowest, and the second asks only the
samples the old pack drew, so both packs are measured warm and asked the
same. Germany's two packs took 37 minutes and 23 GB of the runner's disk.

## Publishing a pack

Nothing in the repository creates a release; that is done by hand, with the
GitHub CLI, once the check passed or a person decided the pack goes out
anyway:

```bash
sed '1,/^--- release notes ---$/d' local/logs/pack-pl.log > notes.md   # what pack-snapshot.sh printed
python3 scripts/pack_quality.py notes check/pl/quality.json >> notes.md   # the checks, as a table
gh release create pl-2026-12-22 dist/snapshots/pl-2026-12-22/* --latest=false \
    --target <commit that built it> --title "Poland · pl-2026-12-22" --notes-file notes.md
python3 scripts/pack_quality.py upload pl-2026-12-22 check/pl/quality.json
gh release download pl-2026-12-22 -D verify/pl-2026-12-22          # what was uploaded ...
(cd verify/pl-2026-12-22 && sha256sum -c SHA256SUMS)               # ... checks: only then
gh workflow run pack-check.yml -f old=pl-2026-12-17 -f new=pl-2026-12-22   # prints the run's URL
gh run watch <run id> --exit-status \
    && gh release delete pl-2026-12-17 --cleanup-tag               # the pack it replaces, once it passed
scripts/pack_index.py --publish                                    # last: the index of what is there
```

- **`--latest=false`**: GitHub makes a new release the Latest unless told
  not to, and the Latest is the code's release, `vX.Y.Z`, not a pack.
- **The tag** is the pack's name, `<iso>-<date>`; `scripts/pack_index.py`
  takes only tags of that shape for packs.
- **The title** is the country's name, ` · `, and the tag: the index names
  the country from it.
- **The target** is the commit that built the pack. The index matches it to
  a version tag to say what built the pack, and otherwise reads "built with
  X" from the notes.
- **The notes** start from what `pack-snapshot.sh` printed (also in
  `local/logs/pack-<iso>.log` after `make country-db`): what the pack is, how
  to load it, and the attribution. The index reads the oldest version that
  loads the pack from a sentence "needs django-osm-locations 0.2.0 or later",
  which the line the script prints holds: "Built with django-osm-locations
  0.4.25; needs django-osm-locations 0.2.0 or later to load." Packs published
  before it named the package there wrote the line by hand.
- **The assets** are the parts and `SHA256SUMS`, then `quality.json`, which
  `pack_quality.py upload` puts on the release. `pack_quality.py users-word`
  marks a `quality.json` as published although the check held it.

`scripts/pack_index.py --publish` then rebuilds `PACKS.md`, `packs.json` and
`history.jsonl` from the releases and puts them on the `packs` release, which
is never marked latest; the history first and alone, as `--clobber` deletes
an asset before it uploads the new one. The copy the last run wrote in
`--out-dir` is merged in: where the `packs` release has no `history.jsonl` it
is where the history starts; with neither, the release there or not, it
stops, and `--history-seed <a copy>` or `--new-history` (the first
publication) says where to start. Both scripts need `gh` signed in, use only the
standard library, and take `--repo` for a repository other than this one.
`scripts/pack_index.py --backfill` writes history lines from the verdicts of
the runs before `quality.json` existed.

Delete the replaced pack, release and tag, only once the new one is up, its
checksums verify and `pack-check` passed on the two. When it fails, the old
release stays beside the new one, which `scripts/pack_index.py` lists as
replaced, until a person decides.

## The data's licence

Published packs are derived from OpenStreetMap and carry ODbL's attribution
and share-alike obligations — see [the licence](../README.md#license). That is
separate from this package's own BSD-3 licence, which covers the code.

Poland's packs hold the houses OSM has not from PRG, the national register of
addresses (see [Addresses from a country's register](data-model.md#addresses-from-a-countrys-register)),
whose data GUGiK gives free of charge and of any licence, for any use; their
release notes name it, "PRG, GUGiK". Finland's hold them from Ryhti, the
register of the Finnish Environment Institute, under CC BY 4.0, which asks
for its credit, "Lähde: Syke Ryhti", with every copy. Switzerland's and
Liechtenstein's hold them from the official directory of building addresses
swisstopo publishes, whose terms ask for the source to be named, "Federal
Office of Topography swisstopo": in a database of many sources, swisstopo in
its list of sources, which the pack's NOTICE is. Austria's hold them from
BEV's address register under CC BY 4.0, whose credit carries the reference
date of its data in every product, "© Österreichisches Adressregister,
Stichtagsdaten vom 01.10.2026": in the NOTICE and the release notes, and no
pack is made where the date cannot be told. Belgium's hold them from
BeST-Address, which the FPS BOSA makes of the three regions' registers under
CC BY 4.0, with each region's own credit beside BOSA's: "Bron: Digitaal
Vlaanderen", which the Flemish model licence asks for; the SPW's words, which
carry the date of its data (BeST's, made of them); and paradigm.brussels',
whose data are CC0, all the same. `pack-snapshot.sh`
names the registers of the pack's country, and packs nothing where it cannot
tell which they are.

Every pack carries a `NOTICE`, inside it, where it is unpacked
(`local/snapshots/<iso>/NOTICE`), and beside its parts as an asset of its own:
OSM's attribution and licence, and for each register the credit its licence
asks for word for word, the licence, where its data are, what was done with
them — only the houses OSM has not added, named as OSM names their street,
and its postcodes given to OSM's houses without one — and the date of its
data. Which registers, and the dates, the snapshot says of its own data:
the import notes the date in the database with the addresses
(`RegistryEdition`), an index built of it carries it in its mapping's
`_meta`, and `locations_export_snapshot` puts in the snapshot's metadata the
registers whose houses its indexes hold, with the date the indexes holding
them carry -- so a pack packed again (`repair-packs.sh`), restored and
snapshotted with no database, says the same; `pack-snapshot.sh` reads them
from the cluster. A snapshot that says nothing of them, exported by an
earlier version or from a cluster that cannot be asked, credits the
registers its country's import adds addresses from, with no date; a
register whose licence asks for the date is not packed without one.
