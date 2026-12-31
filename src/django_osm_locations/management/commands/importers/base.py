import re
import os
import tempfile
from array import array
from contextlib import contextmanager
from datetime import datetime

from django.conf import settings
from django.contrib.gis.geos import GEOSGeometry, MultiLineString, LineString, Polygon, Point, MultiPolygon
from django.contrib.gis.geos.error import GEOSException
from django.contrib.postgres.aggregates.general import ArrayAgg
from django.db import connection, transaction
from django.contrib.gis.db.models.aggregates import Union
from django.contrib.gis.db.models.functions import PointOnSurface
from django.db.models import Count, Min
from tqdm import tqdm

from .. import Address, Country, CountrySubarea, Place, PlaceSubarea, Street, \
    MergeMultiline, array_agg_ordered
from .... import registries
from ....conf import get_cache_dir
from ....utils.extracts import is_sorted
from ....utils.progress import progress, show_progress_default  # noqa: F401
from ....utils.romanize import in_latin_letters
from ....utils.same_place import differently_written, same_place
from ....utils.wikidata import item_id
from ....utils.settlements import streets_of


# pyosmium and shapely are only needed to parse a .pbf extract. Import them
# lazily so that merely importing this module -- which Django does whenever it
# enumerates management commands -- does not hard-fail without the extras.
def _load_osmium():
    try:
        import osmium
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ImportError(
            "Parsing OSM extracts needs pyosmium. "
            "Install it with: pip install 'django-osm-locations[importers]'"
        ) from exc
    return osmium


def _load_polygonize_full():
    try:
        from shapely.ops import polygonize_full
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ImportError(
            "Building borders from OSM ways needs Shapely. "
            "Install it with: pip install 'django-osm-locations[importers]'"
        ) from exc
    return polygonize_full


def _location_storage():
    """
    Which libosmium index backs the node-location lookup.

    libosmium resolves way geometry itself, which is what replaced the
    hand-rolled node cache. ``flex_mem`` keeps the index in RAM and is fine up
    to country size; the ``*_file_array`` variants spill to disk for larger
    extracts. Override with ``LOCATIONS_LOCATION_STORAGE``, or set
    ``LOCATIONS_DISK_CACHE`` for a disk-backed default.
    """
    configured = getattr(settings, 'LOCATIONS_LOCATION_STORAGE', None)
    if configured:
        return str(configured)
    if getattr(settings, 'LOCATIONS_DISK_CACHE', False):
        return 'sparse_file_array'
    return 'flex_mem'


def _ring_area(points):
    """A ring's area in square degrees, by the shoelace: enough to tell the largest."""
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]))) / 2


def _largest_ring_point(rings):
    """
    Where a building drawn as a multipolygon is: the average of its largest
    outer ring, as a building way is at its outline's -- two buildings drawn
    as one would put it between them, inside neither.
    """
    points = max(rings, key=_ring_area, default=[])
    if not points:
        return None
    return Point(sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))


class _Ids:
    """Collects the ids of the relations that pass the filters before it."""

    def __init__(self, ids):
        self.ids = ids

    def relation(self, relation):
        self.ids.append(relation.id)


class _Outlines:
    """Hands each multipolygon assembled on, while it is valid: ``(relation id, tags, outer rings)``."""

    def __init__(self, found):
        self.found = found

    def area(self, area):
        self.found.append((area.orig_id(), {tag.k: tag.v for tag in area.tags},
                           [[(n.lon, n.lat) for n in ring if n.location.valid()]
                            for ring in area.outer_rings()]))


@contextmanager
def _location_index():
    """
    The node-location index, with somewhere for a file-backed one to live.

    A ``*_file_array`` index is only file-backed when libosmium is given a
    file: the bare type name is accepted and maps anonymous memory instead,
    so it is as resident as ``flex_mem`` while reading as though it were not.
    Asking for ``sparse_file_array`` on a 4.8GB France extract still grew by
    twelve gigabytes in three minutes, which is enough for systemd-oomd to
    take the desktop session down -- with the file named, the same pass holds
    about 200MB of private memory and the rest is page cache the kernel can
    drop.

    The file goes next to the other caches and is removed afterwards. It is
    the size of the extract's node table -- roughly 16 bytes a node, so tens
    of gigabytes for a large country -- and nothing reads it once the pass
    that wrote it has finished.
    """
    spec = _location_storage()
    if ',' in spec or not spec.endswith('_file_array'):
        # an explicit path, or an index that was never going to touch disk
        yield spec
        return

    directory = get_cache_dir()
    os.makedirs(directory, exist_ok=True)
    handle, path = tempfile.mkstemp(
        prefix='osm-node-locations-', suffix='.idx', dir=directory)
    os.close(handle)
    try:
        yield '{},{}'.format(spec, path)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass



class CoordinateView:
    """
    A read-only ``(lon, lat)`` sequence over a flat ``array('d')``.

    Way coordinates are stored flat to keep a country-sized import in memory,
    but everything that consumes them -- the tag predicates, LineString, the
    closed-way check -- expects pairs. This presents the flat buffer as pairs
    without copying it.
    """

    __slots__ = ('_flat',)

    def __init__(self, flat):
        self._flat = flat

    def __len__(self):
        return len(self._flat) // 2

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return self._flat[index * 2], self._flat[index * 2 + 1]

    def __iter__(self):
        flat = self._flat
        for i in range(0, len(flat), 2):
            yield flat[i], flat[i + 1]

    def __bool__(self):
        return len(self._flat) > 0


class BatchUpserter:
    """
    Accumulate ``update_or_create``-shaped writes and apply them in batches.

    One ``update_or_create`` per object costs a SELECT and an INSERT/UPDATE
    round trip each, which is what made writing a country's streets the slowest
    part of an import by a wide margin. This buffers them, resolves a whole
    batch's existing rows in a single query, and applies the rest with
    ``bulk_create`` / ``bulk_update``.

    ``bulk_create`` and ``bulk_update`` bypass ``Model.save()`` and therefore
    the ``_presave_*`` hooks, so the hooks are invoked explicitly here. Their
    names also say which fields they derive -- ``_presave_bbox`` produces
    ``bbox`` -- so the update field list stays correct without a second list to
    maintain.

    A row whose every field it would write holds the same value already is not
    written at all. An import run again over a database that has its rows --
    ``locations_update``, or a register's addresses added a second time --
    rewrote every one: Poland's 492,200 register houses, unchanged, took 36
    minutes, 3 to 4.4 s for each 1,000.
    """

    #: Rows created before the table's statistics are first refreshed; after
    #: that, each time the count doubles.
    ANALYZE_FROM = 10000

    def __init__(self, model, lookup_field, batch_size=1000):
        self.model = model
        self.lookup_field = lookup_field
        self.batch_size = batch_size
        self._pending = {}
        self.created = 0
        self.updated = 0
        self.unchanged = 0
        self._analyzed_at = 0

    @property
    def derived_fields(self):
        prefix = '_presave_'
        return {
            name[len(prefix):]
            for name in self.model._save_hooks()
            if name.startswith(prefix)
        }

    def add(self, lookup_value, defaults):
        # last write wins within a batch, matching repeated update_or_create
        self._pending[lookup_value] = defaults
        if len(self._pending) >= self.batch_size:
            self.flush()

    def flush(self):
        if not self._pending:
            return

        lookup = self.lookup_field
        pending, self._pending = self._pending, {}

        existing = {
            getattr(obj, lookup): obj
            for obj in self.model.objects.filter(**{'%s__in' % lookup: list(pending)})
        }

        derived = self.derived_fields
        to_create, to_update, changed_fields = [], [], set()
        for lookup_value, defaults in pending.items():
            obj = existing.get(lookup_value)
            if obj is None:
                obj = self.model(**{lookup: lookup_value}, **defaults)
                obj._presave()
                to_create.append(obj)
            else:
                # what the update would write, as it is now: the hooks assign
                # their fields anew rather than change them in place
                written = set(defaults) | derived
                before = {field: getattr(obj, field) for field in written}
                for field, value in defaults.items():
                    setattr(obj, field, value)
                self._recentre(obj, defaults, before)
                obj._presave()
                if all(self._same(field, value, getattr(obj, field)) for field, value in before.items()):
                    self.unchanged += 1
                    continue
                to_update.append(obj)
                changed_fields.update(defaults)

        with transaction.atomic(), self._without_jit():
            if to_create:
                self.model.objects.bulk_create(to_create, batch_size=self.batch_size)
                self.created += len(to_create)
            if to_update:
                fields = sorted(changed_fields | derived)
                self.model.objects.bulk_update(to_update, fields, batch_size=self.batch_size)
                self.updated += len(to_update)
        self._refresh_statistics()

    def _recentre(self, obj, defaults, before):
        """
        A centre the hook gave a line is of the line as it was: of a changed
        line it is taken anew, as a fresh import takes it.

        The hook keeps a centre already there, and the areas pass moves one
        only off its line, so a way extended past its old centre kept it, and
        a database brought up to date placed the street where a rebuild did
        not.
        """
        if 'lines' in defaults and 'center' not in defaults and 'center' in before \
                and not self._same('lines', before['lines'], obj.lines):
            obj.center = None

    def _same(self, field, old, new):
        """
        Whether the update would write ``field`` as it is. An import's
        geometry has no SRID, and is written in the field's, which is what
        the row read back has.
        """
        if isinstance(old, GEOSGeometry) and isinstance(new, GEOSGeometry):
            srid = self.model._meta.get_field(field).srid
            return (old.srid or srid) == (new.srid or srid) and old.equals_exact(new)
        return old == new

    @staticmethod
    @contextmanager
    def _without_jit():
        """
        PostgreSQL's JIT off for a batch's writes, back as it was after.

        ``bulk_update`` writes a CASE of a branch per row for each field, and
        JIT compiled it all before running it: 1,000 rows of Poland's
        addresses took 4.4 s with it and 3 s without, 5,000 took 742 s with
        it and 20 s without. Local to the transaction, so a write that fails
        rolls the setting back with it.
        """
        if connection.vendor != 'postgresql':
            yield
            return
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('jit', true)")
            was = cursor.fetchone()[0]
            if was is not None:
                cursor.execute("SELECT set_config('jit', 'off', true)")
        yield
        if was is not None:
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('jit', %s, true)", [was])

    def _refresh_statistics(self):
        """
        Tell the planner how big the table has grown.

        A country's own database starts from a template whose tables were
        never analysed, and the whole import is one transaction, so autovacuum
        never sees a row of it. Without statistics a lookup of 1,000 ids is
        estimated at a million rows and planned as a sequential scan: every
        batch read the whole table, and the Netherlands' addresses slowed to
        940,000 an hour by the eighth million. ANALYZE inside the transaction
        counts the rows it inserted, so the lookups go back to the index.
        """
        if self.created < max(self.ANALYZE_FROM, 2 * self._analyzed_at):
            return
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute('ANALYZE "{}"'.format(self.model._meta.db_table))
        self._analyzed_at = self.created


