"""
How much of a country its regions and its municipalities cover.

A pack is published only when both cover the country: its voivodeships, län or
Länder, and its gminy, kommuner or Gemeinden. Where they do not, something is
missing that every row inside it then lacks. Austria's Gemeinden left out Wien
and the fourteen Statutarstädte, mapped as a Land and as Bezirke alone: 1,552
km2, and 14,229 streets in no place. Czechia's obce left out Praha, Romania's
București, Ukraine's hromady Crimea, Kyiv and Sevastopol.

Each importer names its two tiers (``BaseImporter.coverage_tiers``), whatever
model a tier is stored as: Poland's gminy are country subareas, Sweden's
kommuner places. A row of a tier counts merged or not -- Kraków's gmina is
merged into Kraków, and its land is still a gmina's.

The borders are cut into small pieces first, the country's and the tier's, so
that each piece of the country is compared with the few pieces of the tier
around it rather than with a voivodeship of fifty thousand vertices. What is
left of the country is the gaps. Each is named by the smallest location that
holds it -- Wien, a Land with no Gemeinde -- so the report says what is
missing, not only how much.

Some land is no tier's to cover: Svalbard and Jan Mayen are Norway's and in
no kommune, Crimea's Ukrainian raiony have no hromada under them, and Brčko
District, a municipality of its own under neither of Bosnia's entities, has
no municipality under it, nor has Tbilisi, a region of Georgia's and a city. The
importer names those by the OSM relation of their border
(``BaseImporter.coverage_outside``); they come off the country before anything
is measured, and the report names them with their area.

Lakes are not missing land. Some lie in no municipality -- Swiss cantons leave
parts of their lakes to none -- so the water inside the gaps is read from the
extract, when one is given, and taken off the country's area before the share
is worked out.
"""
import json
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from .importers import get_importer
from .importers.base import _location_index

#: Pieces of at most this many vertices; PostGIS's own example value.
SUBDIVIDE_VERTICES = 256

#: Gaps smaller than this are slivers between borders drawn a hair apart, and
#: are counted but not listed.
LISTED_GAP_KM2 = 1.0

#: How many gaps the report lists, the largest first.
LISTED_GAPS = 20

#: What counts as water inside a gap, as (key, value) tag pairs.
WATER_TAGS = (('natural', 'water'), ('landuse', 'reservoir'), ('waterway', 'riverbank'))

TABLES = {'countrysubarea': 'locations_countrysubarea', 'place': 'locations_place'}


