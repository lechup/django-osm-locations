# Development

## The Makefile

A `Makefile` wraps the common tasks; `make` on its own lists them.

```bash
make install            # a .venv, unless one is active, and pip install -e '.[dev]'
make test               # start the test stack, wait for it, run the suite
make test-search        # the OpenSearch integration tier
make test-pbf PBF=...   # the end-to-end import test
make test-all           # test and test-search
make bench              # the import's hot-path benchmarks
```

GeoDjango needs GDAL and GEOS. Without the system packages (`gdal-bin`,
`libgeos-c1v5`) the Makefile points `GDAL_LIBRARY_PATH` and
`GEOS_LIBRARY_PATH` at the copies bundled in the pyogrio and Shapely wheels,
which `make install` brings in anyway, and `LD_LIBRARY_PATH` at
`shapely.libs`, where Shapely's `libgeos_c` finds the `libgeos` it needs.
Running `pytest` or `python -m django` directly without the system packages,
set the three yourself; the checkout's `local/settings.py` and
`tests/settings.py` read the two library paths from the environment, as a
project's own settings would have to:

```bash
WHEELS=$(python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
export GDAL_LIBRARY_PATH=$(ls $WHEELS/pyogrio.libs/libgdal-*.so* | head -1)
export GEOS_LIBRARY_PATH=$(ls $WHEELS/shapely.libs/libgeos_c-*.so* | head -1)
export LD_LIBRARY_PATH=$WHEELS/shapely.libs
```

## Two stacks

The two docker stacks are separate and can run at once, under their own
compose project names and ports — the test one keeps PostgreSQL's data in
tmpfs and is wiped every run, the local one is persistent and tuned for bulk
imports:

| Stack | File | PostGIS | OpenSearch | For |
|---|---|---|---|---|
| test | `docker-compose.test.yml` | 55432 | 59200, 512 MB heap | the test suite |
| local | `docker-compose.local.yml` | 55433, 8 GB limit | 59201, 3 GB heap, `path.repo` `/snapshots` from `local/snapshots` | real imports, packs and the demo |

Both use `postgis/postgis:16-3.4` and `opensearchproject/opensearch:2.18.0`,
with OpenSearch's security plugin off, and publish their ports on 127.0.0.1
alone: PostgreSQL's user and password are fixed (`locations`, a superuser)
and OpenSearch asks for none, so anyone who reached them could read, change
or delete every database, index and snapshot -- and Docker's publishing goes
around the host's firewall. That keeps the network out, not this machine:
its other users, and a page in a browser on it -- by DNS rebinding, since
OpenSearch does not check the `Host` it is asked by -- still reach them. On a
machine of several users, or browsing the web while the stack runs, stop it
when it is not needed (`make local-stop`, and `make test-down` for the test
stack). Its security plugin is off: on, it
needs certificates or a demo admin password, and https and credentials in
`OPENSEARCH` and `LOCATIONS_OPENSEARCH_CLIENT_KWARGS`, none of which the
stack sets up.
`LOCATIONS_BIND=0.0.0.0` publishes them on every
IPv4 interface (the short form of before published on IPv6 too, which
nothing does now), for a machine where nobody else is on the network -- both stacks
at once, the test stack too whenever it is next brought up. Put it in the
checkout's `.env` (ignored by git, read by every compose command run there),
not in one shell's environment: an `up` that sees another value than the
container was made with -- the queue's unit, another terminal -- recreates
it, and restarts it under whatever was running. The local stack is every
checkout's (below), so the same value goes in the `.env` of every checkout
that brings it up -- a worktree has none of its own until it is copied there:
`cp ../locations/.env .`.

A container keeps the binding it was created with: `restart`, `start` and
`docker start` leave one made before this on every interface. The first
`docker compose ... up` after it recreates both containers of a stack, which
restarts them (the data is in volumes, and stays) -- and nearly every `make`
target runs `local-up` first, `make country-db` `up -d postgis`. So bring the
local stack up once when no import, reindex or queue is running, and look:

```bash
docker compose -f docker-compose.local.yml up -d
docker port locations-local-postgis-1      # 5432/tcp -> 127.0.0.1:55433
docker port locations-local-opensearch-1   # 9200/tcp -> 127.0.0.1:59201
```

The local stack's project name is fixed (`locations-local`), so every
checkout brings up the same containers: one of a commit before this --
another worktree, an old branch -- that runs `up` (`make shell`, `make
dbshell`, `make country-db`) recreates them on every interface again, and
restarts them. Bring it up only from checkouts that have this. The test
stack's project is named after the checkout's directory (`locations` here,
so `locations-postgis-1`) unless `-p` or `COMPOSE_PROJECT_NAME` named it
otherwise: each checkout has its own, on the same ports.

