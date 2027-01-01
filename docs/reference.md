# Reference

## Settings

Every setting the package reads. All are optional except where a feature
needs one, as the last column says.

| Setting | Default | What it does |
|---|---|---|
| `LOCATIONS_OPENSEARCH_HOSTS` | `["http://127.0.0.1:9200"]` | the cluster, as opensearch-py takes it; needed for search, the API, indexing and packs |
| `LOCATIONS_OPENSEARCH_INDEX_PREFIX` | `"locations"` | the start of every alias and index name; two sites on one cluster set different ones (see [Several sites](packs.md#several-sites-one-cluster)) |
| `LOCATIONS_OPENSEARCH_CLIENT_KWARGS` | `{}` | further arguments to the OpenSearch client — credentials, TLS, timeouts — over its defaults of `timeout=30`, `retry_on_timeout=True`, `max_retries=3` |
| `LOCATIONS_SEARCH_TIMEOUT` | `"2s"` | the time limit of each search request the API sends; one that runs out answers with what it found; `None` for no limit |
| `LOCATIONS_TYPE_BOOSTS` | countries 8, country subareas 5, places 4, place subareas 2, streets 1, addresses 0.5 | the weight of each type in a mixed search; a table given replaces the default whole, and a type it leaves out weighs 1 (see [Relevance](api.md#relevance)) |
| `LOCATIONS_ANCESTOR_NAMES_CACHE_TIMEOUT` | `3600` | seconds the translated names of ancestors are kept in Django's default cache, for `?lang=`; `0` asks the index each time |
| `LOCATIONS_OLD_SLUG_TIMEOUT` | `5` | seconds the searches of one 404 for old slugs are given together, a second at least: a number, or `"5s"` and `"1500ms"`; a cluster that does not answer in them leaves the 404 as it was (see [Old slugs](data-model.md#old-slugs)) |
| `LOCATIONS_OLD_SLUG_SEGMENTS` | `8` | how many of a 404's path's last segments shaped like slugs are looked up as old slugs (see [Old slugs](data-model.md#old-slugs)) |
| `LOCATIONS_OLD_SLUG_CACHE_TIMEOUT` | `86400` | seconds an old slug's answer is kept in Django's default cache, one that found nothing 300 at most (see [Old slugs](data-model.md#old-slugs)) |
| `ROOT_URL` | none | the site's apex host, `example.com`; needed by `PlaceSubdomainMiddleware` |
| `LOCATIONS_RESERVED_SUBDOMAINS` | `www`, `api`, `admin`, `static`, `media`, `mail` | subdomains that are not places |
| `LOCATIONS_DATA_DIR` | `<BASE_DIR>/osm_data` | where extracts are downloaded; the working directory stands in for a missing `BASE_DIR` |
| `LOCATIONS_CACHE_DIR` | `<BASE_DIR>` | where the node index file and `wikidata-population.json` are written |
| `LOCATIONS_LOCATION_STORAGE` | `flex_mem` | libosmium's node location index (see [Memory](building.md#memory-during-large-imports)) |
| `LOCATIONS_DISK_CACHE` | `False` | `True` makes `sparse_file_array` the default storage |
| `LOCATIONS_WRITE_BATCH_SIZE` | `1000` | rows per bulk write during the import; an update costs more per row the more rows a batch has (Django's `bulk_update`: 5,000 of Poland's addresses took 20–32 s at once, 15–23 s in batches of 1,000) |
| `LOCATIONS_SHOW_PROGRESS` | `None`: when stderr is a terminal | draw progress bars always (`True`) or never (`False`) |
| `LOCATIONS_LAND_POLYGONS_TABLE` | `None` | the table of land polygons the clip reads and `locations_load_land_polygons` writes; needed to clip borders |
| `LOCATIONS_WIKIDATA_POPULATION` | `True` | `False` turns off the Wikidata population step of `locations_recalculate_all` |
| `LOCATIONS_REGISTRY_ADDRESSES` | `True` | `False` leaves out the addresses a country's register adds, Poland's PRG, Finland's Ryhti, swisstopo's directories of Switzerland and Liechtenstein, Austria's BEV and Belgium's BeST-Address (see [Addresses from a country's register](data-model.md#addresses-from-a-countrys-register)) |

The package also reads `DEBUG` (the long commands turn Django's query log off
when it is on), `MIDDLEWARE` (the subdomain middleware asks the old-slug
resolver only when `OldSlugRedirectMiddleware` is installed) and Django's
default cache.

## Management commands

Countries are named by importer name (`poland`) or by ISO token (`pl`); which
one a command takes is in [Importer names and ISO tokens](building.md#importer-names-and-iso-tokens).

### Importing and updating

| Command | What it does |
|---|---|
| `locations_import <country>...` | download (if missing) and import extracts; `-u/--update` downloads again, `-i/--import-only` and `-m/--merge-only` run one half, `-r/--repo` another download server |
| `locations_add_registry_addresses <country>` | add the houses of the country's register OSM has not, and its postcodes to OSM's that have none, to a database already imported, in place of those it added before; `-u/--update` downloads it again. Before the recalculation |
| `locations_update <country>...` | apply the OSM diffs since each extract the import reads, reimport, clip to the land, recalculate and reindex; an update that stopped is imported again; `-n/--dry-run`, `--max-size` kB per run (102400), `--no-recalculate`, `--no-reindex`, `--replace-all` |
| `locations_load_land_polygons <shapefile>` | load the coastline's land polygons for the clip; `--table` |
| `locations_clip_borders_to_land [types]` | trim borders to the coastline; `--country`, `--table`, `--resubdivide`, `--dry-run` |
| `locations_check_coverage <country>` | how much of the country its regions and municipalities cover, and the largest gaps; `--json FILE`, `--require PERCENT`, `--extract`, `--no-water` |

### Recalculating

| Command | What it does |
|---|---|
| `locations_recalculate_all` | every derived field, in order: areas, Wikidata population, slugs and ancestry by level; `--country`, `--from PHASE`, `--one-pass` (not with `--country`) |
| `locations_recalculate_areas_and_lengths` | areas and lengths alone |
| `locations_recalculate_slugs [types]` | slugs alone |
| `locations_recalculate_denormalized_fields --search-vector-only` | the search vectors alone, from the ancestry the rows have. The ancestry itself is a step of `locations_recalculate_all`, refused on its own |

### The search index

| Command | What it does |
|---|---|
| `locations_reindex [types]` | build new indexes from PostGIS, check their counts and move the aliases; `--country`, `--replace-all`, `-n/--dry-run`, `--no-promote`, `--tolerance N` (0), `--batch-size` (500), `--bulk-threads` (2), `--former-slugs FILE` (repeatable), `--no-progress` |
| `locations_index_status [types]` | database counts against what the aliases serve |
| `locations_index_cleanup [types]` | list indexes (`-l/--list`), report or `--delete` superseded ones beyond `-k/--keep` (1), `--mark-built INDEX` (a whole build that could not say so), `--rollback` / `--forward` with `-c/--country` and `--apply`, `-n/--dry-run` |
| `locations_build_group_country <group>` | the country document of a country imported in parts, from its loaded parts; `--snapshot` |

### Packs

| Command | What it does |
|---|---|
| `locations_export_snapshot [iso]` | snapshot what the aliases serve for a country; `--name`, `--root` (`/snapshots`) |
| `locations_import_snapshot [pack]` | restore a pack and add it to the aliases; `--in DIR`, `--root` (`/snapshots`), `--group`, `--host-root` (`local/snapshots`), `--ignore-version`, `--list` |
| `locations_dump_slugs <out>` | the loaded packs' slugs, for the next build's `--former-slugs` |
| `locations_dump_pack <out>` | the loaded pack's places and divisions, small, as JSON lines |
| `locations_check_pack <iso> old\|new --dir DIR` | ask the loaded pack the API's and a person's questions; `--only api\|search`, `--loose-city`, `--no-samples` |
| `locations_check_geonames <cities500.txt> <packs dir> <out.json>` | look for GeoNames' towns in each dumped pack; `--min-population` (1000) |
| `locations_compare_packs <iso> <old> <new> <dir>` | judge the new pack against the old, write `quality.json`, exit 1 to hold; `--verdicts`, `--quality`, `--built-with`, `--commit` |

### Repairing packs

Each works on the live indexes, without the database, and takes `--dry-run`.
See [What an older pack lacks](packs.md#what-an-older-pack-lacks).

| Command | What it does |
|---|---|
| `locations_repair_ancestry` | remove repeated, circular and inverted ancestry |
| `locations_repair_search_fields` | add the whole-word fields and `place_names` |
| `locations_repair_addresses` | join each street's pieces, link addresses to the street they name in their place, keep one address per house |
| `locations_repair_slugs` | give each house sharing a slug one of its own |
| `locations_repair_twins` | mark the places that are a district's twin |
| `locations_repair_merged_ids <country> <extract>` | write merged rows' OSM ids onto the locations they went into, read from the extract |

Nothing here removes rows from the database. Earlier versions shipped
`locations_clear_merged`, `locations_clear_not_in_country` and
`locations_clear_place_not_defined`, which deleted rows the import had flagged;
those are gone. Rows flagged as merged simply stay in PostGIS and are left out
of the index.
