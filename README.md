# django-osm-locations

A Django app that searches the places of OpenStreetMap: countries, their
regions, cities, towns and villages, districts, streets and addresses. It
serves a REST API for search as you type, detail by slug and reverse
geocoding, over an OpenSearch index.

It is meant to replace hosted place search for addresses and places: Google's
Places Autocomplete, Place Details and Geocoding APIs, Bing Maps (which
Microsoft ends for its last customers in June 2028), Azure Maps, Mapbox,
HERE, and Nominatim's public server, whose usage policy forbids search as you
type. It runs on your own cluster, with no price per request, and its answers
may be kept and shown on any map, under OpenStreetMap's licence and with its
attribution. It has no businesses or points of interest. [What it is for](https://github.com/lechup/django-osm-locations/blob/master/docs/purpose.md)
compares it endpoint by endpoint and says what it does not do.

The index comes from one of two places. A **published pack** is a country's
index, built and checked here and released on GitHub; restored into your
OpenSearch cluster it serves the API with no OSM extract, no import and no
rows in PostGIS. Or you **build a country yourself**: the package imports a
Geofabrik `.pbf` extract into six GeoDjango models in PostGIS — `Country`,
`CountrySubarea`, `Place`, `PlaceSubarea`, `Street` and `Address` — each with
its geometry, a readable slug and its ancestry, and indexes them.

```mermaid
flowchart LR
    PBF["OSM extract, .pbf"] -->|"locations_import"| PG["PostGIS"]
    PG -->|"locations_reindex"| OS["OpenSearch"]
    OS -->|"export and pack"| REL["Published pack, a GitHub release"]
    REL -->|"locations_import_snapshot"| OS
    OS --> API["REST API: search, detail, reverse"]
```

## Requirements

- Python 3.9+ and Django 4.2+, as declared. CI runs on Python 3.12 with the
  newest releases of the dependencies: in December 2026 Django 6.1, Django REST
  framework 3.18, opensearch-py 3.2, pyosmium 4.4, Shapely 2.2 and pyogrio 0.13.
- PostgreSQL with PostGIS (the app relies on `django.contrib.postgres` and
  GeoDjango; no other database backend will work). Tested with
  `postgis/postgis:16-3.4`.
- OpenSearch 2.x, to serve the API. Tested with 2.18.0. Loading a pack needs
  `path.repo` set in the cluster's configuration.
- GDAL and GEOS, which GeoDjango loads: the system packages, or the copies in
  pyogrio and Shapely wheels (the `coastline` and `importers` extras, or
  installed by hand), named by `GDAL_LIBRARY_PATH` and `GEOS_LIBRARY_PATH` in the
  project's settings — Django reads them there, not from the environment —
  and with `LD_LIBRARY_PATH` at `shapely.libs` before Python starts (see [Development](https://github.com/lechup/django-osm-locations/blob/master/docs/development.md#the-makefile)).
- A PostgreSQL driver: `psycopg2` to build countries, as the land clip, the
  denormalised fields and the slug redirects use it directly; any driver Django
  takes (psycopg 3 too) to serve packs. The package leaves it to the project.

## Installation

```bash
pip install django-osm-locations                # models, admin, middleware
pip install 'django-osm-locations[search]'      # + the OpenSearch index and packs
pip install 'django-osm-locations[api]'         # + the REST API over it
pip install 'django-osm-locations[importers,coastline,search]' psycopg2-binary   # + building countries yourself
```

Add it to your project:

```python
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.gis",
    "django.contrib.postgres",
    "django_osm_locations",
    "rest_framework",          # for the API
    ...
]

DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        ...
    }
}

LOCATIONS_OPENSEARCH_HOSTS = ["http://127.0.0.1:9200"]
```

```python
# urls.py
from django.urls import include, path
from django_osm_locations.api.urls import urlpatterns as locations_urls

urlpatterns = [path("api/", include(locations_urls))]
```

```bash
python manage.py migrate
```

Every setting is in the [reference](https://github.com/lechup/django-osm-locations/blob/master/docs/reference.md#settings).

## Quick start: serve a published pack

The [pack index](https://github.com/lechup/django-osm-locations/releases/tag/packs)
lists the current pack of every country. Take Poland's: its name changes
with each build, and an older one is deleted once a newer is published, so
read it there. Below it is `pl-2026-12-22`.

The cluster has to read snapshots from a directory on this machine — here
`/srv/snapshots`, which it sees as `/snapshots`, where the loader looks by
default. OpenSearch runs as uid 1000 and writes into the repository when it
registers it, so the directory is its. For a trial on your own machine:

```bash
sudo mkdir -p /srv/snapshots && sudo chown 1000:1000 /srv/snapshots
docker run -d --name opensearch -p 127.0.0.1:9200:9200 \
    -e discovery.type=single-node \
    -e DISABLE_SECURITY_PLUGIN=true -e DISABLE_INSTALL_DEMO_CONFIG=true \
    -e path.repo=/snapshots -v /srv/snapshots:/snapshots \
    opensearchproject/opensearch:2.18.0
```

With its security plugin off, whoever reaches it can read or delete every
index: 127.0.0.1 keeps the network out, not this machine's other users, nor a
page in a browser here -- by DNS rebinding, since OpenSearch does not check
the `Host` it is asked by. And on Docker before 28 (the docker.io of many
distributions) it keeps out only what goes through the port: a host on the
same network can route to the container's own address. Docker 28 or later
closes that; with an older one keep the trial off networks you do not trust,
or add a rule of Docker's
[packet filtering](https://docs.docker.com/engine/network/packet-filtering-firewalls/)
for the container's address, checked again at every start -- its address on
the default bridge is given again each time.

Stop the trial cluster when it is not needed (`docker stop opensearch`); one
that stays needs its security plugin on.

Download the pack, check it, unpack it, and load it:

```bash
PACK=pl-2026-12-22            # the current one, from the pack index
gh release download $PACK -R lechup/django-osm-locations -D $PACK
(cd $PACK && sha256sum -c SHA256SUMS)
cat $PACK/$PACK.tar.gz.part* | sudo tar -xzf - -C /srv/snapshots
sudo chown -R 1000:1000 /srv/snapshots/pl
python manage.py locations_import_snapshot $PACK
```

and ask it something, with the project's server running:

```bash
curl 'http://localhost:8000/api/search/?q=Floriańska+Kraków&fields=suggest'
```

Load another country the same way and both are searched together. Packs, and
what loading one does, are described in [Published packs](https://github.com/lechup/django-osm-locations/blob/master/docs/packs.md); in
this repository's checkout `make load-snapshot` does the loading against its
own local stack ([Development](https://github.com/lechup/django-osm-locations/blob/master/docs/development.md#two-stacks)).

## Documentation

- [What it is for](https://github.com/lechup/django-osm-locations/blob/master/docs/purpose.md): the hosted APIs it replaces, endpoint by
  endpoint; why run it yourself; what it does not do.
- [The REST API](https://github.com/lechup/django-osm-locations/blob/master/docs/api.md): endpoints, parameters, responses and errors;
  how a search is answered and ranked; addresses, reverse geocoding,
  languages.
- [Published packs](https://github.com/lechup/django-osm-locations/blob/master/docs/packs.md): the pack index, what a pack holds,
  loading, versions, several countries and sites on one cluster, and how a
  pack is made, checked and published.
- [Building a country](https://github.com/lechup/django-osm-locations/blob/master/docs/building.md): `make country-db` and the steps by
  hand, updating, the index's rollback and cleanup, supported countries,
  adding one, and memory during large imports.
- [The data model](https://github.com/lechup/django-osm-locations/blob/master/docs/data-model.md): models, ancestry, addresses,
  population, translations, slugs, the subdomain and old-slug middleware.
- [Reference](https://github.com/lechup/django-osm-locations/blob/master/docs/reference.md): every setting and management command.
- [Development](https://github.com/lechup/django-osm-locations/blob/master/docs/development.md): the stacks, tests, the demo, and
  measurements.

## License

BSD 3-Clause — see [LICENSE](https://github.com/lechup/django-osm-locations/blob/master/LICENSE).

Note that this covers the **code**, not the data. OpenStreetMap is published
under the [Open Database License](https://www.openstreetmap.org/copyright), so
a database you build by running `locations_import` is an ODbL-derived database
and carries that license's attribution and share-alike obligations, whatever
license this package uses.

The same applies to any index published from it, and there the obligation is
ours rather than yours: a published snapshot is a derivative database, offered
under ODbL, and carries

> © OpenStreetMap contributors

Coastlines come from [osmdata.openstreetmap.de](https://osmdata.openstreetmap.de),
which is ODbL for the same reason.

Population that OSM does not give comes from [Wikidata](https://www.wikidata.org),
which is CC0 and asks for no attribution.

Poland's addresses that OSM does not have come from PRG, the national register
of GUGiK (Państwowy Rejestr Granic). Its data are free of charge and of any
licence, for any use (Prawo geodezyjne i kartograficzne, art. 40a ust. 2 pkt 1
lit. a and art. 40c ust. 5); they are attributed as "PRG, GUGiK" all the same.

Finland's addresses that OSM does not have come from Ryhti, the register of
the Finnish Environment Institute, under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): "Lähde: Syke Ryhti".
Switzerland's and Liechtenstein's come from the official directory of building
addresses that the Federal Office of Topography publishes (Liechtenstein's is
its Amt für Tiefbau und Geoinformation's), under
[swisstopo's terms of use for free geodata](https://www.swisstopo.admin.ch/ogd-conditions):
"Federal Office of Topography swisstopo".
Austria's come from the address register of the Bundesamt für Eich- und
Vermessungswesen (BEV), its data of a reference date, under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/):
"© Österreichisches Adressregister, Stichtagsdaten vom" and the date.
Belgium's come from BeST-Address, which the FPS BOSA makes of the three
regions' registers, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
each region credited as its own licence asks: "Bron: Digitaal Vlaanderen",
"Source : Service public de Wallonie (SPW) - ICAR - Points d'adresses" with
the date of its data, and "BeSt Brussels, paradigm.brussels" (CC0).
Each pack's `NOTICE` gives the credits and licences of its data.
