"""
Poland's address points, from the national register: PRG, published by GUGiK.

"Dane PRG są dostępne bezpłatnie i do dowolnego wykorzystania": under
art. 40a ust. 2 pkt 1 lit. a and art. 40c ust. 5 of Prawo geodezyjne i
kartograficzne no fee is charged and no licence is issued for them, as GUGiK
confirmed to the OSM community on 10 November 2020. Attributed as "PRG,
GUGiK" all the same.

One house is in both more often than not, under two names: of PRG's
8,624,700 points of 2026-12-23, 7,487,691 had an OSM address of the same
town, street and number within a kilometre, and 643,771 more one of the same
number within 50 metres under another name -- OSM's "Tadeusza Kościuszki"
where PRG has "Kościuszki", "Generała" for "gen.", no "ulica" before it. Both
are OSM's house. What is left, 493,238, is added, and named as OSM names its
street: by the OSM name its other houses carry, or by PRG's with "ulica" off
it where OSM has none of its houses.
"""
import csv
import io
import re
from datetime import datetime

from django.contrib.gis.geos import Point
from django.db import connection, transaction

from . import Registry

#: The key a house is paired by: the text lower-cased, with no spaces, dots,
#: hyphens or quotes. As SQL, of the expression given.
NORMALIZED = "regexp_replace(lower(coalesce({}, '')), '[[:space:].\\-\"]+', '', 'g')"

#: A postcode as Poland writes it.
POSTCODE = re.compile(r'^\d{2}-\d{3}$')

#: ``PL.PZGIK.200_<local id>_<version>``: the point's id in the register,
#: without its version, which changes with every edit of the point.
LOCAL_ID = re.compile(r'^[^_]+_(.+)_[^_]+$')

#: How PRG begins a street's name, and how OSM does: no "ulica", and the
#: rest spelled out.
PREFIXES = {
    'ulica': '', 'ul.': '',
    'aleja': 'Aleja', 'al.': 'Aleja',
    'plac': 'Plac', 'pl.': 'Plac',
    'osiedle': 'Osiedle', 'os.': 'Osiedle',
}

WORD = re.compile(r'\w+')


def normalized(sql):
    return NORMALIZED.format(sql)


def street_name(name):
    """PRG's name of a street as OSM would begin it: "ulica Enklawa" is Enklawa, "al. Róż" Aleja Róż."""
    name = ' '.join((name or '').split())
    first, _, rest = name.partition(' ')
    spelled = PREFIXES.get(first.lower())
    if spelled is None or not rest:
        return name
    return '{} {}'.format(spelled, rest).strip()


def compatible(registry_name, osm_name):
    """
    Whether OSM's name can be the register's street's: it has the word the
    register's ends with. "Tadeusza Kościuszki" for "Kościuszki", "Generała
    Józefa Bema" for "gen. Józefa Bema" -- and not "Leśna" for "Polna", the
    house on the corner whose number is 5 on both.
    """
    words = WORD.findall(street_name(registry_name).lower())
    return bool(words) and words[-1] in WORD.findall((osm_name or '').lower())


def same_street(registry_name, osm_name):
    """
    Whether the two names are one street's, each ending in a word of the
    other: "Generała Józefa Bema" and "gen. Józefa Bema", and not "Polna
    Boczna" and "Polna", which may be the street beside.
    """
    words = WORD.findall(street_name(registry_name).lower())
    others = WORD.findall((osm_name or '').lower())
    return bool(words and others) and words[-1] in others and others[-1] in words


def learned_names(rows, check=compatible):
    """
    ``{(settlement id, street id): OSM's name}`` from ``rows`` of ``(settlement
    id, street id, the register's name, OSM's name, houses)``: for each of the
    register's streets the name the most of its houses OSM has carry, among
    those ``check`` says it can be.
    """
    best = {}
    for settlement, street, registry_name, osm_name, houses in rows:
        if not check(registry_name, osm_name):
            continue
        key = (settlement, street)
        if key not in best or (houses, best[key][1]) > (best[key][0], osm_name):
            best[key] = (houses, osm_name)
    return {key: name for key, (_, name) in best.items()}


def registry_id(value):
    found = LOCAL_ID.match(value or '')
    return 'PRG:' + (found.group(1) if found else value or '')[:60]