class Command(BaseCommand):
    help = ("Report how much of a country its regions and municipalities cover, "
            "with the largest gaps and what holds them.")

    def add_arguments(self, parser):
        parser.add_argument('country', help='The importer name: sweden, poland.')
        parser.add_argument('--extract', default=None,
                            help='The OSM extract to read water from; by default the '
                                 'one the import read, if it is still there.')
        parser.add_argument('--no-water', action='store_true', default=False,
                            help='Take no water off the country.')
        parser.add_argument('--json', default=None, help='Write the report here too.')
        parser.add_argument('--require', type=float, default=None,
                            help='Fail when a tier covers less than this percentage.')

    def handle(self, *args, **options):
        importer = get_importer(options['country'])
        if importer is None:
            raise CommandError('No importer called {!r}.'.format(options['country']))
        extract = None
        if not options.get('no_water'):
            extract = options.get('extract') or self.default_extract(options['country'])
        report = self.measure(importer, extract=extract)
        for line in self.summary(report):
            self.stdout.write(line)
        if options.get('json'):
            with open(options['json'], 'w') as f:
                json.dump(report, f, ensure_ascii=False, indent=1)
        required = options.get('require')
        if required is not None:
            short = [name for name, tier in report['tiers'].items()
                     if not tier['none'] and (tier['coverage'] is None or tier['coverage'] < required)]
            if short:
                raise CommandError('{} cover less than {}% of {}.'.format(
                    ' and '.join(short), required, report['country']))

    @staticmethod
    def default_extract(country):
        """The file the import read, cut or merged or the country's own, if it is still there."""
        from .locations_import import Command as Import

        found = Import()
        for path in (os.path.join(found.data_dir, '%s-cut-latest.osm.pbf' % country),
                     found._merged_osm_file_path(country),
                     found._get_osm_file_path(country)):
            if os.path.exists(path):
                return path
        return None

    @classmethod
    def measure(cls, importer, extract=None):
        from ...models import Country

        country = Country.objects.get(iso2=importer.iso2)
        with connection.cursor() as cursor:
            cls._country_pieces(cursor, country.pk)
            outside = cls._take_off(cursor, importer.coverage_outside)
            cursor.execute('SELECT coalesce(sum(ST_Area(g::geography)), 0) / 1e6 FROM cov_country')
            country_km2 = cursor.fetchone()[0]
            report = {'country': country.name, 'iso2': importer.iso2, 'extract': extract,
                      'country_km2': round(country_km2, 1), 'outside': outside, 'tiers': {}}
            for name, tier in importer.coverage_tiers().items():
                report['tiers'][name] = cls._tier(cursor, tier, country_km2, extract)
            cursor.execute('DROP TABLE IF EXISTS cov_country')
        return report

    @staticmethod
    def _country_pieces(cursor, country_id):
        cursor.execute('DROP TABLE IF EXISTS cov_country')
        cursor.execute("""
            CREATE TEMP TABLE cov_country AS
            SELECT ST_Subdivide(ST_MakeValid(border), %s) AS g
            FROM "locations_country" WHERE id = %s AND border IS NOT NULL
        """, [SUBDIVIDE_VERTICES, country_id])
        cursor.execute('CREATE INDEX ON cov_country USING gist (g)')

    @staticmethod
    def _take_off(cursor, relation_ids):
        """Cut the territories no tier covers out of the country's pieces; what was cut, by relation."""
        if not relation_ids:
            return []
        selects = ' UNION ALL '.join(
            'SELECT name, relation_osm_id, border FROM "{}" '
            'WHERE relation_osm_id = ANY(%s) AND border IS NOT NULL'.format(table)
            for table in TABLES.values())
        cursor.execute('DROP TABLE IF EXISTS cov_outside')
        cursor.execute("""
            CREATE TEMP TABLE cov_outside AS
            SELECT name, relation_osm_id, ST_Subdivide(ST_MakeValid(border), %s) AS g
            FROM (SELECT DISTINCT ON (relation_osm_id) * FROM ({}) t) o
        """.format(selects), [SUBDIVIDE_VERTICES] + [list(relation_ids)] * len(TABLES))
        cursor.execute('CREATE INDEX ON cov_outside USING gist (g)')
        cursor.execute("""
            SELECT relation_osm_id, min(name), sum(ST_Area(g::geography)) / 1e6
            FROM cov_outside GROUP BY relation_osm_id
        """)
        found = {relation: (name, km2) for relation, name, km2 in cursor.fetchall()}
        cursor.execute("""
            UPDATE cov_country c
            SET g = ST_Difference(c.g, (SELECT ST_Union(o.g) FROM cov_outside o WHERE o.g && c.g))
            WHERE EXISTS (SELECT 1 FROM cov_outside o WHERE o.g && c.g)
        """)
        cursor.execute('DELETE FROM cov_country WHERE ST_IsEmpty(g)')
        cursor.execute('DROP TABLE cov_outside')
        return [{'relation': relation,
                 'name': found[relation][0] if relation in found else None,
                 'km2': round(found[relation][1], 1) if relation in found else None}
                for relation in relation_ids]

    @classmethod
    def _tier(cls, cursor, tier, country_km2, extract):
        """One tier's share of the country, its gaps and the water in them."""
        result = {'levels': None if tier is None else [[m, list(l)] for m, l in tier],
                  'none': tier == (), 'covered_km2': None, 'gaps_km2': None,
                  'water_km2': 0.0, 'coverage': None, 'gaps': []}
        if not tier:
            return result
        cursor.execute('DROP TABLE IF EXISTS cov_tier')
        selects = ' UNION ALL '.join(
            'SELECT border FROM "{}" WHERE admin_level = ANY(%s) AND border IS NOT NULL'.format(
                TABLES[model])
            for model, _ in tier)
        cursor.execute("""
            CREATE TEMP TABLE cov_tier AS
            SELECT ST_Subdivide(ST_MakeValid(t.border), %s) AS g FROM ({}) t
        """.format(selects), [SUBDIVIDE_VERTICES] + [list(levels) for _, levels in tier])
        cursor.execute('CREATE INDEX ON cov_tier USING gist (g)')
        # what of each piece of the country no piece of the tier covers, then
        # joined up, so that one gap is one row however many pieces it spans
        cursor.execute('DROP TABLE IF EXISTS cov_gaps')
        cursor.execute("""
            CREATE TEMP TABLE cov_gaps AS
            SELECT (ST_Dump(ST_Union(left_over))).geom AS g
            FROM (
                SELECT ST_Difference(c.g, coalesce(
                           (SELECT ST_Union(t.g) FROM cov_tier t WHERE t.g && c.g),
                           ST_GeomFromText('POLYGON EMPTY', 4326))) AS left_over
                FROM cov_country c
            ) d
            WHERE NOT ST_IsEmpty(left_over)
        """)
        cursor.execute('ALTER TABLE cov_gaps ADD COLUMN km2 double precision, ADD COLUMN id serial')
        cursor.execute('UPDATE cov_gaps SET km2 = ST_Area(g::geography) / 1e6')
        cursor.execute('SELECT coalesce(sum(km2), 0) FROM cov_gaps')
        gaps_km2 = cursor.fetchone()[0]

        water = cls._water_in_gaps(cursor, extract) if extract and gaps_km2 >= LISTED_GAP_KM2 else {}
        cursor.execute("""
            SELECT id, km2, ST_X(p), ST_Y(p)
            FROM (SELECT id, km2, ST_PointOnSurface(g) AS p FROM cov_gaps
                  WHERE km2 >= %s ORDER BY km2 DESC LIMIT %s) x
        """, [LISTED_GAP_KM2, LISTED_GAPS])
        for gap_id, km2, lon, lat in cursor.fetchall():
            result['gaps'].append({
                'km2': round(km2, 1), 'water_km2': round(water.get(gap_id, 0.0), 1),
                'lon': round(lon, 4), 'lat': round(lat, 4),
                'inside': cls._what_holds(cursor, lon, lat)})
        water_km2 = sum(water.values())
        land = country_km2 - water_km2
        result.update({
            'covered_km2': round(country_km2 - gaps_km2, 1),
            'gaps_km2': round(gaps_km2, 1),
            'water_km2': round(water_km2, 1),
            'coverage': round(100 * (country_km2 - gaps_km2) / land, 3) if land > 0 else None,
        })
        for table in ('cov_tier', 'cov_gaps'):
            cursor.execute('DROP TABLE IF EXISTS {}'.format(table))
        return result

    @staticmethod
    def _what_holds(cursor, lon, lat):
        """The smallest country subarea or place whose border holds a point."""
        cursor.execute("""
            SELECT name, kind, admin_level FROM (
                SELECT name, 'countrysubarea' AS kind, admin_level, area FROM "locations_countrysubarea"
                WHERE border IS NOT NULL AND ST_Intersects(border, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                UNION ALL
                SELECT name, 'place', admin_level, area FROM "locations_place"
                WHERE border IS NOT NULL AND ST_Intersects(border, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
            ) x ORDER BY area NULLS LAST LIMIT 1
        """, [lon, lat, lon, lat])
        row = cursor.fetchone()
        return '{} ({} {})'.format(*row) if row else None

    @classmethod
    def _water_in_gaps(cls, cursor, extract):
        """
        Square kilometres of water inside each gap, by the gap's id.

        Only polygons whose box meets a gap's box are kept: Sweden has some
        hundred thousand lakes, and a gap a handful.
        """
        import shapely
        from shapely import wkb as shapely_wkb

        cursor.execute('SELECT id, ST_AsBinary(ST_Envelope(g)) FROM cov_gaps WHERE km2 >= %s',
                       [LISTED_GAP_KM2])
        boxes = [shapely_wkb.loads(bytes(b)) for _, b in cursor.fetchall()]
        if not boxes:
            return {}
        tree = shapely.STRtree(boxes)
        cursor.execute('DROP TABLE IF EXISTS cov_water')
        cursor.execute('CREATE TEMP TABLE cov_water (g geometry(Geometry, 4326))')
        kept = []
        for geometry in cls.water_polygons(extract):
            if len(tree.query(geometry)):
                kept.append(shapely_wkb.dumps(geometry))
            if len(kept) >= 500:
                cls._insert_water(cursor, kept)
                kept = []
        cls._insert_water(cursor, kept)
        cursor.execute('CREATE INDEX ON cov_water USING gist (g)')
        cursor.execute("""
            SELECT gap.id, ST_Area(ST_Intersection(gap.g, w.g)::geography) / 1e6
            FROM cov_gaps gap
            CROSS JOIN LATERAL (
                SELECT ST_Union(ST_MakeValid(g)) AS g FROM cov_water WHERE g && gap.g
            ) w
            WHERE gap.km2 >= %s AND w.g IS NOT NULL
        """, [LISTED_GAP_KM2])
        water = {gap_id: km2 for gap_id, km2 in cursor.fetchall()}
        cursor.execute('DROP TABLE cov_water')
        return water

    @staticmethod
    def _insert_water(cursor, geometries):
        if geometries:
            cursor.executemany('INSERT INTO cov_water VALUES (ST_GeomFromWKB(%s, 4326))',
                               [[g] for g in geometries])

    @staticmethod
    def water_polygons(extract):
        """
        Every water area of an extract, as shapely geometries.

        The pass over Germany's extract grew past 13GB in five minutes and
        froze the machine, in de-2026-12-13; Great Britain's had reached
        10GB, Spain's 7GB. Two things held the memory:

        * the nodes' locations, every node of the extract in memory, which
          is pyosmium's default. They come from the import's own index
          instead, on disk where the settings put it there;
        * every closed way's area -- each building's -- kept until the end of
          the file. pyosmium hands over the areas it has assembled only after
          an object of the pass itself comes through, and with areas alone
          let through, none ever did. A water way is let through too, and
          the buildings' areas are dropped as they come.
        """
        import osmium
        from shapely import wkb as shapely_wkb

        factory = osmium.geom.WKBFactory()
        with _location_index() as storage:
            processor = (osmium.FileProcessor(extract)
                         .with_locations(storage)
                         .with_areas(osmium.filter.TagFilter(*WATER_TAGS))
                         .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY | osmium.osm.AREA))
                         .with_filter(osmium.filter.TagFilter(*WATER_TAGS)))
            for area in processor:
                if not isinstance(area, osmium.osm.Area):
                    continue        # a water way, let through to empty the buffer
                try:
                    yield shapely_wkb.loads(factory.create_multipolygon(area), hex=True)
                except (RuntimeError, ValueError):
                    continue        # an unclosed ring, or a relation missing members

    @staticmethod
    def summary(report):
        yield '{} ({}): {:,.1f} km2'.format(report['country'], report['iso2'], report['country_km2'])
        for territory in report.get('outside', ()):
            if territory['name'] is None:
                yield '  outside the tiers: relation {} not found, nothing taken off'.format(
                    territory['relation'])
            else:
                yield '  outside the tiers, taken off: {} {:,.1f} km2'.format(
                    territory['name'], territory['km2'])
        for name, tier in report['tiers'].items():
            if tier['none']:
                yield '  {}: the country has none'.format(name)
                continue
            if tier['levels'] is None:
                yield '  {}: not named by the importer'.format(name)
                continue
            yield '  {}: {:.2f}% covered, gaps {:,.1f} km2, water in them {:,.1f} km2  ({})'.format(
                name, tier['coverage'], tier['gaps_km2'], tier['water_km2'],
                ', '.join('{} {}'.format(m, '/'.join(map(str, l))) for m, l in tier['levels']))
            for gap in tier['gaps']:
                yield '    {:>10,.1f} km2 (water {:,.1f}) at {},{}: {}'.format(
                    gap['km2'], gap['water_km2'], gap['lat'], gap['lon'], gap['inside'])