127.0.0.1 is only what Docker publishes on the host. Docker Engine before 28
let a machine of the same network route to a container's own address on its
bridge past that. Such an engine needs a rule of its own for every stack's
subnet, which Docker picks from its pool and may change when the network is
made again -- in the `DOCKER-USER` chain: what is routed to a container goes
through `FORWARD`, which a rule of ufw's or of `INPUT` never sees.

```bash
# each stack's network -- there while its containers are stopped too:
# <project>_default, of the project Compose names it (the test stack's of
# the checkout's directory, or COMPOSE_PROJECT_NAME; one started with -p
# foo: docker compose -p foo -f "$f" config). New connections to its
# subnet from elsewhere dropped, the replies to the containers' own let
# by -- added once, however often this is run
for f in docker-compose.local.yml docker-compose.test.yml; do
  n="$(docker compose -f "$f" config | sed -n 's/^name: //p')_default"
  s="$(docker network inspect "$n" -f '{{(index .IPAM.Config 0).Subnet}}')" || continue
  rule="-d $s ! -s $s -m conntrack --ctstate NEW -j DROP"
  sudo iptables -C DOCKER-USER $rule 2>/dev/null || sudo iptables -I DOCKER-USER $rule
  echo "$n: $s"
done
```

Such a rule closes what `LOCATIONS_BIND=0.0.0.0` opens too, and is gone
after a reboot unless saved (`iptables-save`, or the distribution's own). It
is a subnet's, not a stack's: a `down` (`make test-down`, `make test-reset`,
`make local-down`, `make local-reset`) removes the stack's network, and
Docker may give that subnet to another project's next, whose published
ports the rule would close, while the stack's new one has none. Before the
next `up`, delete the old subnet's rule, as it is listed, and every copy of
it; after the `up`, run the loop again:

```bash
sudo iptables -S DOCKER-USER     # -A DOCKER-USER -d 172.20.0.0/16 ! -s 172.20.0.0/16 ...
sudo iptables -D DOCKER-USER -d 172.20.0.0/16 ! -s 172.20.0.0/16 -m conntrack --ctstate NEW -j DROP
```

The scripts and the examples reach OpenSearch at `127.0.0.1`, not
`localhost`: curl tries `::1` first, which Docker no longer holds, and
another program listening there -- an ssh tunnel to a server's cluster --
would get their requests, the deletes too. A copy of a script made before
this, one a long run of its own reads, still says `localhost`: copy it
again before the stack is made again on 127.0.0.1.

```bash
make local-up                      # persistent PostGIS + OpenSearch
make process poland                # migrate, import, recalculate, reindex
make import denmark norway         # several at once
make index-status                  # database counts against the live index
make os-index                      # every search index: live, rollback or stale
make os-index remove               # what would be removed (KEEP=1 ISO=pl narrow it)
make os-index remove delete        # remove it
make os-index rollback ISO=pl      # which previous indexes would go back live
make os-index rollback apply ISO=pl  # switch to them
make os-index forward apply ISO=pl   # and back
make demo                          # the Leaflet page on :8000
make local-stop                    # stop the containers; local-up resumes them
make local-down                    # remove the containers, keeping the data
make local-reset                   # stop and DELETE the data
```

Individual steps are available too: `make migrate`, `make import`,
`make import-guarded`, `make update`, `make merge`, `make coastline`,
`make clip`, `make recalculate`, `make reindex`, `make snapshot ISO=pl`,
`make pack <name>`, `make load-snapshot <name>`, `make snapshots [iso]`,
`make country-db <country>`, `make shell`, `make dbshell`. `make process`,
`make reindex` and `make update` reindex without `--country`, which stops
where a pack loaded in the cluster would be taken off the aliases;
`REINDEX_ARGS=--replace-all` takes it off anyway (see
[Rebuilding the index](building.md#rebuilding-the-index)).

The test stack is wrong for importing an actual country: several gigabytes of
rows would sit in RAM, on top of the memory the parse already needs. Use the
local one:

```bash
docker compose -f docker-compose.local.yml up -d
export DJANGO_SETTINGS_MODULE=local.settings

python -m django migrate
python -m django locations_import poland
python -m django locations_recalculate_all
python -m django locations_reindex --country poland
```

`down` keeps the data in named volumes; `down -v` deletes it.

`local/settings.py` is a development harness, not a deployment example. It
reads `LOCATIONS_LOCAL_DB_*` and `LOCATIONS_LOCAL_OPENSEARCH_*` from the
environment, puts extracts in `local/osm_data/` and the node index and the
Wikidata cache in `local/`, keeps the node index on disk, and names
`locations_land` as the land polygon table.

## Tests

The models need PostGIS, so the suite ships a database:

```bash
pip install -e '.[dev]'
docker compose -f docker-compose.test.yml up -d   # PostGIS + OpenSearch
pytest                 # unit and database tests: needs PostGIS
pytest -m search       # index and API integration tests: needs PostGIS and OpenSearch
docker compose -f docker-compose.test.yml down -v
```

`pytest` alone leaves out the `search` and `pbf` markers (`addopts` in
`pyproject.toml`). The test settings, `tests/settings.py`, read
`LOCATIONS_TEST_DB_*` and `LOCATIONS_TEST_OPENSEARCH_*` from the environment,
defaulting to the test stack's ports, and give the search tests an index
prefix of their own, `test-locations`.

Tests that do not touch the database run without the container, though
GeoDjango still needs GDAL and GEOS to load — for example the query parsing,
scoring, host parsing and importer tag predicates:

```bash
pytest tests/test_queries.py tests/test_scoring.py tests/test_middleware.py tests/test_importers.py \
    -m 'not django_db and not search'    # the middleware's place lookups need the database
```

CI (`.github/workflows/tests.yml`) runs `pytest` and then `pytest -m search`
on Python 3.12, with the newest releases of the dependencies, against the same
PostGIS and OpenSearch images as the test stack, with GDAL and GEOS from the
wheels.

### The end-to-end import test

One test parses a real OSM extract and runs the whole pipeline into PostGIS.
It is opt-in, because it needs a ~6MB download and about 20 seconds:

```bash
curl -L -o isle-of-man.osm.pbf \
    https://download.geofabrik.de/europe/isle-of-man/isle-of-man-latest.osm.pbf
LOCATIONS_TEST_PBF=$PWD/isle-of-man.osm.pbf pytest -m pbf   # or: make test-pbf PBF=isle-of-man.osm.pbf
```

The Isle of Man extract is the smallest Geofabrik country extract that still
has the full hierarchy — `admin_level` 6 sheadings, `admin_level` 8 parishes,
and a few thousand named streets. It covers the parts no unit test reaches:
multi-way boundary assembly, geometry construction and the merge pass.

## Looking at the data

`local/demo/` is a small Leaflet page for seeing what is actually in the index.
Django serves it from the same origin as the API (`local/urls.py` puts the API
under `/api/` and the page at `/`), so there is no CORS to configure and no
extra container:

```bash
make demo
# or
docker compose -f docker-compose.local.yml up -d
DJANGO_SETTINGS_MODULE=local.settings python -m django runserver
```

Then open <http://127.0.0.1:8000/>. Type to search, filter by type, tick
"restrict to the visible map" to drive the query from the viewport, and click a
result to draw its geometry and read its attributes — area, population, centre,
bounding box, OSM id, and the ancestry it was indexed with.

Selecting something puts it in the URL as `#<type>/<slug>`, so a view can be
linked to directly: `#places/krakow`.

The page follows the operating system's light or dark setting. The button in
the corner cycles through follow-system, light and dark and remembers the
choice; an explicit choice wins over the system in either direction.

Basemap tiles come straight from OpenStreetMap, which needs no API key. In dark
mode the CSS inverts them so the map matches the panel, which avoids depending
on a dark basemap that does need one.

## Building the distributions

```bash
make build              # the wheel and the sdist, into dist/
make check              # build, then twine check
```

Both come with the `dev` extra (`build`, and `twine` 6.1 or later, the first
to read the metadata setuptools writes for this licence). Both targets run
`make clean` first, which removes the wheel and the sdist and the build
caches, and keeps the rest of `dist/`: the packs in `dist/snapshots` and the
slug dumps in `dist/slugs` that the next build's `--former-slugs` reads.

## Measurements

Numbers measured while the package was written, kept for what they explain.
Each says when it was measured; the code has changed since, so they show orders
of magnitude and the reason for a decision rather than what the current
version would measure. Measurements from before 2026-11-14 predate the first
release, 0.2.0.

### Building and loading

- Building one country from scratch — download, import, clip, recalculate,
  index — took about thirteen hours (September 2026).
- Three countries packed came to 4.3 GB, which is why a pack is split into
  parts under the 2 GB a release asset may be (September 2026).
- Restoring Germany's pack took about half an hour (November 2026, 0.2.3).

### Recalculation

Pushing ancestry down rewrites every descendant once for each ancestor that
contains it, and a rewrite in PostgreSQL is a new row version. Measured across
Poland, Britain and Denmark (September 2026): 43 million rewrites over 11
million addresses, 23 million over 2.8 million streets. The tables ended up
mostly dead rows — `locations_street` reached 34 GB and `VACUUM FULL` took it
back to 4.3 GB in seven minutes, so 87% of it was bloat. That is why the big
tables have [fillfactor 70](data-model.md#why-the-big-tables-have-fillfactor-70).

Streets and addresses inheriting the country and country subarea from their
place instead of testing every ancestor's border, measured on Poland and
Denmark (September 2026), rewrites per row:

| table | before | after |
|---|---|---|
| `locations_address` | 3.89 | **1.00** |
| `locations_street` | 7.01 | expected ~3 |

The phase timings said the same thing. `ancestry: Country down` was 3h10m51s
and became 43m13s; `ancestry: CountrySubarea down` had never finished — eight
hours got 11.5% of the way — and finished in 1h13m48s.

Three shapes of the per-ancestor statement were measured first and none helped:
27,993 statements at 1.88s each extrapolates to 14h36m, one statement for the
whole level ran past 45 minutes, and batches of 2,000 past 25. The cost is the
containment test, not the statement issuing it, which is why the fix was to
stop doing the test rather than to issue it differently.

`locations_recalculate_all` reports what each phase cost, and the denormalised
pass reports rows rewritten per level with a per-row ratio — a ratio well above
1 means a level is rewriting the same rows repeatedly.

### Reindexing

Building the documents on one thread while two others send the batches before
them, with the new index not refreshed while it is written (0.4.23, December
2026): Denmark's 2.6 million addresses took 1,563 to 2,074 seconds before this
change and 697 to 1,498 seconds after it, on the same database. The range
comes from how busy the machine was. Leaving refresh off alone accounted for
most of the gain, and one, two or three sending threads timed the same.

### Memory

Peak resident memory while parsing, with the node index in RAM, on the real
Geofabrik extracts (September 2026):

| Extract | Size | Peak RSS parsing |
|---|---|---|
| Isle of Man | 6 MB | 0.15 GB |
| Poland | 2.0 GB | 4.55 GB |
| Germany | 4.6 GB | ~10 GB (extrapolated) |

The node index on disk traded roughly 4 GB of RAM for the same in disk on a
Poland-sized extract. On a machine with 30 GB of RAM and an 8 GB PostGIS beside
the import, Poland fit in memory and France (4.8 GB) did not: in memory its
index grew twelve gigabytes in three minutes. On disk the same pass held about
200 MB of private memory, the rest being page cache. France's node table on
disk was 5.3 GB (September 2026).

A memory cap on the import's scope, against the user manager's pressure
(September 2026):

| Cap | Spiked at | When | `anon` throughout |
|---|---|---|---|
| 8G | 47% | 7 min into the ways pass | 0.25GB |
| 12G | 32% | 8 min in | 0.25GB |

The import's own memory never moved; page cache filled whatever it was given.

With `DEBUG` on, one `bulk_create` of a thousand streets left 0.6 MB of SQL in
Django's query log, and a full log was 4.9 GB. A Poland import grew from 0.02 GB
of anonymous memory to 3.58 GB across its write phases, in step with the
batches, and was stopped 45 minutes in (September 2026). The long commands
have turned the log off since.

A Poland import that finished its heavy passes with a 1.99% pressure peak was
stopped at 50% two minutes in an hour later, on the same machine with the same
settings: the local stack's PostGIS was sitting on 7.8 GB of page cache from
the first run, and OpenSearch on 3.8 GB that an import never touches
(September 2026).

Reading addresses on buildings drawn as multipolygon relations as well, the
address pass alone, without the database, with the node index on disk,
before and after one beside the other on a machine busy with other work
(December 2026, 0.4.27 against the change):

| Extract | Addresses on relations | Private memory | RSS, index pages included | Time |
|---|---:|---|---|---|
| Poland, 2.1 GB | 3,250 | 115 → 146 MB | 3.80 → 3.84 GB | 4:53 → 6:09 |
| Germany, 4.9 GB | 13,108 | 101 → 132 MB | 6.89 → 6.94 GB | 12:42 → 16:22 |

The time added is a first pass over the relations, and the area manager
building an area of every closed way, each dropped at once by its id. An
earlier version, which let `FileProcessor.with_areas` queue every closed
way's area until the next address came by, took 2:25 → 3:56–4:59 for Poland
on a quieter machine, and its memory grew with a run of buildings without an
address.

### Slugs

- On the Isle of Man, 6 of 90 places carried a population in OSM, and all
  2008 streets got a readable slug (September 2026).
- With Poland, Britain and Denmark loaded together, 60 slugs named more than
  one location, out of roughly 422,000 that keep an unqualified slug (September
  2026).
- Between two builds of Poland a fortnight apart, 15,715 of 105,194 places
  changed slug (December 2026, 0.4.22).

### API

- `fields=suggest` came to about 320 bytes a result, against 1,150 for the
  full document (November 2026, 0.3.0).
- Reading the ancestors' documents for their translated names took a request
  with a suggestion from 10 ms to 190 ms, which is why the names are cached
  (November 2026).
