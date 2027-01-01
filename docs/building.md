# Building a country

A [published pack](packs.md) is the quick way to serve a country. Build one
yourself when no pack has the country, when you want newer data than the
latest pack, or when you need the rows in PostGIS (the
[subdomain middleware](data-model.md#subdomain-middleware) does).

While a country is built, PostGIS is the source of truth. The import writes
there and nothing else does; the search index is derived from it. Nothing in
this package deletes rows from the database, and a rebuild of the index that
finds fewer documents than rows refuses to go live rather than quietly serving
less data. What is kept at the end of a build is the pack: `make country-db`
builds each country in a database of its own and drops the database once its
pack verifies, and loading the pack serves the country again.

Commands are shown as a project runs them, `python manage.py <command>`. The
`make` targets are this repository's checkout: they run the same commands as
`python -m django <command>` with `DJANGO_SETTINGS_MODULE=local.settings`,
against the [local stack](development.md#two-stacks).

## What it needs

```bash
pip install 'django-osm-locations[importers,coastline,search]' psycopg2-binary   # or make install, which takes [dev]
```

| Extra | Brings | For |
|---|---|---|
| `importers` | pyosmium, Shapely 2, requests, pyogrio | `locations_import`, `locations_update`, `locations_build_group_country`, Poland's register of addresses |
| `coastline` | pyogrio, with GDAL in its wheel | `locations_load_land_polygons` |
| `search` | opensearch-py | indexing, packing and loading |
| `api` | the `search` extra and Django REST framework | the [API](api.md) |
| `dev` | all of those, psycopg2-binary, pytest and pytest-django | working on this repository |

Parsing is done by [pyosmium](https://osmcode.org/pyosmium/), which ships
binary wheels, so there is no compiler or protobuf toolchain to set up.
GeoDjango needs GDAL and GEOS: system packages, or the copies in the pyogrio
and Shapely wheels, which the Makefile points `GDAL_LIBRARY_PATH` and
`GEOS_LIBRARY_PATH` at when no system GDAL is found. Poland's register is read
faster with `unzip` installed (Info-ZIP's, which unpacks Deflate64), and
without it more slowly.

Extracts are downloaded into `LOCATIONS_DATA_DIR` and the importer's node index
is written under `LOCATIONS_CACHE_DIR`; both default to the project's
`BASE_DIR`, which installed from PyPI is the wrong place for gigabytes.
An extract is downloaded from Geofabrik over https (`--repo` names another
server) into a `.part` of its own, checked against the `.md5` published beside it,
and only then moved into place: an extract that is there is read as it is, so
a cut or corrupt download is not kept, and the old copy stays until the new
one is whole: `--update` needs room for both. One that does not match is
downloaded again once, as the server may have replaced it, or its `.md5`,
meanwhile; a server with no `.md5` (404, 403, 410) is said and trusted. A
replaced extract is a new file in its place: it keeps its mode and group, but
a hard link elsewhere keeps the old copy, and the directory has to be
writable. An extract mounted in place as a file (a container's bind mount of
the file) is refused before it downloads: mount its directory. A run killed
mid-download leaves its `.part`, which the next run on that host deletes; one
it cannot tell is dead (another host's or container's) it names. A
large country needs memory too: see [Memory during large imports](#memory-during-large-imports).

## The coastline, once

OSM administrative boundaries run out to sea, so a coastal border covers water
it has no business covering: Gdańsk is 262 km² of land, and its gmina relation
measures 396. `locations_clip_borders_to_land` trims every border back to the
coastline, which is not in an extract in any usable form, so it is loaded
first:

```bash
make coastline
make clip
```

That downloads `land-polygons-complete-4326` from osmdata.openstreetmap.de
(about 900 MB) into `local/osm_data/coastline/`, and loads it with
`locations_load_land_polygons` into the table `LOCATIONS_LAND_POLYGONS_TABLE`
names (`locations_land` in `local/settings.py`) of the main database. The clip
cuts it into small tiles the first time it runs, `<table>_subdivided`, so run
`make clip` once too, on the main database: with no borders there yet, cutting
the tiles is all it does. Do both before the first `make country-db`: the
template database every country is made from copies both tables from the main
database once, and without the tiles every country cuts them again in its own
database, slowly.

## make country-db

```bash
make country-db poland                 # import ... pack, then drop the database
make country-db poland KEEP_DB=1       # keep the database and the indexes
FROM=recalculate make country-db poland   # resume a kept database
make country-db united-states          # every state, one after another
```

`make country-db` starts the local stack's PostgreSQL alone and runs
`scripts/country-db.sh`, one country from start to finish in a database of its
own:

```mermaid
flowchart TD
    T["Template database: schema and land polygons"] --> D["Database locations_pl, made from the template"]
    D --> I["locations_import"]
    I --> C["locations_clip_borders_to_land"]
    C --> V["locations_check_coverage: a report, stops nothing"]
    V --> R["locations_recalculate_all"]
    R --> X["locations_reindex for the country, with the last pack's slugs"]
    X --> S["locations_dump_slugs into dist/slugs"]
    S --> E["locations_export_snapshot"]
    E --> P["pack-snapshot.sh: parts and SHA256SUMS in dist/snapshots"]
    P --> Z["Checksums verified, then indexes and database dropped"]
```

1. The template, `locations_template`, is made once: migrated, with the land
   polygons copied from the main database (`MAIN_DB`, `locations`). The
   country's database, `locations_<iso>` (`locations_us_ca` for a state), is
   made from it.
2. `locations_import <country>` downloads the extract if it is not in
   `LOCATIONS_DATA_DIR` yet — an extract already there is read as it is — and
   imports it. A country with a register of addresses has it downloaded the
   same way, into `registries/`, and its houses OSM has not added once OSM's
   are written: Poland's PRG, 564 MB, about twenty minutes reading and
   pairing it, with `unzip` installed and 7.3 GB of disk free beside it for
   the while; Finland's Ryhti, 350 MB; Switzerland's directory of building
   addresses, 137 MB, about a minute, and Liechtenstein's, 386 KB; Austria's
   address register, 113 MB, about a minute; Belgium's BeST-Address, a file
   of each region, 231 MB, about two minutes to read, each paired on its own
   (see
   [Addresses from a country's register](data-model.md#addresses-from-a-countrys-register)).
3. `locations_clip_borders_to_land`, then `locations_check_coverage <country>`,
   which writes `local/logs/coverage-<iso>.json`. Its report stops nothing
   here; whoever publishes reads it (see [Coverage](#coverage)).
4. `locations_recalculate_all`, over the whole database, which is this country.
5. OpenSearch is started, and `locations_reindex --country <country>
   --replace-all` builds the country's indexes, replacing whatever of the
   country the cluster serves (the build is the country's new pack), given the
   newest `dist/slugs/<iso>-*.jsonl.gz` as `--former-slugs` (`FORMER_SLUGS`
   names other files, or none when empty).
6. `locations_dump_slugs` writes the new slugs to `dist/slugs/<iso>-<date>.jsonl.gz`
   for the next build, `locations_export_snapshot` snapshots the indexes as
   `<iso>-<date>`, and `scripts/pack-snapshot.sh` writes the pack to
   `dist/snapshots/<iso>-<date>/` and its release notes to
   `local/logs/pack-<iso>.log`. The date is the day of the build. A snapshot
   that did not come out whole (PARTIAL, FAILED) stops both, the export by
   its state and the packing by the repository's manifest, before anything
   is removed.
7. Once the checksums verify, the snapshot repository, the country's indexes
   and the database are removed, and OpenSearch is stopped: it is up only for
   the reindex and the snapshot, its heap being the import's headroom.

Each step from the import to the reindex runs under
`scripts/guarded-import.sh` (see [Running a long import guarded](#running-a-long-import-guarded)),
with its log in `local/logs/<step>-<iso>.log` beside a `.pressure` trace;
`THRESHOLD`, `SUSTAIN`, `INTERVAL` and `LIMIT` pass through to it.

A failed step stops the script and leaves the database. `FROM=clip`,
`FROM=recalculate` or `FROM=reindex` resumes it from that step; `KEEP_DB=1`
keeps the database and the indexes at the end, for inspection. The script
works against the local stack: it reaches PostgreSQL through
`docker exec locations-local-postgis-1` (`CONTAINER`) and OpenSearch at
`127.0.0.1:59201` (`OPENSEARCH`).

## The steps by hand

Without the checkout's stack, against any PostGIS and OpenSearch. The
coastline is the `land_polygons.shp` of `land-polygons-complete-4326` from
osmdata.openstreetmap.de ([above](#the-coastline-once)), and the clip needs
`LOCATIONS_LAND_POLYGONS_TABLE` set in the settings, as `local/settings.py`
sets it, `locations_land`: unset, both commands refuse.

```bash
python manage.py migrate
python manage.py locations_load_land_polygons land_polygons.shp   # once
python manage.py locations_import poland
python manage.py locations_clip_borders_to_land
python manage.py locations_check_coverage poland --json coverage-pl.json
python manage.py locations_recalculate_all
python manage.py locations_reindex --country poland --former-slugs slugs/pl-2026-12-17.jsonl.gz
python manage.py locations_dump_slugs slugs/pl-2026-12-22.jsonl.gz
python manage.py locations_export_snapshot pl --name pl-2026-12-22
```

The export writes into the repository `locations-pl`, `<root>/pl`, and the
pack script refuses a directory holding more than one snapshot. Where that
repository still holds one (an earlier export, or the pack loaded from it),
delete it first through the cluster, not by its files:
`curl -XDELETE 127.0.0.1:9200/_snapshot/locations-pl/pl-2026-12-17`
(`curl 127.0.0.1:9200/_snapshot/locations-pl/_all` lists them). That deletes
its files, not the indexes restored from it.

`--former-slugs` is the dump of the pack the build replaces, where there is
one. `scripts/pack-snapshot.sh pl-2026-12-22 <snapshot directory> <output
directory>` packs what the export wrote, naming the directory as this machine
sees it.

`locations_import` imports relations, ways and nodes, then merges duplicates.
Use `--import-only` / `--merge-only` to run one half, and `--update` to
download the extract again.

In a database that holds several countries, `--country poland` scopes
`locations_clip_borders_to_land` and `locations_recalculate_all` to the one
country, leaving the others exactly as they are (`--one-pass` cannot be
combined with it). A recalculation that was stopped resumes with `--from
PHASE`, the phase's label as the log prints it: each phase commits on its
own. The phases are, in order, areas and lengths, population from Wikidata,
slugs and ancestry a level at a time from the country down, and then the
streets' and the addresses' own passes; `locations_recalculate_all` prints
what each cost.

## Importer names and ISO tokens

Two vocabularies name a country, and each command takes one of them:

- **Importer names**, the Geofabrik extract's name as a rule: `poland`,
  `united-kingdom`, `czech-republic`, `us-california`. Taken by
  `locations_import`, `locations_update`, `locations_check_coverage`,
  `locations_repair_merged_ids`, `--country` of `locations_reindex`,
  `locations_recalculate_all` and `locations_clip_borders_to_land`, and
  `make country-db`, `make import`.
- **ISO tokens**, the lower-case ISO 3166-1 alpha-2 code, or `us-ca` for a
  state: `pl`, `gb`, `cz`. They name indexes (`locations-places-pl-<stamp>`)
  and packs (`pl-2026-12-22`), and are taken by `locations_export_snapshot`,
  `locations_import_snapshot`, `--country` of `locations_index_cleanup`,
  `locations_check_pack`, `locations_compare_packs`, and `ISO=` of
  `make snapshot` and `make os-index`.

The [supported countries](#supported-countries) table gives both.

## Countries imported in parts

The United States' extract is too large to import whole, and Geofabrik cuts it
into states, so each state is an importer of its own: `us-california` on the
command line, `us-ca` in its indexes and its pack. `united-states` names them
all for `make country-db` (which runs `scripts/country-db.sh` for each state in
turn, stopping at the first that fails); `locations_import` takes one state at
a time. Every row's country is the United States, and a state's border filter
is the state's own relation, found by its ISO 3166-2 code.

A state is indexed without the country document, and its pack has none. Once
every state is loaded, `locations_build_group_country united-states
--snapshot` builds the one country document from the states' borders and
snapshots it as `us-<date>` (see [Countries packed in parts](packs.md#countries-packed-in-parts)).

## Updating to newer OSM data

With `make country-db` the database is dropped after the pack is made, so a
newer pack is a new build from newer extracts. `country-db.sh` imports without
`--update`, so it uses whatever extracts are in `LOCATIONS_DATA_DIR`: delete
every one the country's importer reads, and build again. That is its own
extract and, for some, more: the extracts it adds (`extra_extracts`, Spain's
Canary Islands); for a US state, the whole country's (`borders_from`,
`us-latest.osm.pbf`), the borders read out of it (`us-borders-latest.osm.pbf`)
and the neighbours' that fill them (`borders_fill_from`). Merged files are
made again on their own once older than what they merge. Deleting the
country's own alone builds a pack named for today from the old rest. For a database you keep, one command
does the whole cycle:

```bash
python manage.py locations_update isle-of-man
```

It reads the replication sequence recorded in the extract's own header, asks
the server how far ahead it is, downloads **only the change files since**,
merges them into the extract, reimports into PostGIS, clips the country's
borders to the land again (with `LOCATIONS_LAND_POLYGONS_TABLE` set: the import
writes OSM's, the sea in them), recalculates the derived fields and rebuilds
the search index. Every extract the import reads gets its diffs, Spain's Canary
Islands too, and the import reads what `locations_import` does: the cut of
Italy's for San Marino and the Vatican, made again, and for a US state its
extract merged with the borders, which are read once, as there. Those files
have to be there already, with the whole country's extract where the borders
would be read again (as they will be where the update makes the part's
extract say it is sorted), and the land table the setting names: all of it,
of every country named, is looked for before anything is downloaded, and
`locations_import` the country first where one is missing. `--dry-run` says
what is missing instead. Where one country stops after another was imported,
that one is still clipped and recalculated, and the search is not rebuilt.

An update that stops after an extract was replaced -- killed in its import,
or its recalculation failed -- leaves a file beside the extracts,
`<country>.<database>.update-unfinished`, and run again it does what is left
although its extracts are up to date: the import again where it stopped
before the import's end, or only the clip and the recalculation where it
stopped after (Ctrl-C included). The file goes once the clip and the
recalculation are done -- with `--no-recalculate` after the clip, the
recalculation then yours to run; the reindex comes after, and says how to go
on where it stops. An extract that other countries read too -- Italy's is San
Marino's and the Vatican's -- leaves the file for each of them, and so do a
US state's borders, read again, for every state, before they are written --
and `locations_import` marks them so too, where it downloads an extract again
or reads the borders again. A country named that is behind again by the end
of a run, by what came after its turn, is said, and one imported keeps its
file. Where the update says to run `locations_import` first, the import moves
the file on: the next update only clips and recalculates.
Run for one that this database does not hold, the update imports it. The extracts are the data
directory's, and the files say how far one database is: keep one data
directory per database you update.

```bash
python manage.py locations_update isle-of-man --dry-run   # how far behind?
python manage.py locations_update isle-of-man --no-reindex
python manage.py locations_update isle-of-man --no-recalculate
python manage.py locations_update isle-of-man --max-size 20480
```

A `.pbf` extract is a snapshot, not a changelog, so refreshing from the extract
alone means re-downloading all of it — 5.8 MB for the Isle of Man, several GB
for Germany. The Isle of Man's daily diffs were 1–17 kB, and an unchanged day
104 bytes (September 2026). `--max-size` caps how much is buffered per run, in
kB (100 MB by default), so an extract that is a long way behind catches up over
several runs.

> **It rebuilds every index.** `locations_update` runs
> `locations_recalculate_all` and `locations_reindex` without `--country`, as
> do `make reindex` and `make process`. A reindex without `--country` replaces
> everything under the aliases, packs loaded into the cluster included, so it
> stops where they are there (see [Rebuilding the index](#rebuilding-the-index)),
> and `locations_update` checks for that before it downloads anything. With
> packs loaded beside your own database, use `--no-reindex` and reindex the
> country with `--country`; `--replace-all` replaces them anyway.

The individual steps are still available if you want them separately:

```bash
python manage.py locations_import --update isle-of-man   # re-download in full
python manage.py locations_clip_borders_to_land --country isle-of-man
python manage.py locations_recalculate_all
python manage.py locations_reindex --country isle-of-man
```

Each step is safe to interrupt and rerun:

- **Import** upserts on the OSM id, so rerunning updates rows in place rather
  than duplicating them, and writes only the rows that changed: Poland's
  register houses added a second time, unchanged, took 36 minutes when every
  row was rewritten, and about 0.4 s for each 1,000 now. It never deletes: a
  feature removed from OSM keeps its row in PostGIS until you remove it
  yourself.
- **Reindex** builds into a new index and only moves the alias once the document
  count matches the database. The previous index keeps serving until then, and
  is kept afterwards so the swap can be undone.

Because nothing is deleted, the database only grows. Rows that no longer exist
upstream stay searchable, so if an extract's coverage shrinks you will need to
decide what to do about the leftovers — this package will not guess. Earlier
versions shipped `locations_clear_merged`, `locations_clear_not_in_country` and
`locations_clear_place_not_defined`, which deleted rows the import had flagged;
those are gone.

## Rebuilding the index

```bash
python manage.py locations_index_status                 # what the DB has vs what is live
python manage.py locations_reindex --country poland     # rebuild one country and swap
```

`locations_reindex` builds a fresh timestamped index per type, counts what it
wrote, compares that against the database, and only then moves the alias. If it
comes up short it refuses to promote and exits non-zero, leaving the previous
index serving. The superseded index is kept as a rollback path.

With `--country`, it builds `locations-streets-pl-<stamp>` from Poland's rows
alone and adds it to the aliases without disturbing any other country already
under them. A rebuild without `--country` builds one index per type from every
row in the database, and takes every other index of that type off the alias —
other countries' and loaded packs' included. They are not deleted.

So a rebuild stops, without `--replace-all`, where it would take out of search
what the database does not hold:

* by name, for a rebuild without `--country`: a country index under the alias,
  or more than one index of everything (one database builds one: the other is
  a pack);
* by content, for any rebuild: a build with fewer than half the documents of
  what it replaces, and more than 100 fewer, or none (a pack with no country in
  its names, a country rebuilt from a database without its rows).

It checks before building, by the rows the database has, and again before each
type is promoted, with the types still to come; the types promoted before a
stop stay promoted, and the message names them. A build it refuses is deleted,
and so is one that raises while it is written. A build says in its index's
mapping `_meta` that it began, and once all its documents are in and counted,
that it was done: one short of them, or killed outright, never says so.
One whose check could not run (the cluster busy, an index red or closed) is
kept under no alias, and the message says so: `locations_index_cleanup
--forward` would promote it without the check. `--dry-run` prints what it would
stop on. In `make`, pass the flag as `REINDEX_ARGS=--replace-all`.

The new index is not refreshed while it is written. Its documents are built
on one thread while two others (`--bulk-threads`) send the batches before them
(timings in [Measurements](development.md#reindexing)).

```bash
python manage.py locations_reindex --dry-run          # report only
python manage.py locations_reindex places streets     # selected types
python manage.py locations_reindex --no-promote       # build, inspect, swap later
python manage.py locations_reindex --tolerance 10     # allow a small shortfall
python manage.py locations_reindex --replace-all      # take loaded packs out of search too
python manage.py locations_reindex --country poland --former-slugs dist/slugs/pl-2026-12-12.jsonl.gz
python manage.py locations_reindex --bulk-threads 0   # build and send in turn, as before 0.4.23
```

A document whose geometry OpenSearch refuses is indexed again without it, and
the reindex says which.

### Rollback and cleanup

Every rebuild leaves the index it replaced, so indexes pile up.
`locations_index_cleanup` sorts them per type and per country: *live* (an
alias points at it; never removed), *unfinished* (its build began and never
said it was done -- crashed, killed, short, or being written still),
*pending* (newer than the live one and not promoted, a `--no-promote` build),
*rollback* (the newest `--keep` superseded ones, 1 by default) and *stale*
(the rest). An unfinished index is never a rollback, nor what `--forward`
promotes, nor removed here: one may be a build running now, and the
cleanup cannot tell. One that is not, remove by hand (`DELETE /<index>`).
An index built before 0.4.28, which says nothing, is taken as done. Where the
cluster will not say, the report takes every index as done and says so, and
nothing is removed or switched. A whole build that could not say so, the
cluster too busy to answer, is not promoted: the reindex fails, naming
`locations_index_cleanup --mark-built <index>`, which says it once checked,
and then `--forward` promotes it. The export refuses a build that never said
so.

```bash
python manage.py locations_index_cleanup --list       # every index, its size and status
python manage.py locations_index_cleanup              # what would be removed
python manage.py locations_index_cleanup --delete     # remove it
python manage.py locations_index_cleanup --rollback --country pl --apply   # the previous indexes back live
python manage.py locations_index_cleanup --forward --country pl --apply    # and forward again
```

`--rollback` puts a country's newest rollback index back under the alias in
place of its live one, for every type in one alias update; run again, it steps
back further. The index taken off is not removed, and `--forward` puts the
newest pending one back. Without `--apply` both only say what they would do.
`make os-index` wraps all of it: `make os-index`, `make os-index remove
[delete]`, `make os-index rollback|forward [apply] ISO=pl`, with `KEEP=` and
`ISO=` to narrow it.

## Progress output

Long phases — reading a `.pbf`, importing, reindexing — draw a progress bar on
stderr, so the command's stdout stays pipeable and carries only the phase
summary.

Bars are drawn **only when stderr is a terminal**. Redirected to a log file or
run from cron they are silent, because a bar is a stream of carriage returns:
unreadable in a file, and in cron it is stderr output from a job that had
nothing to say, which is how a nightly import starts sending mail.

To override the detection:

```bash
python manage.py locations_import poland --no-progress   # never draw
python manage.py locations_import poland -v 0            # same
```

```python
LOCATIONS_SHOW_PROGRESS = True    # draw even when redirected
LOCATIONS_SHOW_PROGRESS = False   # never draw
```

## Supported countries

One importer per country, in `src/django_osm_locations/management/commands/importers/`.
This table is generated from them as of 0.4.25; `locations_import` given a
name it does not know prints the current list.

| Name | Token | Country, as the importer names it | Extract |
|---|---|---|---|
| `albania` | `al` | Shqipëria | `europe/albania` |
| `andorra` | `ad` | Andorra | `europe/andorra` |
| `armenia` | `am` | Հայաստան | `asia/armenia` |
| `austria` | `at` | Österreich | `europe/austria` |
| `azerbaijan` | `az` | Azərbaycan | `asia/azerbaijan` |
| `belarus` | `by` | Беларусь | `europe/belarus` |
| `belgium` | `be` | België / Belgique / Belgien | `europe/belgium` |
| `bosnia-herzegovina` | `ba` | Bosna i Hercegovina / Босна и Херцеговина | `europe/bosnia-herzegovina` |
| `bulgaria` | `bg` | България | `europe/bulgaria` |
| `croatia` | `hr` | Hrvatska | `europe/croatia` |
| `cyprus` | `cy` | Κύπρος - Kıbrıs | `europe/cyprus` |
| `czech-republic` | `cz` | Česko | `europe/czech-republic` |
| `denmark` | `dk` | Danmark | `europe/denmark` |
| `estonia` | `ee` | Eesti | `europe/estonia` |
| `finland` | `fi` | Suomi | `europe/finland` |
| `france` | `fr` | France | `europe/france` |
| `georgia` | `ge` | საქართველო | `europe/georgia` |
| `germany` | `de` | Deutschland | `europe/germany` |
| `greece` | `gr` | Ελλάς | `europe/greece` |
| `hungary` | `hu` | Magyarország | `europe/hungary` |
| `iceland` | `is` | Ísland | `europe/iceland` |
| `ireland-and-northern-ireland` | `ie` | Éire / Ireland | `europe/ireland-and-northern-ireland` |
| `isle-of-man` | `im` | Isle of Man | `europe/isle-of-man` |
| `italy` | `it` | Italia | `europe/italy` |
| `kosovo` | `xk` | Kosova / Kosovo | `europe/kosovo` |
| `latvia` | `lv` | Latvija | `europe/latvia` |
| `liechtenstein` | `li` | Liechtenstein | `europe/liechtenstein` |
| `lithuania` | `lt` | Lietuva | `europe/lithuania` |
| `luxembourg` | `lu` | Lëtzebuerg | `europe/luxembourg` |
| `macedonia` | `mk` | Северна Македонија | `europe/macedonia` |
| `malta` | `mt` | Malta | `europe/malta` |
| `moldova` | `md` | Moldova | `europe/moldova` |
| `monaco` | `mc` | Monaco | `europe/monaco` |
| `montenegro` | `me` | Crna Gora / Црна Гора | `europe/montenegro` |
| `netherlands` | `nl` | Nederland | `europe/netherlands` |
| `norway` | `no` | Norge | `europe/norway` |
| `poland` | `pl` | Polska | `europe/poland` |
| `portugal` | `pt` | Portugal | `europe/portugal` |
| `romania` | `ro` | România | `europe/romania` |
| `san-marino` | `sm` | San Marino | `europe/italy` (its corner) |
| `serbia` | `rs` | Србија | `europe/serbia` |
| `slovakia` | `sk` | Slovensko | `europe/slovakia` |
| `slovenia` | `si` | Slovenija | `europe/slovenia` |
| `spain` | `es` | España | `europe/spain` + `africa/canary-islands` |
| `sweden` | `se` | Sverige | `europe/sweden` |
| `switzerland` | `ch` | Schweiz/Suisse/Svizzera/Svizra | `europe/switzerland` |
| `turkey` | `tr` | Türkiye | `europe/turkey` |
| `ukraine` | `ua` | Україна | `europe/ukraine` |
| `united-kingdom` | `gb` | United Kingdom | `europe/united-kingdom` |
| `vatican` | `va` | Civitas Vaticana - Città del Vaticano | `europe/italy` (its corner) |
| `us-<state>`, e.g. `us-california` | `us-<postal code>`, e.g. `us-ca` | United States, one state at a time | `north-america/us/<state>` |

`united-states` is the [group](#countries-imported-in-parts) of the 53 `us-*`
importers: the 50 states, `us-district-of-columbia`, `us-puerto-rico` and
`us-us-virgin-islands`. San Marino and the Vatican have no extract of their
own and read the corner of Italy's they sit in; Spain's adds the Canary
Islands' extract.

Which `admin_level` means what is each importer's own, and the levels differ by
country: a municipality is level 7 in Denmark and Norway but level 8 in Finland
and the Netherlands. Each was read from that country's own extract rather than
from the wiki.

The United Kingdom is the clearest case for keeping the level. The UK is
`admin_level` 2 with `ISO3166-1` `GB`, while England, Scotland, Wales and
Northern Ireland are `admin_level` 4 with subdivision codes `GB-ENG`, `GB-SCT`,
`GB-WLS` and `GB-NIR` — countries constitutionally, subdivisions in the data.
They belong in country subareas, and so do Greater London and Herefordshire
at 5 and 6, and Northern Ireland's districts at 7; its places are at 8. The
level is kept on the row (see [the data model](data-model.md#models)).

## Adding a country

One file in `django_osm_locations/management/commands/importers/`, and nothing
else — no download table, no slug table, no migration, no Makefile edit. This
is the Swedish importer, `importers/sweden.py`, with its docstring shortened to
comments:

```python
from .nordic import AdminLevelImporter


class SwedenImporter(AdminLevelImporter):
    geofabrik_name = 'sweden'          # the name in the URL, and on the command line
    country_name = 'Sverige'
    country_slug = 'sverige'
    iso2, iso3, un = 'SE', 'SWE', 752

    countrysubarea_levels = ('4',)     # län
    place_levels = ('7',)              # kommuner
    placesubarea_levels = ('9', '10')
```

`make import sweden` then works: the importer is discovered by walking the
package, the download URL comes from `geofabrik_name` and `geofabrik_path`
(`europe/` unless the class says otherwise), as
`<geofabrik_path><geofabrik_name>/<geofabrik_name>-latest.osm.pbf`, Geofabrik's
layout, or the flat `<geofabrik_path><geofabrik_name>-latest.osm.pbf` where a
mirror given with `--repo` has the extract only there. The `Country` row is created
from the rest on first import. `name` gives a command-line name other than the
extract's, `extract_bbox` the corner of a larger extract to read, and
`extra_extracts` further extracts merged in before the import.

Countries with quirks get their own class instead of subclassing
`AdminLevelImporter`: Germany has to read `de:place` to tell a city from a
region, and Poland merges a city with the county of the same name.

Read the levels from the country's own extract rather than the wiki: a dozen
lines of pyosmium over the relations will list them, and the conventions
genuinely differ between neighbours.

### Extracts contain their neighbours

A Geofabrik extract is a rectangle, so Denmark's holds German Kreise and
Swedish kommuner, and Norway's reaches into Finland and Russia. The importer
finds the country's own `admin_level=2` relation — matched on its ISO code,
since names in an extract are local and often multilingual — and rejects
anything whose centre falls outside it. The country border is taken from that
relation too.

If the extract has no usable level-2 relation, nothing is filtered and
everything in the file is imported.

### Hooks

Work that is specific to one country hangs off four hooks rather than an
override of the pipeline:

| hook | runs |
|---|---|
| `before_import` | after the extract is parsed, before anything is written |
| `after_import` | once every row exists and the country border is set |
| `before_merge` | at the start of the merge |
| `after_merge` | once merging has finished |

All four are no-ops, so there is nothing to chain and no `super()` to forget.
`before_import` sees everything parsed — relations, ways, nodes, the country
boundary — and `after_import` sees the rows, which is where to reshape them.

`PolandImporter.before_merge` is the worked example: Warszawa appears as *miasto
Warszawa*, *gmina miejska Warszawa* and *miasto stołeczne Warszawa*, and where a
country subarea has exactly the border of a place, the subarea is the redundant
one.

### Cities mapped as regions

A city mapped as a region is a place, not a division, wherever a country names
the level in `city_division_levels`: Praha, București and Kyiv at 4 by their
`place=city`, Wien at 4 and Austria's Statutarstädte at 6 by a Gemeinde's
five-digit `ref:at:gkz`, Minsk at 4 and Belarus' ten cities under a voblasc'
at 6 by their `place=city` or `place=town`. Without it a capital's streets
were in no place, or, where a place takes the nearest place node, in a village
at the city's edge.
Not Bakı: its boundary is the centre alone, most of Baku's rayons lie beside
it, and as a place it took every house of the centre out of its rayon. It is
a division beside them, and the streets take both.

A place takes its regions by its centre, and a region smaller than the place
is not one of them. Praha's centre lies in obvod Praha 1, a ninetieth of its
size, so it is under Česko alone, not under its own district. The same goes for
Bratislava and Košice and their okresy, and for Sarajevo and Općina Centar.

### Coverage

A country's regions and its municipalities have to cover it before a pack of
it is published. `locations_check_coverage <country>` measures each after the
clip, names the gaps by what holds them, and takes off the water inside them,
read from the extract; `scripts/country-db.sh` writes its report beside the
logs. Each importer says what its two tiers are in `coverage_regions` and
`coverage_municipalities`, where the levels it declares do not: Poland's gminy
are country subareas, Sweden's kommuner places. Land that no tier is meant to
cover -- Svalbard and Jan Mayen, in no kommune; Crimea, with no hromada mapped;
Brčko District and Tbilisi, each a municipality of its own with none under
it -- is named in `coverage_outside` by the OSM relation of its border, and
comes off the country before it is measured. `--require <percent>` makes the
command fail below that; the [check](packs.md#checking-a-pack) holds a pack
below 99.5%.

## Memory during large imports

Node coordinates are the bulk of an extract, and libosmium holds them in its own
index rather than in Python. `LOCATIONS_LOCATION_STORAGE` picks which one:

| Value | Where | Use for |
|---|---|---|
| `flex_mem` (default) | RAM | up to country size |
| `sparse_file_array` | disk | large extracts, or tight memory |
| `dense_file_array` | disk | planet-scale, dense id ranges |

Setting `LOCATIONS_DISK_CACHE = True` selects `sparse_file_array` as the
default; `local/settings.py` sets `sparse_file_array` itself. Everything the importer keeps in Python —
the relations it matched, the ways it will turn into geometry, and tagged
nodes — is a small fraction of the file, because the tag filters run inside
libosmium, and addresses are read in a pass of their own that keeps nothing.

A `*_file_array` index needs a file, and libosmium does not insist: given the
bare type name it maps anonymous memory instead and is as resident as
`flex_mem` while reading as though it were not. The importer therefore names
one itself, `osm-node-locations-*.idx` under `LOCATIONS_CACHE_DIR`, and removes
it when the pass is done; it is about 16 bytes a node, so tens of gigabytes for
a large country. Name your own with `LOCATIONS_LOCATION_STORAGE =
"sparse_file_array,/path/to.idx"` to put it on a particular filesystem.

On disk the pass holds little private memory and the rest is page cache the
kernel drops under pressure; in memory, a country the size of France grows by
gigabytes in minutes (measured figures in [Measurements](development.md#memory)).

**Turn `DEBUG` off.** With it on, Django keeps the last 9000 statements it ran,
fully interpolated, so that `connection.queries` can be inspected. One
`bulk_create` of a thousand streets leaves about 0.6 MB of SQL behind, and a
full deque gigabytes. The long commands replace the log with a zero-length
deque and say so, so ignoring this costs speed rather than the import, but it
is still the first thing to check.

**Watch what else is holding memory**, because the import is not competing
with itself. A database container keeps the page cache of the last run, and
OpenSearch holds its heap through an import that never touches it. Before a
large one:

```bash
docker compose -f docker-compose.local.yml stop opensearch   # unused until reindex
docker compose -f docker-compose.local.yml restart postgis    # drops its page cache
```

`make country-db` starts only PostgreSQL for the import and OpenSearch only
for the reindex.

### Running a long import guarded

`systemd-oomd` kills on memory *pressure* across a whole cgroup, and a shell
started from a desktop application — a terminal inside an editor — is in that
application's cgroup. An import that overruns there does not die alone: it
takes the session with it. `MemoryMin` does not help — it guards against
reclaim, while the trigger is pressure, and pressure is what a large
allocation makes.

What helps is a cgroup of its own, so the import is what gets stopped. `make
import`, `make update` and `make merge` run the command in a user scope capped
at `IMPORT_LIMIT` (8G by default), where a user systemd is running:

```bash
make import france IMPORT_LIMIT=6G

# by hand, for any of the long commands
systemd-run --user --scope -p MemoryMax=8G -- python manage.py locations_import france
```

A memory cap turns out to be the wrong instrument, and measurement is what
says so. `memory.max` counts page cache; the node index is written through
`mmap`, so its pages are dirty; and a cgroup sitting at its limit has to write
those back inside reclaim — scattered synchronous IO, which stalls, which *is*
pressure. Page cache expands to fill whatever limit it is given, so every value
draws the same curve, just later, while the import's own memory never moves
(see [Measurements](development.md#memory)).

So `scripts/guarded-import.sh` asks for no `MemoryMax` of its own. What bounds
the command instead is `MemorySwapMax=0` — runaway anonymous memory shows up as
pressure at once instead of disappearing into swap — and a watchdog: it stops
the scope when the user manager's own pressure stays above 30% (`THRESHOLD`)
for a minute (`SUSTAIN` readings `INTERVAL` seconds apart, 6 and 10), well
below the 50% where oomd starts choosing victims.

```bash
make import-guarded france                     # logs to local/locations_import-<timestamp>.log
THRESHOLD=20 make import-guarded france        # stop earlier
LIMIT=16G make import-guarded france           # a different cap
LIMIT=infinity make import-guarded france      # no cap, as the script runs by itself
COMMAND=locations_recalculate_all scripts/guarded-import.sh   # any long command
```

Through make, the script keeps the `IMPORT_LIMIT` cap, 8G, unless `LIMIT` is
given: `LIMIT=16G` for another, `LIMIT=infinity` for none. Run directly, or by
`make country-db`, it takes `LIMIT` from the environment and has no cap
without it. Keep any cap well above the extract's node table, 16 bytes a
node. Where the watchdog cannot run (below) and there is no cap, nothing
guards the import, and the script warns so.

The log is `local/<COMMAND>-<YYYYmmdd-HHMMSS>.log` (`LOG`), with a `.pressure`
trace beside it of the pressure, the scope's memory and swap every
`INTERVAL` seconds. The script prints the biggest memory holders at startup,
so what else is running is visible rather than deduced afterwards. It exits 75
if it had to stop the command, so a wrapper can retry. It also sweeps orphaned
node-index files before and after: a killed process runs no cleanup handler,
and that file is the size of the extract's node table. So too a register's
layer unpacked beside its zip (`LOCATIONS_DATA_DIR`/registries, 7.3 GB for
Poland's) whose lock no step holds. The command runs behind
everything else for CPU and disk (`CPU_WEIGHT` and `IO_WEIGHT` 20, `NICE` 19);
weights only bite under contention, so alone it runs at full speed.

#### On a server

The pressure rule is not a desktop thing. Ubuntu ships it in the
`systemd-oomd` package, as a drop-in on `user@.service`:

```
ManagedOOMMemoryPressure=kill
ManagedOOMMemoryPressureLimit=50%
```

and `systemd-oomd.service` is `WantedBy=multi-user.target`, so a server
install has the same behaviour wherever that package is present. Check the
machine rather than assume:

```bash
systemctl is-active systemd-oomd          # is anything killing on pressure?
systemctl --user show-environment         # is there a user manager to kill in?
```

`guarded-import.sh` picks its cgroup from what it finds, and says which it got:

| Situation | What it uses |
|---|---|
| root on a systemd host | a **system scope**, in `system.slice` — outside the user manager oomd watches, which is the best place for an unattended import |
| ordinary login or SSH session | a **user scope**, with the watchdog |
| no systemd — container, CI | the command as it is, and a warning that there is no scope |

oomd has a second rule, on swap usage, which kills the heaviest swap user in
a slice. Ubuntu ships it as `ManagedOOMSwap=auto` on `-.slice` — off — so only
the pressure rule is live out of the box, and the watchdog reports swap in its
trace rather than acting on it. If you turned that rule on, watch swap too.

The watchdog stands down rather than refusing when there is nothing to
outrun: no `user@N.service` above the process, no readable `memory.pressure`
(cgroup v1, or PSI off), or no `systemd-oomd`. It finds the user manager by
walking up its own cgroup, so any uid is fine.

`make import` only wraps the command when `systemctl --user` answers, which
over SSH as an ordinary user it does and as root it usually does not — so as
root it runs uncapped. Prefer `sudo make import-guarded` there, which gets the
system scope. One more thing about SSH: a user scope belongs to the login
session, so `loginctl enable-linger <user>` is what keeps an import alive
after you log out.