class Prg(Registry):
    code = 'PRG'
    attribution = 'PRG, GUGiK'
    url = 'https://opendata.geoportal.gov.pl/prg/adresy/PunktyAdresowe/POLSKA.zip'
    file_name = 'prg-punkty-adresowe-polska.zip'
    layer = 'PRG_PunktyAdresowe_POLSKA.shp'
    #: PL-1992, in metres
    srid = 2180
    FIELDS = ('ID_IIP', 'NUMER_PORZ', 'KOD_POCZT', 'NAZWA_ULC', 'ID_ULIC', 'NAZWA_MSC', 'ID_SIMC')
    #: Points read from the file at a time.
    BATCH = 500_000
    #: How far apart a house can be in the two and still be paired by its
    #: town, street and number: the median of the pairs was 3.2 m, and 99% of
    #: them within 39 m.
    PAIR_METRES = 1000
    #: And by its number alone, under other names.
    NEAR_METRES = 50

    @classmethod
    def points(cls, path):
        """The register's points, a list of rows at a time, as registry_points holds them."""
        import pyogrio
        import shapely

        source = '/vsizip/{}/{}'.format(path, cls.layer)
        total = pyogrio.read_info(source, encoding='UTF-8')['features']
        for skip in range(0, total, cls.BATCH):
            meta, _, geometry, values = pyogrio.raw.read(
                source, encoding='UTF-8', columns=list(cls.FIELDS),
                skip_features=skip, max_features=cls.BATCH)
            index = {name: i for i, name in enumerate(meta['fields'])}
            columns = [values[index[name]] for name in cls.FIELDS]
            xy = shapely.get_coordinates(shapely.from_wkb(geometry))
            if len(xy) != len(geometry):
                raise ValueError('a point with no position in {}'.format(path))
            rows = []
            for i in range(len(geometry)):
                rid, number, postcode, street, street_id, settlement, settlement_id = (
                    '' if column[i] is None else str(column[i]).strip() for column in columns)
                rows.append((registry_id(rid), number, postcode if POSTCODE.match(postcode) else '',
                             street, street_name(street), street_id, settlement, settlement_id,
                             xy[i][0], xy[i][1]))
            yield rows

    @classmethod
    def add_addresses(cls, importer, say=print, points=None):
        """
        Add the register's houses OSM has not, and its postcode to OSM's that
        has none. ``points`` stands for the file, as points() reads it.
        """
        start = datetime.now()
        say('Adding the addresses of {} {} ...'.format(cls.attribution, start))
        if points is None:
            points = cls.points(cls.ensure(say=say))
        with transaction.atomic(), connection.cursor() as cursor:
            # the container's /dev/shm holds no shared hash of millions
            cursor.execute("SET LOCAL enable_parallel_hash = off")
            cursor.execute("SET LOCAL work_mem = '256MB'")
            cursor.execute("""DELETE FROM "locations_address" WHERE registry_id LIKE %s""",
                           [cls.code + ':%'])
            say('  {} of its addresses from before removed'.format(cursor.rowcount))
            loaded = cls._load(cursor, points)
            say('  {} points read'.format(loaded))
            cls._pair(cursor, importer.country_border)
            cursor.execute("SELECT count(*) FROM registry_pairs")
            paired = cursor.fetchone()[0]
            cursor.execute("SELECT count(*) FROM registry_near")
            near = cursor.fetchone()[0]
            say('  {} OSM addresses of the same town, street and number, '
                '{} of the same number nearby'.format(paired, near))
            cursor.execute("CREATE TEMP TABLE registry_names "
                           "(settlement_id text, street_id text, name text) ON COMMIT DROP")
            cursor.execute(cls.LEARNED)
            by_houses = cls._name(cursor, learned_names(cursor.fetchall()))
            # a street none of whose houses OSM has, by the OSM street they are on
            cursor.execute(cls.BESIDE)
            beside = cls._name(cursor, learned_names(cursor.fetchall(), check=same_street))
            say('  {} of its streets named as OSM names them by their houses, {} by the street '
                'they are on'.format(by_houses, beside))
            cursor.execute(cls.POSTCODES)
            say('  {} OSM addresses given its postcode'.format(cursor.rowcount))
            added, outside = cls._add(importer)
            say('  {} addresses added, {} outside the border left out'.format(added, outside))
            # ON COMMIT is no end where this is inside a transaction of its caller's
            cursor.execute("DROP TABLE " + ', '.join(cls.TABLES))
        end = datetime.now()
        say('Addresses of {} added: {}, took: {}\n'.format(cls.attribution, end, end - start))
        return added

    #: What it is worked out in, for the transaction alone.
    TABLES = ('registry_houses', 'osm_houses', 'registry_pairs', 'registry_near', 'registry_names')

    @classmethod
    def _load(cls, cursor, points):
        cursor.execute("""
            CREATE TEMP TABLE registry_points (
                registry_id text, number text, postcode text, street text, named text,
                street_id text, settlement text, settlement_id text,
                x double precision, y double precision
            ) ON COMMIT DROP
        """)
        loaded = 0
        for rows in points:
            buffer = io.StringIO()
            csv.writer(buffer).writerows(rows)
            buffer.seek(0)
            cursor.copy_expert("COPY registry_points FROM STDIN WITH (FORMAT csv)", buffer)
            loaded += len(rows)
        cursor.execute("""
            CREATE TEMP TABLE registry_houses ON COMMIT DROP AS
            SELECT row_number() OVER () AS id, r.*,
                   -- by its street as OSM would begin it: Floriańska, not ul. Floriańska
                   CASE WHEN r.named <> ''
                        THEN {settlement} || '|' || {street} || '|' || {number}
                        ELSE '|' || {settlement} || {number} END AS k,
                   {number} AS n,
                   ST_SetSRID(ST_MakePoint(r.x, r.y), {srid}) AS g
            FROM registry_points r
        """.format(settlement=normalized('r.settlement'), street=normalized('r.named'),
                   number=normalized('r.number'), srid=cls.srid))
        cursor.execute("DROP TABLE registry_points")
        cursor.execute("CREATE INDEX ON registry_houses (k)")
        cursor.execute("CREATE INDEX ON registry_houses USING gist (g)")
        cursor.execute("ANALYZE registry_houses")
        return loaded

    @classmethod
    def _pair(cls, cursor, border):
        """registry_pairs and registry_near: which of its points OSM has, and as which address."""
        cursor.execute("""
            CREATE TEMP TABLE osm_houses ON COMMIT DROP AS
            SELECT a.id,
                   CASE WHEN a.street_name <> ''
                        THEN {settlement} || '|' || {street} || '|' || {number}
                        -- without a street its name is the place and the number
                        ELSE '|' || {name} END AS k,
                   {number} AS n,
                   ST_Transform(a.center, {srid}) AS g
            FROM "locations_address" a
            WHERE NOT a.is_merged AND a.registry_id = '' AND a.center IS NOT NULL{within}
        """.format(settlement=normalized('a.settlement_name'), street=normalized('a.street_name'),
                   number=normalized('a.house_number'), name=normalized('a.name'), srid=cls.srid,
                   # the country's, of a database that may hold others
                   within='' if border is None else ' AND a.center && ST_SetSRID(ST_GeomFromText(%s), 4326)'),
            [] if border is None else [border.envelope.wkt])
        cursor.execute("CREATE INDEX ON osm_houses (k)")
        cursor.execute("CREATE INDEX ON osm_houses USING gist (g)")
        cursor.execute("ANALYZE osm_houses")
        # the same town, street and number: the nearest
        cursor.execute("""
            CREATE TEMP TABLE registry_pairs ON COMMIT DROP AS
            SELECT DISTINCT ON (p.id) p.id AS pid, o.id AS oid, ST_Distance(p.g, o.g) AS d
            FROM registry_houses p
            JOIN osm_houses o ON o.k = p.k AND ST_DWithin(p.g, o.g, {metres})
            ORDER BY p.id, ST_Distance(p.g, o.g), o.id
        """.format(metres=cls.PAIR_METRES))
        cursor.execute("CREATE INDEX ON registry_pairs (pid)")
        cursor.execute("CREATE INDEX ON registry_pairs (oid)")
        cursor.execute("ANALYZE registry_pairs")
        # not paired: the nearest OSM address of the number, not paired either
        cursor.execute("""
            CREATE TEMP TABLE registry_near ON COMMIT DROP AS
            SELECT p.id AS pid, o.id AS oid
            FROM registry_houses p
            CROSS JOIN LATERAL (
                SELECT o.id FROM osm_houses o
                WHERE ST_DWithin(o.g, p.g, {metres}) AND o.n = p.n
                  AND NOT EXISTS (SELECT 1 FROM registry_pairs x WHERE x.oid = o.id)
                ORDER BY o.g <-> p.g, o.id LIMIT 1
            ) o
            WHERE p.n <> '' AND NOT EXISTS (SELECT 1 FROM registry_pairs x WHERE x.pid = p.id)
        """.format(metres=cls.NEAR_METRES))
        cursor.execute("CREATE INDEX ON registry_near (pid)")
        cursor.execute("ANALYZE registry_near")

    #: Its postcode where OSM's house has none, from the nearest point paired
    #: with it, or of the number nearby on the street OSM names as its own;
    #: never in place of one OSM has.
    POSTCODES = """
        UPDATE "locations_address" AS a SET postcode = v.postcode
        FROM (
            SELECT DISTINCT ON (x.oid) x.oid, x.postcode
            FROM (
                SELECT x.oid, x.d, p.id, p.postcode
                FROM registry_pairs x JOIN registry_houses p ON p.id = x.pid
                UNION ALL
                SELECT x.oid, ST_Distance(p.g, o.g), p.id, p.postcode
                FROM registry_near x
                JOIN registry_houses p ON p.id = x.pid
                JOIN osm_houses o ON o.id = x.oid
                JOIN "locations_address" oa ON oa.id = x.oid
                JOIN registry_names n ON n.settlement_id = p.settlement_id
                                     AND n.street_id = p.street_id AND n.name = oa.street_name
            ) x
            WHERE x.postcode <> ''
            ORDER BY x.oid, x.d, x.id
        ) v
        WHERE a.id = v.oid AND a.postcode = ''
    """

    #: The OSM names of each of its streets, by its houses OSM has.
    LEARNED = """
        SELECT p.settlement_id, p.street_id, min(p.street), a.street_name, count(*)
        FROM (SELECT pid, oid FROM registry_pairs UNION ALL SELECT pid, oid FROM registry_near) x
        JOIN registry_houses p ON p.id = x.pid
        JOIN "locations_address" a ON a.id = x.oid
        WHERE p.street_id <> '' AND a.street_name <> ''
        GROUP BY p.settlement_id, p.street_id, a.street_name
    """

    #: How near an OSM street its house is to be on it: as near as an
    #: address is to the street it names (Command.ADDRESS_STREET_METRES).
    BESIDE_METRES = 100

    #: The OSM streets its houses OSM has not are on, by name: what OSM calls
    #: a street none of whose houses it has.
    BESIDE = """
        SELECT p.settlement_id, p.street_id, min(p.street), s.name, count(*)
        FROM registry_houses p
        CROSS JOIN LATERAL (SELECT ST_Transform(p.g, 4326) AS at) w
        JOIN "locations_street" s
          ON s.lines && ST_Expand(w.at, 0.002)
         AND ST_DWithin(s.lines::geography, w.at::geography, {metres})
        WHERE p.street_id <> '' AND s.name <> '' AND NOT s.is_merged
          AND NOT EXISTS (SELECT 1 FROM registry_pairs x WHERE x.pid = p.id)
          AND NOT EXISTS (SELECT 1 FROM registry_near x WHERE x.pid = p.id)
          -- named already by its houses
          AND NOT EXISTS (SELECT 1 FROM registry_names n
                          WHERE n.settlement_id = p.settlement_id AND n.street_id = p.street_id)
        GROUP BY p.settlement_id, p.street_id, s.name
    """.format(metres=BESIDE_METRES)

    #: Its houses OSM has not, with the name OSM gives their street.
    MISSING = """
        SELECT p.registry_id, p.number, p.postcode, coalesce(n.name, p.named), p.settlement,
               ST_X(ST_Transform(p.g, 4326)), ST_Y(ST_Transform(p.g, 4326))
        FROM registry_houses p
        LEFT JOIN registry_names n ON n.settlement_id = p.settlement_id AND n.street_id = p.street_id
        WHERE p.n <> ''
          AND NOT EXISTS (SELECT 1 FROM registry_pairs x WHERE x.pid = p.id)
          AND NOT EXISTS (SELECT 1 FROM registry_near x WHERE x.pid = p.id)
        ORDER BY p.id
    """

    @staticmethod
    def _name(cursor, names):
        from psycopg2.extras import execute_values

        if names:
            execute_values(cursor, "INSERT INTO registry_names VALUES %s",
                           [(s, t, n) for (s, t), n in names.items()], page_size=5000)
        cursor.execute("ANALYZE registry_names")
        return len(names)

    @classmethod
    def _add(cls, importer):
        """Write its houses OSM has not, as the import writes OSM's: ``(added, outside)``."""
        from ..models import Address

        added = outside = 0
        with connection.chunked_cursor() as rows:
            rows.execute(cls.MISSING)
            while True:
                batch = rows.fetchmany(10000)
                if not batch:
                    break
                for rid, number, postcode, street, settlement, lon, lat in batch:
                    point = Point(lon, lat, srid=4326)
                    if not importer._within_country(point):
                        outside += 1
                        continue
                    defaults = importer._address_defaults(cls.tags(number, postcode, street, settlement))
                    defaults['center'] = point
                    # its id is what it is written by, as an OSM id is
                    importer._upsert(Address, 'registry_id', rid, defaults)
                    added += 1
        importer._flush_writes()
        return added, outside

    @staticmethod
    def tags(number, postcode, street, settlement):
        """The OSM tags the house would have: a street's in its town, or a house in its village."""
        tags = {'addr:housenumber': number, 'addr:postcode': postcode}
        if street:
            tags.update({'addr:street': street, 'addr:city': settlement})
        else:
            tags['addr:place'] = settlement
        return tags