#: ``name:<suffix>`` keys that are not languages at all.
#:
#: OSM overloads the namespace with grammar and provenance, and this is not a
#: corner case: ``name:genitive`` is the single most common ``name:*`` tag in
#: the Poland extract at 49,118 occurrences, ahead of every real language.
#: Taking everything after the colon would index Polish noun declensions as
#: though they were locales.
NON_LANGUAGE_NAME_KEYS = frozenset({
    'genitive', 'prefix', 'suffix', 'adjective', 'abbreviation',
    'etymology', 'start_date', 'end_date', 'botanical', 'source',
    'wikipedia', 'wikidata', 'left', 'right', 'signed', 'pronunciation',
})

#: A language tag: two or three letters, optionally with a script or region
#: subtag -- pl, csb, zh-Hant, pt-BR. Anything else is a convention we have
#: not seen and would rather skip than mistake for a locale.
LANGUAGE_TAG = re.compile(r'^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$')


def language_names(tags):
    """
    Translations of ``name``, keyed by language.

    Skips the grammatical and provenance suffixes above, and anything that
    does not look like a language tag.
    """
    names = {}
    for key in tags:
        if not key.startswith('name:'):
            continue
        suffix = key[len('name:'):]
        if suffix in NON_LANGUAGE_NAME_KEYS or not LANGUAGE_TAG.match(suffix):
            continue
        value = tags.get(key)
        if value:
            names[suffix] = value
    return names


class BaseImporter(object):
    #: How this country identifies itself. Declaring it here rather than in a
    #: table somewhere else is what makes adding a country a one-file job: the
    #: registry finds the class, the download path and the Country row both
    #: come from these, and nothing else has to be edited.
    #:
    #: ``geofabrik_name`` is the stem Geofabrik uses in the download URL, and
    #: doubles as the name typed on the command line.
    geofabrik_name = None
    geofabrik_path = 'europe/'
    #: The name typed on the command line, when it is not the extract's: a
    #: country inside another's extract, as San Marino is inside Italy's.
    name = None
    #: (min lon, min lat, max lon, max lat) to read of the extract, for such a
    #: country: the corner it sits in is cut out first, and only that is read.
    extract_bbox = None
    #: The name that imports a whole set of these, when this is part of a
    #: country imported a piece at a time: ``united-states`` for each state.
    group = None
    #: For such a part: the whole country's extract, path and name, that the
    #: borders a part's own extract cuts off are taken from. Only the
    #: relations ``is_border_relation`` accepts are read of it.
    borders_from = None
    #: Neighbours' extracts, path and name, a member way of those borders is
    #: looked for in when the whole country's extract lacks it too.
    borders_fill_from = ()

    @classmethod
    def index_token_for(cls):
        """
        What tells this one's indexes and pack apart from the rest: the
        country's ISO code, or a state's ``us-ca`` when a country comes in
        parts that each have to be replaced on their own.
        """
        return cls.iso2.lower()
    #: Further extracts holding parts of the country, as ``path/name`` --
    #: ``'africa/canary-islands'`` for Spain. They are merged with the main
    #: one into a single file before the import reads it.
    extra_extracts = ()
    country_name = None
    country_slug = None
    iso2 = None
    iso3 = None
    un = None

    #: What has to cover the country before a pack of it is published (see
    #: locations_check_coverage): its regions -- voivodeships, län, Länder --
    #: and its municipalities -- gminy, kommuner, Gemeinden. Each is a tuple of
    #: (model, admin levels), whatever model the tier is stored as: Poland's
    #: gminy are ``('countrysubarea', (7,))``, Sweden's kommuner
    #: ``('place', (7,))``. None derives the tier from the levels an
    #: AdminLevelImporter declares; ``()`` says the country has none, as the
    #: Vatican has no municipality and Monaco no region.
    coverage_regions = None
    coverage_municipalities = None

    #: Territories of the country that neither tier is meant to cover, by the
    #: OSM relation of their border: Svalbard and Jan Mayen are Norway's and in
    #: no kommune. They are taken off the country before its coverage is
    #: measured, and named in the report; the pack keeps them.
    coverage_outside = ()

    @classmethod
    def coverage_tiers(cls):
        """
        ``{'regions': tier, 'municipalities': tier}``; a tier is None when it is
        neither declared nor derivable, which is not the same as declared empty.
        """
        divisions = sorted(int(level) for level in getattr(cls, 'countrysubarea_levels', ()))
        places = tuple(int(level) for level in getattr(cls, 'place_levels', ()))
        regions, municipalities = cls.coverage_regions, cls.coverage_municipalities
        if regions is None and divisions:
            regions = (('countrysubarea', (divisions[0],)),)
        if municipalities is None and places:
            municipalities = (('place', places),)
        return {'regions': regions, 'municipalities': municipalities}

    whitelist_tags =['name', 'admin_level', 'boundary', 'place', 'highway', 'population',
                      'ISO3166-1', 'ISO3166-1:alpha2',
                      # An address states which street and settlement it is on,
                      # which 0.6% of roads do for themselves.
                      'addr:housenumber', 'addr:street', 'addr:city', 'addr:place',
                      'addr:postcode',
                      # The item to ask for a population OSM does not have:
                      # see utils.wikidata.
                      'wikidata']
    location_models_mergable = [CountrySubarea, Place, PlaceSubarea, Street]
    location_models_not_mergable = []
    location_models = location_models_mergable + location_models_not_mergable

    def __init__(self, country_slug, file_path, verbose=0, show_progress=None):
        self.country = Country.objects.get(slug=country_slug)

        self.file_path = file_path
        self.verbose = verbose
        # None leaves it to terminal detection; a command with -v 0 passes False
        self.show_progress = show_progress

        # Relations and ways we keep are a small subset of the extract, so plain
        # dicts are fine. Node coordinates are *not* kept here at all: libosmium
        # resolves way geometry during the read, which is what removed the need
        # for the packed coordinate store this importer used to carry.
        self.relations = {}
        self.ways = {}
        self.nodes = {}

        # ids referenced by relations we kept, so pass two knows what to retain
        self.needed_way_ids = set()
        self.needed_node_ids = set()

        # An extract is a rectangle, not a country: Denmark's reaches into
        # Germany and Sweden, Norway's into Finland and Russia. The country's
        # own admin_level=2 relation is in there too, so it is used to reject
        # everything that is not actually in the country.
        self.country_boundary_members = None
        self.country_boundary = None      # prepared, for membership tests
        self.country_border = None        # the geometry itself
        self.country_boundary_tags = None # its tags: what the country is called in other languages

        # Writes are buffered: one update_or_create per object dominated import
        # time. Keyed by the OSM id field each import path looks up on, and
        # created when that path first writes rather than declared here. The
        # declaration used to be a fixed list, and the address pass arrived with
        # two lookup fields of its own that nobody added to it -- a KeyError 52
        # minutes into a real import, after every other pass had succeeded.
        self.write_batch_size = int(
            getattr(settings, 'LOCATIONS_WRITE_BATCH_SIZE', 1000) or 1000)
        self.writers = {}

        # place can be imported from relation - it's center is node that later is imported also as new place
        # we use that cache to cache nodes_ids of relation centers, so that we won't have duplicates
        # see: https://www.openstreetmap.org/relation/3267973
        self.already_imported_places_node_ids = set()

    # ------------------------------------------------------------------ hooks
    #
    # Country importers differ in more than which admin_level means what. Poland
    # has to collapse a city and the county sharing its name; the UK's four
    # constituent countries are level-4 subdivisions that arguably belong
    # somewhere else entirely. Rather than each such country overriding
    # do_import or do_merge wholesale and remembering to call super(), they hook
    # in at a named point.
    #
    # All four are no-ops. Override what you need; there is no need to chain.

    #: The country's own registers of addresses: the houses OSM has not, and
    #: the postcodes its own lack. See django_osm_locations.registries.
    registries = ()

    def before_import(self):
        """
        Run after the extract is parsed, before anything is written.

        Everything parsed is available -- self.relations, self.ways, self.nodes
        and the country boundary -- so this is where to inspect or adjust what
        is about to be imported.
        """

    def after_import(self):
        """
        Run once every relation, way and node has been written.

        The rows exist and the country border is set, so this is where to
        reshape them: promote something, split something, fix a country's own
        idea of itself.
        """

    def before_merge(self):
        """Run at the start of do_merge, before any duplicate is resolved."""

    def after_merge(self):
        """Run once merging has finished."""

    def do_import(self):
        self._parse_and_cache()

        # save cache to db
        start_all = datetime.now()
        print("Import started %s.\n" % start_all)

        self.before_import()

        start = datetime.now()
        print("Importing Relations %s ..." % start)
        with transaction.atomic():
            self._import_relations()
            self._flush_writes()
        end = datetime.now()
        print("Importing Relations ended: %s, took: %s!\n" % (end, end - start))

        start = datetime.now()
        print("Importing Ways %s ..." % start)
        with transaction.atomic():
            self._import_ways()
            self._flush_writes()
        end = datetime.now()
        print("Importing Ways ended: %s, took: %s!\n" % (end, end - start))

        start = datetime.now()
        print("Importing Coords and Nodes %s ..." % start)
        with transaction.atomic():
            self._import_nodes()
            self._flush_writes()
        end = datetime.now()
        print("Importing Coords and Nodes ended: %s, took: %s!\n" % (end, end - start))

        self.do_update_country_border()
        self.do_update_country_names()

        # After the border, because each address is filtered against it as it
        # arrives, and this pass keeps nothing to filter afterwards.
        with transaction.atomic():
            self.import_addresses()

        # Once OSM's are written: a register adds what they have not.
        if registries.enabled():
            for registry in self.registries:
                registry.add_addresses(self)

        self.after_import()

        end = datetime.now()
        print("Importing ended: %s, took: %s." % (end, end - start_all))

    def do_merge(self):
        """
        Use this method in child class to merge locations (eg. multiple entries of same street or city subarea)

        Country-specific work belongs in before_merge or after_merge rather than
        in an override of this method.
        """
        self.before_merge()

        # remove duplicates from places
        self._merge_places()

        # remove duplicates from locations below places eg:
        # districts drawn as two relations, and streets (one street can be
        # saved as more than one line in OSM)
        places = self.country.places.not_merged().exclude(border=None)
        self._merge_district_borders(places)
        places_count = places.count()
        joined = []
        for place in progress(places.iterator(), total=places_count,
                desc='Doing merge of Places...', leave=False):
            joined += self._merge_place_streets(place) or []
        self._centre_joined_streets(joined)

        self._merge_district_points()

        self.after_merge()

    def do_update_country_border(self):
        """
        Rebuild the border of the country this importer was constructed for.

        The extract's own admin_level=2 relation is used when it was found,
        which is both more accurate and safe in a database holding several
        countries. Unioning the subareas, the older approach, took every
        CountrySubarea in the database regardless of which country it belonged
        to -- with Poland and Denmark both imported that gave Denmark a border
        stretching to the Bug.

        Instance method so that ``do_import`` can call it as
        ``self.do_update_country_border()`` and country importers can override
        it (see ``PolandImporter``).
        """
        if self.country_border is not None:
            self.country.border = self._merge_multipolygon(self.country_border)
            self.country.save(update_fields=['border', 'bbox', 'center', 'area'])
            print("Border of %s taken from the extract.\n" % self.country)
            return
        self._rebuild_country_border(self.country)

    def do_update_country_names(self):
        """
        What the country is called in other languages, from its admin_level=2 relation.

        The Country row is made from what the importer declares -- a name and
        a slug -- and the relation was read for its border alone, so no
        country had a translation. Asked in English, every path began
        "Ísland", in German "Lëtzebuerg", in Polish "Éire / Ireland", while
        each region under the country was translated; and "Irlandia" did not
        find Ireland. A translation the row has and the relation does not is
        kept.

        Only from a country's relation: a state of the United States is
        imported with its own as the border, and California is not what the
        United States is called in English. And no other language's Latin
        letters where the country writes its name in them: Iceland's relation
        has name:ja-Latn and name:sr-Latn, and a language with no translation
        of its own is given the name romanized (api.localize.latin_name) --
        "Ísland" asked for in en-GB came out a Japanese transcription.
        """
        tags = self.country_boundary_tags or {}
        if tags.get('admin_level') != '2':
            return
        names = language_names(tags)
        if in_latin_letters(tags.get('name') or self.country.name):
            names = {key: value for key, value in names.items() if not key.endswith('-Latn')}
        if not names:
            return
        merged = dict(self.country.names or {}, **names)
        if merged == self.country.names:
            return
        self.country.names = merged
        self.country.save(update_fields=['names'])
        print("Names of %s taken from the extract: %d languages.\n" % (self.country, len(names)))

    @classmethod
    def update_country_border(cls, slug):
        """
        Rebuild a country border without instantiating an importer -- used by
        the ``locations_clear_not_in_country`` management command.
        """
        cls._rebuild_country_border(Country.objects.get(slug=slug))

    @classmethod
    def _rebuild_country_border(cls, country):
        """
        Union every country subarea into the country border.

        Done by PostGIS rather than in Python: accumulating
        ``border += subarea.border`` pulled every subarea geometry into memory
        and rebuilt a progressively larger MultiPolygon on each iteration, which
        is quadratic in both time and allocation over thousands of subareas.

        NOTE: this merges *every* CountrySubarea in the database, not only the
        ones belonging to ``country``. That is the long-standing behaviour and
        is correct for a single-country database; importers for a second
        country should override ``do_update_country_border`` (as Poland does)
        until the subareas carry a country foreign key.
        """
        print("Update'ing {} border....".format(country))
        border = CountrySubarea.objects.exclude(border=None).aggregate(
            border=Union('border'),
        )['border']
        if border is None:
            return
        if isinstance(border, Polygon):
            border = MultiPolygon(border)
        country.border = cls._merge_multipolygon(border)
        # Save the derived fields too. With update_fields=['border'] the bbox,
        # center and area that _presave recomputes were discarded, leaving
        # country.bbox empty -- and since country.places filters on
        # bbox_polygon, the whole merge phase silently matched nothing.
        country.save(update_fields=['border', 'bbox', 'center', 'area'])

    def _progress(self, iterable=None, total=None, desc=None, unit='obj'):
        return progress(iterable, total=total, desc=desc, unit=unit,
                        show=self.show_progress)

    def _upsert(self, model, lookup_field, lookup_value, defaults):
        key = (model, lookup_field)
        writer = self.writers.get(key)
        if writer is None:
            writer = self.writers[key] = BatchUpserter(
                model, lookup_field, self.write_batch_size)
        writer.add(lookup_value, defaults)

    def _flush_writes(self):
        for writer in self.writers.values():
            writer.flush()

    def _parse_and_cache(self):
        """
        Read the extract and keep only what the import needs.

        Two passes, not four. libosmium applies the tag filters in C++ and
        resolves node locations itself, so only the handful of objects this
        importer actually cares about ever cross into Python -- on a country
        extract that is thousands of objects rather than hundreds of millions.

        Pass one collects the relations we keep and notes which ways and nodes
        they refer to. Pass two reads ways and nodes with locations attached,
        keeping those the relations need plus those that are locations in their
        own right (named highways, place nodes).
        """
        start_all = datetime.now()
        print("Parsing for %s started %s.\n" % (self.country, start_all))

        self._parse_relations()
        self._parse_ways()
        self._build_country_boundary()
        self._parse_nodes()

        end = datetime.now()
        print("Parsing ended: %s, took: %s!\n" % (end, end - start_all))

    @classmethod
    def _wanted_tag(cls, key):
        """
        Whether a tag is worth carrying through the parse.

        ``name:<lang>`` is wanted but cannot be whitelisted by name -- there
        are 380 such keys in the Poland extract alone. The language test runs
        here rather than at import time so that ``name:genitive`` and its
        kind, which are grammar rather than locales and outnumber every real
        language, are never cached at all.
        """
        if key in cls.whitelist_tags:
            return True
        if key.startswith('name:'):
            suffix = key[len('name:'):]
            return suffix not in NON_LANGUAGE_NAME_KEYS and bool(LANGUAGE_TAG.match(suffix))
        return False

    @classmethod
    def _tags_to_dict(cls, obj):
        """OSM tags as a plain dict, reduced to what the import needs."""
        return {tag.k: tag.v for tag in obj.tags if cls._wanted_tag(tag.k)}

    def _parse_relations(self):
        start = datetime.now()
        print("Reading Relations %s ..." % start)
        osmium = _load_osmium()

        processor = (
            osmium.FileProcessor(self.file_path, osmium.osm.RELATION)
            .with_filter(osmium.filter.EmptyTagFilter())
        )
        for relation in self._progress(processor, desc='relations', unit='rel'):
            members = [
                (member.ref, member.type, member.role)
                for member in relation.members
            ]
            tags = self._tags_to_dict(relation)
            kind = relation.tags.get('type')
            if kind in self.AREA_RELATION_TYPES:
                # an outline's type, for _is_relation_district_area; not every
                # type -- an associatedStreet's would reach _is_relation_street,
                # which has never seen one, as type was never kept
                tags['type'] = kind
            if self._is_country_boundary(tags):
                self.country_boundary_members = members
                self.country_boundary_tags = tags
                for ref, kind, _role in members:
                    if kind == 'w':
                        self.needed_way_ids.add(ref)
            if not self._is_relation_to_cache(relation.id, tags, members):
                continue
            self.relations[relation.id] = (tags, members)
            for ref, kind, _role in members:
                if kind == 'w':
                    self.needed_way_ids.add(ref)
                elif kind == 'n':
                    self.needed_node_ids.add(ref)

        end = datetime.now()
        print("Relations read: %s, took: %s! (%d kept)\n" % (
            end, end - start, len(self.relations)))

    def _parse_ways(self):
        """
        Read ways with their geometry already resolved.

        Nodes must be in the entity mask for libosmium to build the location
        index, but ``EntityFilter`` drops them again in C++ so only ways cross
        into Python. That distinction is the whole point: letting every node
        reach Python is slower than the four-pass approach it replaced.
        """
        start = datetime.now()
        print("Reading Ways %s ..." % start)
        osmium = _load_osmium()

        with _location_index() as storage:
            processor = (
                osmium.FileProcessor(self.file_path, osmium.osm.WAY | osmium.osm.NODE)
                .with_locations(storage)
                .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
            )
            for way in self._progress(processor, desc='ways', unit='way'):
                self._keep_way(way)

        end = datetime.now()
        print("Ways read: %s, took: %s! (%d kept)\n" % (end, end - start, len(self.ways)))

    def _parse_nodes(self):
        """
        Read the nodes that can become places, then any relation centres missed.

        Tagged nodes are selected in C++ by ``EmptyTagFilter``. Relation centre
        nodes are usually tagged and therefore already caught; the few that are
        not are fetched by id in a second, cheap filtered read.
        """
        start = datetime.now()
        print("Reading Nodes %s ..." % start)
        osmium = _load_osmium()

        processor = (
            osmium.FileProcessor(self.file_path, osmium.osm.NODE)
            .with_filter(osmium.filter.EmptyTagFilter())
        )
        for node in self._progress(processor, desc='nodes', unit='node'):
            self._keep_node(node)

        missing = [
            osm_id for osm_id in self.needed_node_ids if osm_id not in self.nodes
        ]
        if missing:
            by_id = (
                osmium.FileProcessor(self.file_path, osmium.osm.NODE)
                .with_filter(osmium.filter.IdFilter(missing))
            )
            for node in self._progress(by_id, total=len(missing), desc='centre nodes', unit='node'):
                self._keep_node(node, force=True)

        end = datetime.now()
        print("Nodes read: %s, took: %s! (%d kept, %d fetched by id)\n" % (
            end, end - start, len(self.nodes), len(missing)))

    # tag keys that can make an untagged-by-relation way interesting on its own
    way_keys_of_interest = ('highway', 'place')

    @staticmethod
    def _admin_level(tags):
        """
        The admin_level tag as an integer, or None.

        Kept on the row because it is what distinguishes a constituent country
        from a county from a gmina once several countries share a database.
        """
        try:
            return int(tags['admin_level'])
        except (KeyError, TypeError, ValueError):
            return None

    def _is_country_boundary(self, tags):
        """
        Whether this relation is the border of the country being imported.

        Matched on the ISO code rather than the name, because the name in the
        extract is the local one and can carry several languages at once --
        "Suomi / Finland", "België / Belgique / Belgien".
        """
        if tags.get('admin_level') != '2':
            return False
        code = tags.get('ISO3166-1') or tags.get('ISO3166-1:alpha2')
        return bool(code) and code.upper() == (self.country.iso2 or '').upper()

    def _build_country_boundary(self):
        """
        Turn the captured relation into a polygon to test membership against.

        Prepared, because this is asked once per imported object and a plain
        contains() over a country outline with tens of thousands of points is
        far too slow for that.
        """
        if not self.country_boundary_members:
            print("No admin_level=2 relation for %s in this extract; "
                  "importing everything it contains.\n" % self.country)
            return
        border = self._get_border_from_members(self.country_boundary_members)
        if border is None:
            print("Could not assemble a border for %s; "
                  "importing everything this extract contains.\n" % self.country)
            return
        self.country_border = border
        self.country_boundary = border.prepared
        print("Country boundary assembled for %s.\n" % self.country)
        open_ends = self._open_ends(self.country_boundary_members)
        if open_ends:
            # Alaska's said "assembled" with its mainland's ring open for want
            # of one way, and imported as a few Aleutian islands
            print("WARNING: the border of %s does not close: %d open ends, the first at %s. "
                  "What lies inside the open ring is left out; the extract lacks a way of it.\n"
                  % (self.country, len(open_ends), open_ends[0]))

    def _open_ends(self, members):
        """Where a relation's outer ways stop without meeting another; none, for a closed border."""
        from collections import Counter

        ends = Counter()
        for line in self._get_multiline_from_members(
                [m for m in members if m[1] == 'w' and m[2] != 'inner']) or ():
            ends[line.coords[0]] += 1
            ends[line.coords[-1]] += 1
        return sorted(point for point, count in ends.items() if count % 2)

    def _within_country(self, geometry):
        """
        Whether a location belongs to the country being imported.

        Anything is accepted when no boundary could be established, so a missing
        or broken level-2 relation degrades to the old behaviour rather than
        importing nothing at all.
        """
        if self.country_boundary is None or geometry is None:
            return True
        try:
            point = geometry if geometry.geom_type == 'Point' else geometry.point_on_surface
        except Exception:
            return True
        return self.country_boundary.contains(point)

    def _keep_way(self, way):
        needed = way.id in self.needed_way_ids
        if not needed:
            # Probe the C++ tag list before building a Python dict or touching
            # node locations: most ways in an extract are neither a street nor a
            # place outline, and materialising them all dominated this pass.
            if not any(key in way.tags for key in self.way_keys_of_interest):
                return
            if 'name' not in way.tags:
                return
        tags = self._tags_to_dict(way)
        # Coordinates arrive resolved from libosmium. A way with a node outside
        # the extract is incomplete and cannot produce geometry, which is what
        # the old _are_all_refs_cached check was for.
        #
        # Stored flat in an array('d') rather than as a list of float tuples:
        # a country extract holds millions of these, and the tuple form costs
        # about 167 bytes per coordinate pair against 16 here.
        coords = array('d')
        for node in way.nodes:
            location = node.location
            if not location.valid():
                return
            coords.append(location.lon)
            coords.append(location.lat)
        if not needed and not self._is_way_to_cache(way.id, tags, CoordinateView(coords)):
            return
        self.ways[way.id] = (tags, coords)

    def _keep_node(self, node, force=False):
        tags = self._tags_to_dict(node)
        coords = (node.location.lon, node.location.lat)
        if force or node.id in self.needed_node_ids or self._is_node_to_cache(node.id, tags, coords):
            self.nodes[node.id] = (tags, coords)

    @classmethod
    def _tag_filter(cls, tags):
        # reduce memory usage
        for key in list(tags):
            if not cls._wanted_tag(key):
                del tags[key]

    def _are_all_members_cached(self, members):
        """
            Check if all @members are in country osm data vel in cache
            :param members: list of members eg. [(123, 'w', 'outer'), (234, 'n', 'inner') ...]
            :rtype : bool
        """
        for ref, kind, _role in members:
            if kind == 'n' and ref not in self.nodes:
                return False
            if kind == 'w' and ref not in self.ways:
                return False
        return True

    @classmethod
    def merge_multiline(cls, multilinestring):
        """
        Always return MultiLineString, even if merge result is LineString.
        """
        if multilinestring:
            multilinestring = multilinestring.merged
            if type(multilinestring) == LineString:
                multilinestring = MultiLineString(multilinestring)
            return multilinestring
        else:
            return None

    def _get_border_from_members(self, members):
        """
        A relation's border, with its holes.

        Every member way used to go into one polygonize, outer and inner
        alike. A ring with a hole comes out of that as two faces -- the ring,
        and the hole as a polygon of its own -- and the union of the two fills
        the hole back in: Niederösterreich covered Vienna, Bezirk Graz-Umgebung
        covered Graz, Minsk raion covered Minsk, and every street of Vienna
        was in Lower Austria. At the top, Italy's border covered San Marino
        and the Vatican, Switzerland's Büsingen and Campione.

        So the roles are read: the outer ways make the border, the inner ones
        what is cut out of it. A member with no role counts as outer, as OSM
        reads it.
        """
        outer = [m for m in members if m[1] == 'w' and m[2] != 'inner']
        inner = [m for m in members if m[1] == 'w' and m[2] == 'inner']
        border = self._get_multipolygon_from_multiline(self._get_multiline_from_members(outer))
        if border is None or not inner:
            return border
        holes = self._get_multipolygon_from_multiline(self._get_multiline_from_members(inner))
        if holes is None:
            return border
        cut = border.difference(holes)
        if cut.empty:
            return border
        if cut.geom_type == 'Polygon':
            cut = MultiPolygon(cut)
        elif cut.geom_type != 'MultiPolygon':
            # a difference can come back as a collection; keep its polygons
            polygons = [g for g in cut if g.geom_type == 'Polygon']
            cut = MultiPolygon(polygons) if polygons else border
        return cut

    def _get_multiline_from_members(self, members):
        lines = []
        for ref, kind, _role in members:
            if kind != 'w':
                continue
            way = self.ways.get(ref)
            if way is None:
                continue
            coords = CoordinateView(way[1])
            if len(coords) > 1:
                lines.append(LineString(list(coords)))
        if lines:
            return MultiLineString(lines)
        else:
            return None

    @classmethod
    def _get_center_node_id_from_members(cls, members):
        """
        A node to take the centre from, preferring one that is inside.

        ``label`` is a rendering hint: a point the mapper placed inside the
        polygon for a label to sit on. ``admin_centre`` is the seat of the
        administration, which need not be inside at all -- powiat krakowski
        surrounds Krakow and excludes it. Preferring admin_centre, as this
        did, put the seat in ``center`` and the denormalisation then read the
        county as being inside the city it encircles.
        """
        return cls._member_node_id(members, 'label') or \
            cls._member_node_id(members, 'admin_centre')

    @classmethod
    def _get_admin_centre_node_id_from_members(cls, members):
        """The seat, whether or not it lies inside the border."""
        return cls._member_node_id(members, 'admin_centre')

    @classmethod
    def _member_node_id(cls, members, role):
        for member in members:
            if member[1] == 'n' and member[2] == role:
                return member[0]
        return None

    def _seat_defaults(self, members):
        """Seat point, name and node id, for a relation that names one."""
        node_id = self._get_admin_centre_node_id_from_members(members)
        if node_id is None:
            return {}
        node = self.nodes.get(node_id)
        if node is None:
            return {}
        tags, coords = node
        return {
            'seat': Point(coords),
            'seat_name': tags.get('name') or '',
            'seat_osm_node_id': node_id,
        }

    def _get_merged_multiline_from_members(self, members):
        multiline = self._get_multiline_from_members(members)
        return self.__class__.merge_multiline(multiline)

    def _get_multiline_from_coords(self, coords):
        coords = list(coords)
        if len(coords) > 1:
            return MultiLineString(LineString(coords))
        return None

    @classmethod
    def _is_way_closed(cls, refs):
        return refs[0] == refs[-1]

    @classmethod
    def _is_valid_street_name(cls, name):
        """
        Check whether street name is not only road number like 'L 151' or 'A 2', ignore such streets.
        :return: boolean
        """
        chars_to_strip = [' ', '1', '2', '3', '4', '5', '6', '7', '8', '9', '0']
        for char_to_strip in chars_to_strip:
            name = name.replace(char_to_strip, '')

        # we assume that we need at least 3 non numeric signs to create valid
        # street name
        if len(name) > 2:
            return True
        else:
            return False

    @classmethod
    def _merge_multipolygon(cls, multipolygon):
        """
        Always return MutliPolygon even if merging results in one Polygon.

        ``unary_union``, not ``cascaded_union``: the latter was deprecated in
        Django 3.1 and removed in 4.0.
        """
        multipolygon = multipolygon.unary_union
        if type(multipolygon) == Polygon:
            multipolygon = MultiPolygon(multipolygon)
        return multipolygon

    # Country importers decide what counts as a subarea / place / place subarea
    # from that country's admin_level conventions. They default to "nothing"
    # rather than being absent, so that a subclass which only overrides some of
    # them still runs instead of raising AttributeError halfway through a parse.
    @classmethod
    def _is_relation_countrysubarea(cls, osm_id, tags, members):
        return False

    @classmethod
    def _is_relation_place(cls, osm_id, tags, members):
        return False

    @classmethod
    def _is_relation_placesubarea(cls, osm_id, tags, members):
        return False

    @classmethod
    def _is_way_place(cls, osm_id, tags, refs):
        return False

    @classmethod
    def _is_node_place(cls, osm_id, tags, coords):
        return False

    #: The ``place`` values of a district, mapped as a point or as an area.
    #: Not ``neighbourhood``: an estate or a few streets, many to a district,
    #: and of the three the one whose name people type least.
    DISTRICT_PLACES = frozenset({'suburb', 'quarter'})

    @classmethod
    def _is_node_placesubarea(cls, osm_id, tags, coords):
        """
        A district drawn as a point.

        Districts were taken from borders alone, and many have none: Dortmund's
        Dorstfeld, Dresden's Löbtau, München's Giesing are ``place=suburb``
        nodes, and where a border exists it is often named otherwise -- Bałuty
        is a point, its border "Łódź-Bałuty". Germany has 13,649 such nodes
        and Poland 12,349; the ones that repeat a border are folded into it
        (``_merge_district_points``). The same in every country, so it is here
        and not in each importer.
        """
        return tags.get('place') in cls.DISTRICT_PLACES and bool(tags.get('name'))

    #: The relations that are an outline: a site or a collection lists what
    #: is in it, and its members' rings are no border. The only types the
    #: parse keeps (see _parse_relations).
    AREA_RELATION_TYPES = frozenset({'multipolygon', 'boundary'})

    @classmethod
    def _is_district(cls, tags):
        return tags.get('place') in cls.DISTRICT_PLACES and bool(tags.get('name'))

    @classmethod
    def _is_way_placesubarea(cls, osm_id, tags, refs):
        """
        A district drawn as an area of its own, a closed way.

        A district with an administrative border is each country's to take,
        by its admin_level, as a relation. Many are drawn otherwise, as
        ``place=suburb`` or ``quarter`` on an outline: Lisbon's Alfama and
        Bairro Alto, Monte Estoril, Bari's Palese, Zürich's quarters.
        Taginfo counts some hundreds a country (Germany 362 ways and 554
        relations, administrative ones among them; Portugal 43 ways). None
        were imported: half of Portugal's and Switzerland's were in no pack
        under their name (the GeoNames review, 2026-12-26). No country's
        rules read a way's admin_level, so a way is taken whatever its
        ``boundary``, unless the country takes it as a place.
        """
        return (len(refs) > 2 and cls._is_way_closed(refs) and cls._is_district(tags)
                and not cls._is_way_place(osm_id, tags, refs))

    @classmethod
    def _is_relation_district_area(cls, osm_id, tags, members):
        """
        A district drawn as an area of its own, a multipolygon or boundary
        relation, not administrative -- the country's rules take or leave
        those by admin_level -- and not taken by them otherwise.
        """
        return (cls._is_district(tags) and tags.get('boundary') != 'administrative'
                and tags.get('type') in cls.AREA_RELATION_TYPES
                and not (cls._is_relation_placesubarea(osm_id, tags, members)
                         or cls._is_relation_place(osm_id, tags, members)
                         or cls._is_relation_countrysubarea(osm_id, tags, members)))

    @classmethod
    def _is_relation_street(cls, osm_id, tags, members):
        if 'type' in tags and tags['type'] == 'associatedStreet' and 'name' in tags \
                and cls._is_valid_street_name(tags['name']):
            return True
        return False

    @classmethod
    def _is_way_street(cls, osm_id, tags, refs):
        if len(refs) > 2 and 'highway' in tags and 'name' in tags and cls._is_valid_street_name(tags['name']):
            return True
        return False

    @classmethod
    def _is_address(cls, tags):
        """
        Anything with a house number and something to hang it on.

        ``addr:street`` covers 96% of Britain's addressed features and 65% of
        Poland's; ``addr:place`` covers the rest of Poland's -- village
        addresses where there is no street to name -- and almost none of
        Britain's. Both are wanted.
        """
        if not tags.get('addr:housenumber'):
            return False
        return bool(tags.get('addr:street') or tags.get('addr:place'))

    #: Digits at the start of a house number, whatever follows them.
    HOUSE_NUMBER_LEADING_DIGITS = re.compile(r'^\s*(\d+)')

    #: The largest value house_number_sort holds: a 32-bit integer, in
    #: PostgreSQL and in the OpenSearch mapping alike.
    HOUSE_NUMBER_SORT_MAX = 2 ** 31 - 1

    @classmethod
    def _house_number_sort_key(cls, number):
        """
        The integer a house number sorts by, or None when it has none.

        The leading integer is enough. Conventions differ in the suffix --
        4 bis, 2-pomp, 29-30, 24B, 3A -- and the leading integer orders all of
        them the way a person walking the street would: 29-30 after 28,
        4 bis after 4. Measured across seven extracts, 36 million addresses:

            Poland        8.58M   no leading digit 0.1%   ev.43
            Britain       5.11M                    0.2%   Unit 10, Inside WH Smith
            Netherlands   9.94M                    0.0%   B56, N4
            France        6.21M                    0.0%   A4, Le Capitole
            Denmark       2.61M                    0       --
            Norway        2.57M                    0.0%   one Cyrillic typo
            Finland       1.08M                    0.0%   A4, B 20, C 18 III

        Every country holds at 99.8% or better, so nothing is done per
        country; a country importer can override this method should one ever
        need it. The remainder is not house numbers -- units, landmarks,
        Finnish stairwells -- and stripping a leading letter would misplace
        them (A4 in France is a road), so they sort last instead.

        So do digits too long to be a house number -- a phone number or a
        property reference typed into addr:housenumber. The column and the
        index field are 32-bit, and one such value stopped Britain's import
        with "integer out of range".
        """
        match = cls.HOUSE_NUMBER_LEADING_DIGITS.match(number or '')
        if not match:
            return None
        key = int(match.group(1))
        return key if key <= cls.HOUSE_NUMBER_SORT_MAX else None

    @classmethod
    def _address_defaults(cls, tags):
        """
        ``name`` is what somebody would type: "Lakowa 5".

        Without a street it is what the number hangs on, ``addr:place``,
        before the town: a house on an estate is tagged with both, and named
        for the town "Osiedle Urocze 1" in Kraków was "Kraków 1" -- with 2,181
        more in Kraków and 3,810 in Poznań, none of them found by what is
        on the door. The town stays the settlement.

        No ``names``: the ``name:*`` tags of what is mapped at an address are
        those of the shop or the hotel, not of the address, and in another
        language "Marszałkowska 81" was "Żabka".

        The slug is derived from it and the parent, never disambiguated --
        there are 8.5 million of these for Poland alone.
        """
        street = tags.get('addr:street') or ''
        settlement = tags.get('addr:city') or tags.get('addr:place') or ''
        number = cls._fit_house_number(tags.get('addr:housenumber'))
        hung_on = street or tags.get('addr:place') or settlement
        return cls._fit_to_columns(Address, {
            'name': '{} {}'.format(hung_on, number).strip(),
            'names': {},
            'house_number': number,
            'house_number_sort': cls._house_number_sort_key(number),
            'street_name': street,
            'settlement_name': settlement,
            'postcode': tags.get('addr:postcode') or '',
            # OSM's own, or none: a register's is given after (registries)
            'postcode_registry': '',
        })

    @staticmethod
    def _fit_house_number(number):
        """
        One house number where the tag lists several.

        addr:housenumber is meant to be one number, and OSM separates a list
        with ";". Britain carries lists long enough to overflow the 64
        characters the column holds -- every flat of a block, one by one --
        and one of them stopped the import with "value too long". Its first
        number is the one the address is found by; the rest would be cut at
        an arbitrary character anyway.
        """
        if number and ';' in number:
            first = number.split(';', 1)[0].strip()
            return first or number
        return number

    @staticmethod
    def _fit_to_columns(model, values):
        """
        Cut each text value to its column's length.

        Free-text tags have no length limit in OSM and the columns do. One
        value too long fails the whole batch of thousands it is written with,
        so a value is shortened rather than lost along with its neighbours.
        """
        for field_name, value in values.items():
            if not isinstance(value, str):
                continue
            limit = getattr(model._meta.get_field(field_name), 'max_length', None)
            if limit and len(value) > limit:
                values[field_name] = value[:limit]
        return values

    @classmethod
    def _get_multipolygon_from_multiline(cls, multiline):
        polygons = []
        if multiline:
            lines = []
            for line in multiline:
                lines.append(list(line.coords))

            shapely_polygons, dangles, cuts, invalids = _load_polygonize_full()(lines)
            for shapely_polygon in shapely_polygons.geoms:
                polygon_exterior_coords = list(shapely_polygon.exterior.coords)
                polygon_holes = [list(interior.coords) for interior in shapely_polygon.interiors]
                try:
                    polygon = Polygon(polygon_exterior_coords, *polygon_holes)
                except (ValueError, TypeError, GEOSException):
                    # a ring that GEOS will not accept -- skip it rather than
                    # dropping into a debugger, which is what used to happen
                    continue
                polygons.append(
                    polygon
                )

            if polygons:
                multipolygon = MultiPolygon(polygons)
                return cls._merge_multipolygon(multipolygon)

        return None

    def _import_relations(self):
        items = self._progress(self.relations.items(), total=len(self.relations),
                               desc='relations', unit='rel')
        for osm_id, (tags, members) in items:
            self._import_relation(osm_id, tags, members)

    def _import_ways(self):
        items = self._progress(self.ways.items(), total=len(self.ways),
                               desc='ways', unit='way')
        for osm_id, (tags, coords) in items:
            self._import_way(osm_id, tags, CoordinateView(coords))

    def _import_nodes(self):
        # Only nodes that carry tags can become a Place; the rest were kept
        # solely to position relation centres.
        items = self._progress(self.nodes.items(), total=len(self.nodes),
                               desc='nodes', unit='node')
        for osm_id, (tags, coords) in items:
            if tags:
                self._import_node(osm_id, tags, coords)

    def _is_relation_to_cache(self, osm_id, tags, members):
        return any([
            self._is_relation_street(osm_id, tags, members),
            self._is_relation_place(osm_id, tags, members),
            self._is_relation_placesubarea(osm_id, tags, members),
            self._is_relation_district_area(osm_id, tags, members),
            self._is_relation_countrysubarea(osm_id, tags, members),
        ])

    def _is_way_to_cache(self, osm_id, tags, refs):
        return any([
            self._is_way_street(osm_id, tags, refs),
            self._is_way_place(osm_id, tags, refs),
            self._is_way_placesubarea(osm_id, tags, refs),
        ])

    def _is_node_to_cache(self, osm_id, tags, coords):
        return any([
            self._is_node_place(osm_id, tags, coords),
            self._is_node_placesubarea(osm_id, tags, coords),
        ])

    #: Each administrative district and the place it is in: the smallest
    #: of ``%s`` whose border holds its centre.
    SQL_FOR_DISTRICT_BORDERS_IN_A_PLACE = """
        SELECT DISTINCT ON (s.id) s.id, s.name, p.id
        FROM "locations_placesubarea" s
        JOIN "locations_place" p ON p.border && s.center AND ST_Intersects(p.border, s.center)
        WHERE s.admin_level IS NOT NULL AND s.border IS NOT NULL AND p.id = ANY(%s)
        ORDER BY s.id, ST_Area(p.border), p.id
    """

    @classmethod
    def _merge_district_borders(cls, places):
        """
        Join the administrative districts of one name in a place: a district
        drawn as two relations is one row, its borders together, the first
        imported its base.

        Each district is in one place, the smallest of ``places`` whose border
        holds its centre -- not whose box does: a box reaches over the
        neighbours, and two of theirs called Centrum were one. In one place,
        a district two places' borders hold joins nothing across them, and no
        order of the places changes what is joined.

        Every merge makes these joins again, those of a run before undone
        first: an update writes each district's own outline, and joins what a
        fresh build joins -- a join of two towns made before is undone. A
        merge on its own, with no import before it, leaves a base the outline
        it was given. Administrative borders only: a district drawn as a point
        or as an area of its own is folded into the border it repeats by
        _merge_district_points.
        """
        with connection.cursor() as cursor:
            cursor.execute(cls.SQL_FOR_DISTRICT_BORDERS_IN_A_PLACE, [list(places.values_list('id', flat=True))])
            rows = cursor.fetchall()
        PlaceSubarea.objects.filter(id__in=[district for district, _, _ in rows], is_merged=True).exclude(
            merged_into__admin_level=None).exclude(merged_into__border=None).update(
            is_merged=False, merged_into=None)
        groups = {}
        for district, name, place in rows:
            groups.setdefault((place, name), []).append(district)
        groups = [ids for ids in groups.values() if len(ids) > 1]
        for ids in progress(groups, desc='Doing merge of PlaceSubareas...', leave=False):
            with transaction.atomic():
                merge_base, *joined = PlaceSubarea.objects.filter(id__in=ids).order_by('id')
                for duplicated_subarea in joined:
                    merge_base.border += duplicated_subarea.border
                    duplicated_subarea.mark_as_merged(into=merge_base)
                merge_base.border = cls._merge_multipolygon(merge_base.border)
                merge_base.save()

    @classmethod
    def _get_duplicated_street_tuples(cls, place):
        """
        Street names occurring more than once inside ``place``.

        ``.values('name')`` is what puts a GROUP BY on the query. Without it
        Count('name') is evaluated per row and is therefore always 1, so
        ``name_count__gt=1`` matches nothing and no street is ever merged --
        which is what happened when it was dropped in "python 3.x support".
        """
        return place.streets_within_border.values(
            'name'
        ).annotate(
            id_min=Min('id'),
            name_count=Count('name'),
            ids_array=ArrayAgg('id'),
            merged_lines=MergeMultiline('lines')
        ).filter(name_count__gt=1).values_list('name', 'id_min', 'ids_array', 'merged_lines').order_by()

    #: A name as two spellings of it are told to be one: case, spaces, hyphens
    #: and dots aside. Luxembourg's Ville Haute is a point, its border
    #: Ville-Haute.
    SAME_NAME = "regexp_replace(lower({}), '[[:space:].''’–-]+', '', 'g')"

    #: A district point inside a district border of its name is that district,
    #: mapped twice; the smallest such border where a level 9 and a level 10
    #: share the name.
    SQL_FOR_DISTRICT_POINTS_OF_A_BORDER = """
        UPDATE "locations_placesubarea" AS p SET is_merged = true, merged_into_id = m.district
        FROM (
            SELECT DISTINCT ON (p.id) p.id AS point, d.id AS district
            FROM "locations_placesubarea" p
            JOIN "locations_placesubarea" d
              ON d.border IS NOT NULL AND NOT d.is_merged AND {d_name} = {p_name}
             AND d.border && p.center AND ST_Intersects(d.border, p.center)
            WHERE p.border IS NULL AND p.center IS NOT NULL AND NOT p.is_merged
            ORDER BY p.id, d.area, d.id
        ) AS m
        WHERE p.id = m.point
    """.format(d_name=SAME_NAME.format('d.name'), p_name=SAME_NAME.format('p.name'))

    #: How far from the border of its name a district point may lie and be
    #: that district. Düsseldorf's Grafenberg is a point a few hundred metres
    #: over its border, in Ludenberg, and stayed a second Grafenberg; the
    #: dumps of DE and PL have such pairs up to 920 m apart in one town, and
    #: districts that only share a name kilometres apart.
    BESIDE_ITS_BORDER_M = 1000
    #: A district point beside an administrative border of its name, both in
    #: one place. Not beside an area drawn on its own: a quarter's outline is
    #: a village's, and the next village of the municipality may have a point
    #: of that name 800 m off.
    SQL_FOR_DISTRICT_POINTS_BESIDE_A_BORDER = """
        UPDATE "locations_placesubarea" AS p SET is_merged = true, merged_into_id = m.district
        FROM (
            SELECT DISTINCT ON (p.id) p.id AS point, d.id AS district
            FROM "locations_placesubarea" p
            JOIN "locations_placesubarea" d
              ON d.border IS NOT NULL AND d.admin_level IS NOT NULL AND NOT d.is_merged AND {d_name} = {p_name}
             AND d.border && ST_Expand(p.center, {degrees})
             AND ST_DWithin(d.border::geography, p.center::geography, {metres})
            JOIN "locations_place" c
              ON c.border IS NOT NULL AND NOT c.is_merged
             AND c.border && p.center AND ST_Intersects(c.border, p.center)
             AND ST_Intersects(c.border, ST_Centroid(d.border))
            WHERE p.border IS NULL AND p.center IS NOT NULL AND NOT p.is_merged
            ORDER BY p.id, ST_Distance(d.border::geography, p.center::geography), d.id
        ) AS m
        WHERE p.id = m.point
    """.format(d_name=SAME_NAME.format('d.name'), p_name=SAME_NAME.format('p.name'),
               metres=BESIDE_ITS_BORDER_M, degrees=BESIDE_ITS_BORDER_M / 111000 * 2)

    #: A district drawn as an area of its own, named as the place around it
    #: and no larger, adds nothing to the place -- and a point of that name
    #: in it is then the place's, not the area's. A suburb ten times the size
    #: of the village of its name in it is a district, beyond the village.
    SQL_FOR_DISTRICT_AREAS_OF_THEIR_PLACE = """
        UPDATE "locations_placesubarea" AS p SET is_merged = true
        FROM "locations_place" c
        WHERE p.border IS NOT NULL AND p.admin_level IS NULL AND p.center IS NOT NULL AND NOT p.is_merged
          AND c.border IS NOT NULL AND NOT c.is_merged AND {c_name} = {p_name}
          AND c.border && p.center AND ST_Intersects(c.border, p.center)
          AND ST_Area(c.border) >= ST_Area(p.border)
    """.format(c_name=SAME_NAME.format('c.name'), p_name=SAME_NAME.format('p.name'))

    #: A district drawn as an area and a border of its name, one holding the
    #: other's centre, are that district drawn twice: a way and the relation
    #: made of it, or an outline over an administrative district of the name,
    #: in it or around it. The area goes to the administrative one -- the
    #: smallest, as a point does -- or else to the larger -- the first
    #: imported of two alike -- never the other
    #: way, so two are not merged into each other. Areas of one name that do
    #: not overlap stay two: a municipality may have an Ortskern in each
    #: village.
    SQL_FOR_DISTRICT_AREAS_OF_A_BORDER = """
        UPDATE "locations_placesubarea" AS p SET is_merged = true, merged_into_id = m.district
        FROM (
            SELECT DISTINCT ON (p.id) p.id AS area, d.id AS district
            FROM "locations_placesubarea" p
            JOIN "locations_placesubarea" d
              ON d.id <> p.id AND d.border IS NOT NULL AND NOT d.is_merged AND {d_name} = {p_name}
             AND d.border && p.border
             AND (ST_Intersects(d.border, p.center)
                  OR (d.center IS NOT NULL AND ST_Intersects(p.border, d.center)))
             AND (d.admin_level IS NOT NULL OR ST_Area(d.border) > ST_Area(p.border)
                  OR (ST_Area(d.border) = ST_Area(p.border) AND d.id < p.id))
            WHERE p.border IS NOT NULL AND p.admin_level IS NULL AND p.center IS NOT NULL AND NOT p.is_merged
            -- the smallest administrative border, as a point's (a level 10
            -- Ortsteil Mitte in the level 9 Bezirk Mitte); else the largest area
            ORDER BY p.id, d.admin_level IS NULL,
                     CASE WHEN d.admin_level IS NOT NULL THEN ST_Area(d.border) ELSE -ST_Area(d.border) END,
                     d.id
        ) AS m
        WHERE p.id = m.area
    """.format(d_name=SAME_NAME.format('d.name'), p_name=SAME_NAME.format('p.name'))

    #: What was merged into a row merged since goes on to where that went, as
    #: mark_as_merged has it: a third outline of a name merged into a second,
    #: the second into the first.
    SQL_FOR_MERGED_INTO_MERGED = """
        UPDATE "locations_placesubarea" AS p SET merged_into_id = t.merged_into_id
        FROM "locations_placesubarea" t
        WHERE p.merged_into_id = t.id AND t.is_merged
    """
    #: Enough for any chain of the above; a bound, not a count.
    MERGED_INTO_MERGED_ROUNDS = 10

    #: A district point named as the place around it adds nothing to the place.
    SQL_FOR_DISTRICT_POINTS_OF_THEIR_PLACE = """
        UPDATE "locations_placesubarea" AS p SET is_merged = true
        FROM "locations_place" c
        WHERE p.border IS NULL AND p.center IS NOT NULL AND NOT p.is_merged
          AND c.border IS NOT NULL AND NOT c.is_merged AND {c_name} = {p_name}
          AND c.border && p.center AND ST_Intersects(c.border, p.center)
    """.format(c_name=SAME_NAME.format('c.name'), p_name=SAME_NAME.format('p.name'))

    @classmethod
    def _merge_district_points(cls):
        """
        Fold the districts drawn as points, or as areas of their own, into the
        borders they repeat.

        Dortmund's Huckarde is a border and a point inside it; the point's
        ids go to the border as any merged row's do, and so do Grafenberg's,
        a point just over its border in the same city. A point whose name no
        border has -- Dorstfeld -- stays, a district without a border. An
        area goes the way of a point inside a border, not beside one.

        Returns how many went into a district border, and how many into the
        place of their name.
        """
        with connection.cursor() as cursor:
            cursor.execute(cls.SQL_FOR_DISTRICT_AREAS_OF_THEIR_PLACE)
            into_places = cursor.rowcount
            # points first: a point in an area merged next goes on with it,
            # though not in the border the area went to
            cursor.execute(cls.SQL_FOR_DISTRICT_POINTS_OF_A_BORDER)
            into_borders = cursor.rowcount
            cursor.execute(cls.SQL_FOR_DISTRICT_AREAS_OF_A_BORDER)
            into_borders += cursor.rowcount
            cursor.execute(cls.SQL_FOR_DISTRICT_POINTS_BESIDE_A_BORDER)
            into_borders += cursor.rowcount
            cursor.execute(cls.SQL_FOR_DISTRICT_POINTS_OF_THEIR_PLACE)
            into_places += cursor.rowcount
            for _ in range(cls.MERGED_INTO_MERGED_ROUNDS):
                cursor.execute(cls.SQL_FOR_MERGED_INTO_MERGED)
                if not cursor.rowcount:
                    break
        cls._join_district_areas()
        return into_borders, into_places

    @classmethod
    def _join_district_areas(cls):
        """
        An area that others of its name were merged into is their outlines
        together, so a street in a part only one of them covered keeps the
        district -- as administrative borders of a name are joined by
        _merge_district_borders. An area merged into an administrative district
        adds nothing to its border, the one the country draws.

        Every merge joins them again, from what is merged into it, as
        _merge_district_borders does: an update writes the area's own outline.
        """
        pieces = PlaceSubarea.objects.filter(is_merged=True, merged_into__isnull=False).exclude(border=None)
        joined = PlaceSubarea.objects.filter(is_merged=False, admin_level=None).exclude(border=None).filter(
            id__in=pieces.values('merged_into_id'))
        for area in joined.iterator():
            with transaction.atomic():
                for piece in pieces.filter(merged_into=area).order_by('id'):
                    area.border += piece.border
                area.border = cls._merge_multipolygon(area.border)
                area.save()

    @classmethod
    def _merge_place_streets(cls, place):
        """
        One street of each name inside ``place``'s border -- and in each
        settlement of it, where the place is a municipality of villages each
        with its own: see utils.settlements.

        Returns the streets joined, to be centred once every place is done:
        see _centre_joined_streets.
        """
        from ..locations_recalculate_denormalized_fields import Command as Denorm

        streets_to_merge = progress(
            list(cls._get_duplicated_street_tuples(place)),
            desc='Doing merge of Streets for {}...'.format(place),
            leave=False
        )
        joined = []
        for name, id_min, ids_array, merged_lines in streets_to_merge:
            groups = streets_of(ids_array, Denorm.ADDRESS_MATCH_METRES, Denorm.MATCH_BOX_DEGREES)
            for group in groups:
                if len(group) < 2:
                    continue
                keeper = min(group)
                with transaction.atomic():
                    # mark as merged
                    Street.objects.filter(id__in=[i for i in group if i != keeper]).mark_as_merged(
                        into=keeper)
                    # save one item with lines merged
                    street = Street.objects.get(id=keeper)
                    street.lines = merged_lines if len(groups) == 1 else Street.objects.filter(
                        id__in=group).aggregate(lines=MergeMultiline('lines'))['lines']
                    street.save()
                    joined.append(keeper)
        return joined

    #: Streets centred per statement.
    CENTRE_BATCH = 10000

    @classmethod
    def _centre_joined_streets(cls, ids):
        """
        A point on the whole of each street the import joined.

        Its first piece's centre stays on the line, and the areas pass keeps a
        centre on its line, so the street would be placed by one end of it.
        Only once every place is done: each place takes its streets by their
        centres, and one moved while the loop runs could be taken again by a
        place after it and joined with that place's.
        """
        for start in range(0, len(ids), cls.CENTRE_BATCH):
            Street.objects.filter(id__in=ids[start:start + cls.CENTRE_BATCH]).update(
                center=PointOnSurface('lines'))

    @classmethod
    def _get_duplicated_place_tuples(cls):
        return Place.objects.values(
            'name'
        ).annotate(
            name_count=Count('name'),
            ids=array_agg_ordered('id', ['-area', '-population'])
        ).filter(name_count__gt=1).values_list('name', 'ids').order_by()

    #: How near a place of the same name must be, outside a border or to a
    #: point, to be the same place mapped twice: about 50 m, in degrees.
    #: Same-named hamlets in Poland stand 75 m apart and are two places;
    #: the three pairs nearer than 50 m are one place each, put down twice.
    SAME_SPOT = 0.0005

    @classmethod
    def _merge_places(cls):
        """
        Fold a place mapped twice into one: what lies inside a border of the
        same name, or on the same spot, is that place.

        A place with a border takes the places of its name inside it or
        within SAME_SPOT of it; a point takes only points within SAME_SPOT.
        A point used to take every place of its name within 25 km, a border
        included, so the town became the hamlet: Krosno (45,000 people) went
        into a hamlet 26 km away, and its streets with it; Poręba, Łazy,
        Żabno and ten more seats of gminas went the same way, and 929 places
        in Poland lost their border. Two points of one name are almost never
        one place: of 21,000 such pairs in the Polish extract within those
        25 km, 8 had the same TERYT locality code, and pairs 75 m apart had
        different ones.

        The border, not its bounding box: the village of Lipno lies 216 m
        outside the town of Lipno, inside the box.
        """
        # count() first rather than list(): the query can return a very large
        # number of groups and materialising them all just to show a progress
        # bar held the whole result set in memory alongside the caches.
        duplicated_places = cls._get_duplicated_place_tuples()
        places_to_merge = progress(
            duplicated_places.iterator(),
            total=duplicated_places.count(),
            desc='Doing merge of Places...',
            leave=False
        )
        for name, place_ids in places_to_merge:
            with transaction.atomic():
                for place_id in place_ids:
                    # make sure we have latest is_merged status
                    place = Place.objects.get(id=place_id)
                    if place.is_merged or not (place.border or place.center):
                        continue
                    all_but_place_ids = list(place_ids)
                    all_but_place_ids.remove(place.id)
                    duplicated_places = Place.objects.filter(
                        id__in=all_but_place_ids,
                        center__dwithin=(place.border or place.center, cls.SAME_SPOT),
                        is_merged=False
                    )
                    if not place.border:
                        # a border is never a point's double; it came first, larger
                        duplicated_places = duplicated_places.filter(border=None)
                    elif duplicated_places.count() > 0:
                        # when center is automatically generated populate center from
                        # merged place
                        if place.border.point_on_surface == place.center:
                            duplicated_place = duplicated_places.first()
                            place.center = duplicated_place.center
                            place.save(update_fields=['center'])

                    for duplicated_place in duplicated_places:
                        duplicated_place.mark_as_merged(into=place)

    def _import_countrysubarea_from_relation(self, osm_id, tags, members):
        if self._is_relation_countrysubarea(osm_id, tags, members) and self._are_all_members_cached(members):
            border = self._get_border_from_members(members)
            if border and not self._within_country(border):
                return
            if border:
                countrysubarea_defaults = {
                    'name': tags.get('name'),
                    'names': language_names(tags),
                    'border': border,
                    'admin_level': self._admin_level(tags),
                    'population': tags.get('population'),
                    'wikidata': item_id(tags.get('wikidata')),
                }
                countrysubarea_defaults.update(self._seat_defaults(members))
                center_node_id = self._get_center_node_id_from_members(members)
                if center_node_id is not None:
                    center_node = self.nodes.get(center_node_id)
                    if center_node is not None:
                        _, coords = center_node
                        candidate = Point(coords)
                        # _presave_center replaces it if it falls outside
                        if border.contains(candidate):
                            countrysubarea_defaults['center'] = candidate
                self._upsert(CountrySubarea, 'relation_osm_id', osm_id, countrysubarea_defaults)
            else:
                if self._get_multiline_from_members(members):
                    tqdm.write(
                        "CountrySubarea not valid (doesn't have border but have multiline): "
                        "{} http://openstreetmap.org/relation/{}".format(tags.get('name'), osm_id)
                    )

    #: The key a place's other name is kept under in ``names``: ISO 639's
    #: "undetermined", since it is a name and no translation.
    OTHER_NAME = 'und'

    @classmethod
    def _names_with_the_nodes(cls, tags, names, node_tags):
        """
        The border's names and those only its node has.

        Mappers translate the point: München's has ``name:pl``, its border
        does not, and without the point "Monachium" found nothing. Where both
        have a language the border's stands. The node's own name is kept too
        when it is written otherwise -- "Schwarzenbach an der Saale" on the
        point of "Schwarzenbach a.d.Saale" -- as people type either.
        """
        names = dict(language_names(node_tags), **names)
        if differently_written(tags.get('name'), node_tags.get('name')):
            names.setdefault(cls.OTHER_NAME, node_tags['name'])
        return names

    def _center_is_this_place(self, tags, center_node_tags):
        """
        Whether a place relation's label or admin_centre node is the place
        itself: unless it has a name of its own that says otherwise (see
        utils.same_place).
        """
        node_name = center_node_tags.get('name')
        return not node_name or same_place(tags.get('name'), node_name)

    def _keeps_place(self, kind, osm_id, tags, border):
        """
        Whether a place the country's rules take, a ``'relation'`` or a
        ``'way'`` of that id with that border, is imported: every one, unless a country
        says otherwise (the United States, for its census-designated places).
        """
        return True

    def _import_place_from_relation(self, osm_id, tags, members):
        if self._is_relation_place(osm_id, tags, members) and self._are_all_members_cached(members):
            border = self._get_border_from_members(members)
            if border and not self._within_country(border):
                return
            if border and not self._keeps_place('relation', osm_id, tags, border):
                return
            if border:
                population = tags.get('population', None)
                names = language_names(tags)
                wikidata = item_id(tags.get('wikidata'))
                center_node_id = self._get_center_node_id_from_members(members)
                center_node_coords = None
                is_this_place = False
                if center_node_id is not None:
                    center_node_tags, center_node_coords = self.nodes[center_node_id]
                    is_this_place = self._center_is_this_place(tags, center_node_tags)
                    if is_this_place:
                        center_node_population = center_node_tags.get('population', None)
                        if center_node_population:
                            population = center_node_population
                        names = self._names_with_the_nodes(tags, names, center_node_tags)
                        wikidata = wikidata or item_id(center_node_tags.get('wikidata'))
                    elif not population and border.contains(Point(center_node_coords)):
                        # A municipality has at least the people of the town
                        # it sits in. Greece's dimoi are named in the
                        # genitive, "Δήμος Θεσσαλονίκης" for Θεσσαλονίκη, so
                        # no name says the point is the border's place; with
                        # no people of their own, 167 of 276 ranked below
                        # every street named for them.
                        population = center_node_tags.get('population', None)
                place_defaults = {
                    'name': tags.get('name'),
                    'names': names,
                    'border': border,
                    'admin_level': self._admin_level(tags),
                    'population': population,
                    'wikidata': wikidata,
                }
                place_defaults.update(self._seat_defaults(members))
                if center_node_id is not None:
                    candidate = Point(center_node_coords)
                    # for a place the node is usually the settlement itself and
                    # sits inside; where it does not, _presave_center takes over
                    if border.contains(candidate):
                        place_defaults['center'] = candidate
                    if is_this_place:
                        # the border stands for it; another place -- the
                        # village a municipality sits in -- is imported as one
                        self.already_imported_places_node_ids.add(center_node_id)
                self._upsert(Place, 'relation_osm_id', osm_id, place_defaults)
            else:
                if self._get_multiline_from_members(members):
                    tqdm.write(
                        "Place not valid (doesn't have border but have multiline): "
                        "{} http://openstreetmap.org/relation/{}".format(tags.get('name'), osm_id)
                    )

    def _import_place_from_way(self, osm_id, tags, coords):
        if self._is_way_place(osm_id, tags, coords):
            multiline = self._get_multiline_from_coords(coords)
            border = self._get_multipolygon_from_multiline(multiline)
            if border and not self._within_country(border):
                return
            if border and not self._keeps_place('way', osm_id, tags, border):
                return
            if border:
                self._upsert(Place, 'way_osm_id', osm_id, {
                    'name': tags.get('name'),
                    'names': language_names(tags),
                    'border': border,
                    'population': tags.get('population'),
                    'wikidata': item_id(tags.get('wikidata')),
                })
            else:
                if multiline:
                    tqdm.write(
                        "Place not valid (doesn't have border but have multiline): "
                        "{} http://openstreetmap.org/way/{}".format(tags.get('name'), osm_id)
                    )

    def _import_place_from_node(self, osm_id, tags, coords):
        if osm_id not in self.already_imported_places_node_ids and self._is_node_place(osm_id, tags, coords):
            if not self._within_country(Point(coords)):
                return
            self._upsert(Place, 'node_osm_id', osm_id, {
                'name': tags.get('name'),
                'names': language_names(tags),
                'center': Point(coords),
                'population': tags.get('population'),
                'wikidata': item_id(tags.get('wikidata')),
            })

    def _import_placesubarea_from_node(self, osm_id, tags, coords):
        if self._is_node_placesubarea(osm_id, tags, coords):
            if not self._within_country(Point(coords)):
                return
            self._upsert(PlaceSubarea, 'node_osm_id', osm_id, {
                'name': tags.get('name'),
                'names': language_names(tags),
                'center': Point(coords),
                'population': tags.get('population'),
                'wikidata': item_id(tags.get('wikidata')),
            })

    def _import_placesubarea_from_way(self, osm_id, tags, coords):
        if self._is_way_placesubarea(osm_id, tags, coords):
            border = self._get_multipolygon_from_multiline(self._get_multiline_from_coords(coords))
            if not border or not self._within_country(border):
                return
            self._upsert(PlaceSubarea, 'way_osm_id', osm_id, {
                'name': tags.get('name'),
                'names': language_names(tags),
                'border': border,
                'population': tags.get('population'),
                'wikidata': item_id(tags.get('wikidata')),
            })

    def _import_placesubarea_from_relation(self, osm_id, tags, members):
        administrative = self._is_relation_placesubarea(osm_id, tags, members)
        if (administrative or self._is_relation_district_area(osm_id, tags, members)) \
                and self._are_all_members_cached(members):
            border = self._get_border_from_members(members)
            if border and not self._within_country(border):
                return
            if border:
                placesubarea_defaults = {
                    'name': tags.get('name'),
                    'names': language_names(tags),
                    'border': border,
                    # a district drawn as an area of its own has none, whatever
                    # its tags say: the merge tells it from a border by that
                    'admin_level': self._admin_level(tags) if administrative else None,
                    'population': tags.get('population'),
                    'wikidata': item_id(tags.get('wikidata')),
                }
                placesubarea_defaults.update(self._seat_defaults(members))
                center_node_id = self._get_center_node_id_from_members(members)
                if center_node_id is not None:
                    center_node = self.nodes.get(center_node_id)
                    if center_node is not None:
                        _, coords = center_node
                        candidate = Point(coords)
                        if border.contains(candidate):
                            placesubarea_defaults['center'] = candidate
                self._upsert(PlaceSubarea, 'relation_osm_id', osm_id, placesubarea_defaults)
            else:
                if self._get_multiline_from_members(members):
                    tqdm.write(
                        "PlaceSubarea not valid (doesn't have border but have multiline): "
                        "{} http://openstreetmap.org/relation/{}".format(tags.get('name'), osm_id)
                    )

    def _import_street_from_relation(self, osm_id, tags, members):
        if self._is_relation_street(osm_id, tags, members) and self._are_all_members_cached(members):
            lines = self._get_merged_multiline_from_members(members)
            if not self._within_country(lines):
                return
            self._upsert(Street, 'relation_osm_id', osm_id, {
                'name': tags.get('name'),
                    'names': language_names(tags),
                'lines': lines,
            })

    def _import_street_from_way(self, osm_id, tags, coords):
        if self._is_way_street(osm_id, tags, coords):
            lines = self._get_multiline_from_coords(coords)
            if not self._within_country(lines):
                return
            self._upsert(Street, 'way_osm_id', osm_id, {
                'name': tags.get('name'),
                    'names': language_names(tags),
                'lines': lines,
            })

    def _import_relation(self, osm_id, tags, members):
        self._import_countrysubarea_from_relation(osm_id, tags, members)
        self._import_place_from_relation(osm_id, tags, members)
        self._import_placesubarea_from_relation(osm_id, tags, members)
        self._import_street_from_relation(osm_id, tags, members)

    def import_addresses(self):
        """
        Read addresses in a pass of their own, holding nothing.

        Poland has 8.58 million usable addresses and 62.6% of them are
        building outlines, whose node references come to 43.9 million. Caching
        those the way streets are cached is the memory profile that had
        systemd-oomd killing the desktop, and the geometry is wanted only to
        average into a single point. So this re-reads the extract instead: one
        more pass over the file, no cache, and the country border already
        assembled so each address can be filtered as it arrives.

        A building drawn as a multipolygon relation -- landmarks often are:
        a church, a bank, a museum -- carries its address on the relation.
        A first pass over the relations picks the buildings among them
        (``building=*``: not a school's grounds, an industrial estate or a
        parish with its office's address, whose average is out in the
        fields), and the area manager assembles those alone from their
        member ways in this pass, handing each on as its last way goes by.
        It builds an area of every closed way too, which is dropped at once
        by its id: nothing is queued, whatever the extract. The area manager
        wants the extract sorted by type and id, one version of each object,
        and raises halfway through one that is not; so they are read from an
        extract that says it is, as Geofabrik's do and what utils.extracts
        writes from them, and not from another -- a file edited by hand, an
        Overpass export.
        """
        start = datetime.now()
        print("Reading Addresses %s ..." % start)
        osmium = _load_osmium()

        relations = is_sorted(self.file_path)
        if not relations:
            print("The extract does not say it is sorted by type and id: the addresses on "
                  "buildings drawn as multipolygons are left out; `osmium sort` it to have them.")
        kept = self._read_addresses(osmium, relations)

        self._flush_writes()
        end = datetime.now()
        print("Addresses read: %s, took: %s! (%d kept)\n" % (end, end - start, kept))

    def _read_addresses(self, osmium, relations):
        """One pass over the extract's addresses, those on buildings drawn as multipolygons with them."""
        kept = 0
        manager, buildings = self._address_relations(osmium) if relations else (None, [])
        outlines = []
        with _location_index() as storage:
            processor = osmium.FileProcessor(
                self.file_path, osmium.osm.WAY | osmium.osm.NODE).with_locations(storage)
            if buildings:
                # an area's id is its relation's, doubled, and one
                processor = processor.with_filter(manager.second_pass_handler(
                    osmium.filter.IdFilter([2 * relation + 1 for relation in buildings]),
                    _Outlines(outlines)))
            processor = processor.with_filter(osmium.filter.KeyFilter('addr:housenumber'))
            for obj in self._progress(processor, desc='addresses', unit='addr'):
                kept += self._keep_address(
                    {tag.k: tag.v for tag in obj.tags}, self._address_point(obj),
                    'node_osm_id' if obj.is_node() else 'way_osm_id', obj.id)
                while outlines:
                    kept += self._keep_relation_address(*outlines.pop())
            while outlines:
                kept += self._keep_relation_address(*outlines.pop())
        return kept

    def _address_relations(self, osmium):
        """The area manager after its first pass, and the ids of the buildings it is to assemble."""
        manager, buildings = osmium.area.AreaManager(), []
        with osmium.io.Reader(self.file_path, osmium.osm.RELATION) as reader:
            osmium.apply(reader, osmium.filter.KeyFilter('addr:housenumber'),
                         osmium.filter.TagFilter(('type', 'multipolygon')),
                         osmium.filter.KeyFilter('building'),
                         manager.first_pass_handler(), _Ids(buildings))
        # a new object's id is below 0, and its area's is not ours to work out
        return manager, [relation for relation in buildings if relation > 0]

    def _keep_address(self, tags, point, field, osm_id):
        """Write one address where it is one, in the country: 1 when it is written."""
        if not self._is_address(tags) or point is None or not self._within_country(point):
            return 0
        defaults = self._address_defaults(tags)
        defaults['center'] = point
        self._upsert(Address, field, osm_id, defaults)
        return 1

    def _keep_relation_address(self, relation, tags, rings):
        return self._keep_address(tags, _largest_ring_point(rings), 'relation_osm_id', relation)

    @staticmethod
    def _address_point(obj):
        """
        Where the address is.

        A node is its own position. A building is the average of its outline,
        which is all that is kept of it -- an address has no extent worth
        storing.
        """
        if obj.is_node():
            return Point(obj.location.lon, obj.location.lat)
        points = [(n.location.lon, n.location.lat) for n in obj.nodes if n.location.valid()]
        if not points:
            return None
        return Point(sum(p[0] for p in points) / len(points),
                     sum(p[1] for p in points) / len(points))

    def _import_way(self, osm_id, tags, coords):
        self._import_place_from_way(osm_id, tags, coords)
        self._import_placesubarea_from_way(osm_id, tags, coords)
        self._import_street_from_way(osm_id, tags, coords)

    def _import_node(self, osm_id, tags, coords):
        self._import_place_from_node(osm_id, tags, coords)
        self._import_placesubarea_from_node(osm_id, tags, coords)
