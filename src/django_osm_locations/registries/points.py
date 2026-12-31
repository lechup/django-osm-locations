"""
A register of address points beside OSM's, as PRG was the first: its houses
paired with OSM's, its postcodes given to OSM's that have none, and the rest
added, named as OSM names their street.

One house is in both more often than not, under two names: OSM's "Tadeusza
Kościuszki" where the register has "Kościuszki", "Generała" for "gen.". A
house is paired by its town, street and number within PAIR_METRES, failing
that by its number within NEAR_METRES under another name. A register's
reading (points()) gives its points as rows; how it names a street, and
whether its town is part of the key, is its own (street_name, KEY_BY_SETTLEMENT).
"""
import csv
import io
import os
import re
from contextlib import closing, contextmanager
from datetime import datetime

from django.contrib.gis.geos import Point
from django.db import DatabaseError, connection, transaction

from ..utils.duplicates import SAME_HOUSE_METRES
from ..utils.recalc_scope import within_reach
from . import Registry

#: The key a house is paired by: the text lower-cased, with no spaces, dots,
#: hyphens or quotes. As SQL, of the expression given.
NORMALIZED = "regexp_replace(lower(coalesce({}, '')), '[[:space:].\\-\"]+', '', 'g')"

#: And its number so, with its hyphens and slashes: 1-3 is no 13, nor 5/7 57.
NUMBER = "regexp_replace(lower(coalesce({}, '')), '[[:space:].\"]+', '', 'g')"

WORD = re.compile(r'\w+')

#: The word a street's name ends with, as compatible() reads it. As SQL, of the expression given.
LAST_WORD = "lower(substring({} from '([[:alnum:]]+)[^[:alnum:]]*$'))"


def normalized(sql):
    return NORMALIZED.format(sql)


def number_key(sql):
    return NUMBER.format(sql)


def learned_names(rows, check):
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


#: Not a row another country's recalculation placed: a database may hold the
#: neighbours, and Poland's box takes in Görlitz and Frankfurt (Oder) across
#: the river. A row of a fresh import is in none yet. As the recalculation
#: scopes an address (ADDRESS_SCOPE).
NOT_ANOTHERS = "coalesce(nullif({a}.country[1][2], ''), {a}.country[2][2], '') IN ('', %s)"


class _Resumed:
    """
    The batch ``first`` taken from ``rest``, then the rest. Let go of once
    it is read, and not kept the whole step: 500,000 rows of tuples, some
    400 MB. Closed, ``rest`` is too, read or not -- PRG's copy of 7.3 GB,
    unpacked for the first batch, goes when a step fails, not when the
    traceback lets go of it.
    """

    def __init__(self, first, rest):
        self.first, self.rest = first, rest

    def __iter__(self):
        return self

    def __next__(self):
        if self.first is not None:
            batch, self.first = self.first, None
            return batch
        return next(self.rest)

    def close(self):
        self.first = None
        getattr(self.rest, 'close', lambda: None)()


class PointRegister(Registry):
    """
    A register read as points: ``(registry_id, number, postcode, street,
    named, street_id, settlement, settlement_id, x, y)``, ``named`` its street
    as OSM would begin it and x, y in ``srid``.
    """
    #: The register's coordinates.
    srid = 4326
    #: Whether a house is paired by its town too, and not by its street and
    #: number alone: where OSM's town and the register's are the same names.
    KEY_BY_SETTLEMENT = True
    #: What parts a street's ``named`` of several names, each OSM's name of it
    #: in one language: paired by each, and added with all where OSM has none.
    NAME_SEPARATOR = None
    #: Its numbers' key, as SQL of the expression given: NUMBER's, or one
    #: of a register whose dot means something, which keeps it.
    NUMBER_KEY = NUMBER
    #: Whether its points of one id are one house, of which the one nearest
    #: their middle stands for it: a register of a point for each building.
    ONE_POINT_PER_ID = False
    #: How far apart a house can be in the two and still be paired by its
    #: town, street and number: the median of PRG's pairs was 3.2 m, and 99%
    #: of them within 39 m.
    PAIR_METRES = 1000
    #: And by its number alone, under other names.
    NEAR_METRES = 50
    #: Where the two name two streets, the last word of the register's not
    #: in OSM's: a house of the street beside beyond it. See _pair.
    OTHER_STREET_METRES = 25
    #: OSM's rows of one house -- a building, the shop in it -- and the
    #: register's points that take one OSM house and are one house: one
    #: number on one street within this, as the recalculation merges them.
    HOUSE_METRES = SAME_HOUSE_METRES

    @classmethod
    def street_name(cls, name):
        """The register's name of a street as OSM would begin it."""
        return ' '.join((name or '').split())

    @classmethod
    def names(cls, name):
        """The names a street of the register goes by, one for each language."""
        if cls.NAME_SEPARATOR and cls.NAME_SEPARATOR in (name or ''):
            return [part for part in (name or '').split(cls.NAME_SEPARATOR) if part.strip()]
        return [name or '']

    @classmethod
    def _number(cls, sql):
        """A number's key, as SQL of ``sql``: by NUMBER_KEY."""
        return cls.NUMBER_KEY.format(sql)

    @classmethod
    def compatible(cls, registry_name, osm_name):
        """
        Whether OSM's name can be the register's street's: it has the word the
        register's ends with, in one of its languages. "Tadeusza Kościuszki"
        for "Kościuszki", "Generała Józefa Bema" for "gen. Józefa Bema" -- and
        not "Leśna" for "Polna", the house on the corner whose number is 5 on
        both.
        """
        others = WORD.findall((osm_name or '').lower())
        for name in cls.names(registry_name):
            words = WORD.findall(cls.street_name(name).lower())
            if words and words[-1] in others:
                return True
        return False

    @classmethod
    def same_street(cls, registry_name, osm_name):
        """
        Whether the two names are one street's, each ending in a word of the
        other: "Generała Józefa Bema" and "gen. Józefa Bema", and not "Polna
        Boczna" and "Polna", which may be the street beside.
        """
        others = WORD.findall((osm_name or '').lower())
        for name in cls.names(registry_name):
            words = WORD.findall(cls.street_name(name).lower())
            if words and others and words[-1] in others and others[-1] in words:
                return True
        return False

    @classmethod
    def points(cls, path, say=print):
        """Its points, a list of rows at a time, as registry_points holds them."""
        raise NotImplementedError

    @classmethod
    def add_addresses(cls, importer, say=print, points=None):
        """
        Add the register's houses OSM has not, and its postcode to OSM's that
        has none. ``points`` stands for the file, as points() reads it.
        """
        start = datetime.now()
        say('Adding the addresses of {} {} ...'.format(cls.attribution, start))
        day = path = None
        if points is None:
            path = cls.ensure(say=say)
            # before its points are read; and the file it is of, which another
            # import may replace meanwhile (_same_file, after)
            read = cls._file(path)
            day = cls.edition_date(path, say=say)
            points = cls.points(path, say=say)
        # none at all is a file that cannot be read as it was, not a register
        # that has no houses: what it added before stays as it was
        points = iter(points)
        first = next((rows for rows in points if rows), None)
        if first is None:
            getattr(points, 'close', lambda: None)()
            say('  no points read: the addresses it added before, and the postcodes it gave, are kept as they were')
            return 0
        points = _Resumed(first, points)
        del first
        with closing(points), transaction.atomic(), connection.cursor() as cursor:
            # one process: each worker of a query over millions would take its
            # own work_mem for each of its sorts, on a machine of 16 GB, and the
            # container's /dev/shm holds no shared hash of millions anyway
            cursor.execute("SET LOCAL max_parallel_workers_per_gather = 0")
            cursor.execute("SET LOCAL work_mem = '256MB'")
            # its temporary tables, of millions of rows each, in a gigabyte of
            # memory rather than PostgreSQL's 8 MB: Poland's pairing took
            # 810 s with it, 1,048 s without. Only before a session's first
            # temporary table: one that has had one keeps what it has. The
            # session keeps it to its end, and is closed after (_let_go_of_buffers)
            try:
                with transaction.atomic():
                    cursor.execute("SET LOCAL temp_buffers = '1GB'")
                buffers = True
            except DatabaseError:
                buffers = False
            # its postcodes of before, given anew below: an import has put
            # OSM's own back already, and a newer register's may differ
            cursor.execute("""UPDATE "locations_address" SET postcode = '', postcode_registry = ''
                              WHERE postcode_registry = %s""", [cls.code])
            # and its houses merged before a house again: those OSM has, by
            # the pairing below, merged into it again; the rest for the
            # recalculation to merge again, with the postcode they give the
            # house they go into -- which no step takes back once merged
            cursor.execute("""UPDATE "locations_address" SET is_merged = false, merged_into_id = NULL
                              WHERE registry_id LIKE %s AND is_merged""", [cls.code + ':%'])
            loaded = cls._load(cursor, points)
            say('  {} points read'.format(loaded))
            if day is not None and cls._file(path) != read:
                say('  its file was replaced while it was read: the date of its data is not noted')
                day = None
            country = getattr(getattr(importer, 'country', None), 'slug', None)
            cls._pair(cursor, importer.country_border, country)
            cursor.execute("SELECT count(*) FROM registry_pairs")
            paired = cursor.fetchone()[0]
            cursor.execute("SELECT count(*) FROM registry_near")
            near = cursor.fetchone()[0]
            say('  {} OSM addresses of the same {}street and number, '
                '{} of the same number nearby'.format(paired, 'town, ' if cls.KEY_BY_SETTLEMENT else '', near))
            cursor.execute("CREATE TEMP TABLE registry_names "
                           "(settlement_id text, street_id text, name text) ON COMMIT DROP")
            cursor.execute(cls.LEARNED)
            by_houses = cls._name(cursor, learned_names(
                # a house of the number nearby may be the corner's of the street
                # beside: its name only where it is one street's with the register's
                [row[:5] for row in cursor.fetchall()
                 if (cls.compatible if row[5] else cls.same_street)(row[2], row[3])],
                check=lambda *names: True))
            # a street none of whose houses OSM has, by the OSM street they are on
            cursor.execute(cls.BESIDE.format(theirs='' if country is None else
                                             ' AND ' + NOT_ANOTHERS.format(a='s')),
                           [] if country is None else [country])
            beside = cls._name(cursor, learned_names(cursor.fetchall(), check=cls.same_street))
            say('  {} of its streets named as OSM names them by their houses, {} by the street '
                'they are on'.format(by_houses, beside))
            cursor.execute(cls.POSTCODES, [cls.code])
            say('  {} OSM addresses given its postcode'.format(cursor.rowcount))
            cursor.execute("CREATE TEMP TABLE registry_added (registry_id text PRIMARY KEY) ON COMMIT DROP")
            added, outside = cls._add(importer, cursor, say=say)
            say('  {} addresses added or kept, {} outside the border left out'.format(added, outside))
            # rewritten in place, its own keep what the recalculation derived
            # of them as OSM's do. Those OSM has now are merged into OSM's
            # house, which carries their ids, so that a link to one leads there
            # (search.former_slugs); those the register has no longer go
            cursor.execute("""
                CREATE TEMP TABLE registry_gone ON COMMIT DROP AS
                SELECT a.id, h.oid FROM "locations_address" a
                LEFT JOIN (
                    SELECT DISTINCT ON (p.registry_id) p.registry_id, x.oid
                    FROM (SELECT pid, oid FROM registry_pairs UNION ALL SELECT pid, oid FROM registry_near) x
                    JOIN registry_houses p ON p.id = x.pid
                    ORDER BY p.registry_id, x.oid
                ) h ON h.registry_id = a.registry_id
                WHERE a.registry_id LIKE %s
                  AND NOT EXISTS (SELECT 1 FROM registry_added r WHERE r.registry_id = a.registry_id)
            """, [cls.code + ':%'])
            # what was merged into one of them goes on with it, or is a house
            # again, for the recalculation to place: no step takes a merge back
            cursor.execute("""
                UPDATE "locations_address" a SET is_merged = g.oid IS NOT NULL, merged_into_id = g.oid
                FROM registry_gone g WHERE a.merged_into_id = g.id
            """)
            cursor.execute("""
                UPDATE "locations_address" a SET is_merged = true, merged_into_id = g.oid
                FROM registry_gone g WHERE a.id = g.id AND g.oid IS NOT NULL
            """)
            osms = cursor.rowcount
            cursor.execute("""DELETE FROM "locations_address"
                              WHERE id IN (SELECT id FROM registry_gone WHERE oid IS NULL)""")
            say('  of its addresses from before, {} merged into the house OSM has now, {} removed'.format(
                osms, cursor.rowcount))
            # ON COMMIT is no end where this is inside a transaction of its caller's
            cursor.execute("DROP TABLE " + ', '.join(cls.TABLES + (('registry_keys',) if cls.NAME_SEPARATOR else ())))
            # what a pack built of it says it is as of (registries.notice):
            # where it cannot be told, not the date of the houses replaced
            cls.record_edition(day)
        cls._let_go_of_buffers(buffers)
        end = datetime.now()
        say('Addresses of {} added: {}, took: {}\n'.format(cls.attribution, end, end - start))
        return added

    @staticmethod
    def _file(path):
        """Which file ``path`` is: another put in its place is another."""
        try:
            found = os.stat(path)
        except OSError:
            return None
        return found.st_ino, found.st_size, found.st_mtime_ns

    #: What it is worked out in, for the transaction alone.
    TABLES = ('registry_houses', 'osm_houses', 'registry_pairs', 'osm_paired', 'registry_near', 'registry_names',
              'registry_added', 'registry_gone')

    @classmethod
    def _key(cls, settlement, street, number):
        """A house's key, as SQL of the three expressions: by its town too where KEY_BY_SETTLEMENT."""
        parts = ([normalized(settlement)] if cls.KEY_BY_SETTLEMENT else []) + [normalized(street), cls._number(number)]
        return " || '|' || ".join(parts)

    @classmethod
    def _parts_sql(cls, column):
        """The names of the street ``column`` holds, as SQL of a set to select from: ``part``."""
        if cls.NAME_SEPARATOR:
            return "unnest(string_to_array({}, '{}')) AS part".format(column, cls.NAME_SEPARATOR.replace("'", "''"))
        return 'unnest(ARRAY[{}]) AS part'.format(column)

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
        try:
            for rows in points:
                buffer = io.StringIO()
                csv.writer(buffer).writerows(rows)
                buffer.seek(0)
                cursor.copy_expert("COPY registry_points FROM STDIN WITH (FORMAT csv)", buffer)
                loaded += len(rows)
        finally:
            # the file's copy goes as its reading stops, and not when the
            # traceback that keeps it lets go
            getattr(points, 'close', lambda: None)()
        source = 'registry_points'
        if cls.ONE_POINT_PER_ID:
            # the house is where most of its buildings are: the point of them
            # nearest their middle
            source = """(
                SELECT DISTINCT ON (q.registry_id) q.registry_id, q.number, q.postcode, q.street, q.named,
                       q.street_id, q.settlement, q.settlement_id, q.x, q.y
                FROM (SELECT p.*, avg(p.x) OVER w AS mx, avg(p.y) OVER w AS my
                      FROM registry_points p WINDOW w AS (PARTITION BY p.registry_id)) q
                ORDER BY q.registry_id, (q.x - q.mx) ^ 2 + (q.y - q.my) ^ 2, q.x, q.y
            )"""
        cursor.execute("""
            CREATE TEMP TABLE registry_houses ON COMMIT DROP AS
            SELECT row_number() OVER () AS id, r.*,
                   -- by its street as OSM would begin it: Floriańska, not ul. Floriańska
                   CASE WHEN r.named <> ''
                        THEN {street_key}
                        -- without a street: begun so that no street's key of a house
                        -- without its town is the same, Zawada 5 of a town and of a village
                        ELSE '#' || {settlement} || '|' || {number} END AS k,
                   {number} AS n,
                   -- the word each of its street's names ends with, as compatible() reads it
                   ARRAY(SELECT DISTINCT {last} FROM {parts} WHERE {last} IS NOT NULL) AS lasts,
                   ST_SetSRID(ST_MakePoint(r.x, r.y), {srid}) AS g
            FROM {source} r
        """.format(street_key=cls._key('r.settlement', 'r.named', 'r.number'),
                   settlement=normalized('r.settlement'), number=cls._number('r.number'),
                   last=LAST_WORD.format('part'), parts=cls._parts_sql('r.named'),
                   srid=cls.srid, source=source))
        cursor.execute("DROP TABLE registry_points")
        cursor.execute("CREATE INDEX ON registry_houses (k)")
        cursor.execute("CREATE INDEX ON registry_houses USING gist (g)")
        cursor.execute("ANALYZE registry_houses")
        if cls.NAME_SEPARATOR:
            # a key for each of its street's names: OSM names it in one
            cursor.execute("""
                CREATE TEMP TABLE registry_keys ON COMMIT DROP AS
                SELECT p.id, p.k, p.g FROM registry_houses p
                UNION
                SELECT p.id, {part_key}, p.g FROM registry_houses p CROSS JOIN {parts}
                WHERE strpos(p.named, '{separator}') > 0 AND trim(part) <> ''
            """.format(part_key=cls._key('p.settlement', 'trim(part)', 'p.number'),
                       parts=cls._parts_sql('p.named'), separator=cls.NAME_SEPARATOR.replace("'", "''")))
            cursor.execute("CREATE INDEX ON registry_keys (k)")
            cursor.execute("ANALYZE registry_keys")
        return loaded

    @staticmethod
    def _let_go_of_buffers(taken):
        """
        A session keeps the temporary tables' buffers it took until it ends,
        whatever the setting says after: the step's session is closed, and the
        next query opens another. Not where it is inside its caller's
        transaction, nor where the caller commits it (autocommit off).
        """
        if taken and not connection.in_atomic_block and connection.get_autocommit():
            connection.close()

    @staticmethod
    @contextmanager
    def _without_nested_loops(cursor):
        """
        A join of the same key within a distance, planned without a nested
        loop. The planner takes the distance to leave a few thousand rows of
        it, and Poland's leave 7.7 million: it looked each of 8.4 million up
        in the key's index, where without the loop it merges the two in the
        key's order. registry_pairs took 268 s with the loop, 136 s without;
        osm_paired 173 s and 49 s.
        """
        cursor.execute("SELECT current_setting('enable_nestloop')")
        was = cursor.fetchone()[0]
        cursor.execute("SELECT set_config('enable_nestloop', 'off', true)")
        yield
        cursor.execute("SELECT set_config('enable_nestloop', %s, true)", [was])

    @classmethod
    def _pair(cls, cursor, border, country=None):
        """registry_pairs and registry_near: which of its points OSM has, and as which address."""
        cursor.execute("""
            CREATE TEMP TABLE osm_houses ON COMMIT DROP AS
            SELECT a.id,
                   CASE WHEN a.street_name <> ''
                        THEN {street_key}
                        -- without a street its name is the place and the number
                        ELSE '#' || {hung_on} || '|' || {number} END AS k,
                   {number} AS n,
                   regexp_split_to_array(lower(a.street_name), '[^[:alnum:]]+') AS words,
                   a.street_name <> '' AS named,
                   ST_Transform(a.center, {srid}) AS g
            FROM "locations_address" a
            WHERE NOT a.is_merged AND a.registry_id = '' AND a.center IS NOT NULL{within}
        """.format(street_key=cls._key('a.settlement_name', 'a.street_name', 'a.house_number'),
                   number=cls._number('a.house_number'), srid=cls.srid,
                   hung_on=normalized("CASE WHEN right(a.name, length(a.house_number)) = a.house_number "
                                      "THEN left(a.name, length(a.name) - length(a.house_number)) "
                                      "ELSE a.name END"),
                   # the country's, of a database that may hold others
                   within=('' if border is None else ' AND a.center && ST_SetSRID(ST_GeomFromText(%s), 4326)')
                   + ('' if country is None else ' AND ' + NOT_ANOTHERS.format(a='a'))),
            ([] if border is None else [border.envelope.wkt]) + ([] if country is None else [country]))
        cursor.execute("CREATE INDEX ON osm_houses (k)")
        cursor.execute("CREATE INDEX ON osm_houses USING gist (g)")
        cursor.execute("ANALYZE osm_houses")
        # the same town, street and number: the nearest. And of the points
        # that take one OSM house, those of one house with the nearest: of two
        # villages Nowa Wieś 600 m apart, numbered without streets, OSM may
        # have the house 14 of one, and the other's is added
        with cls._without_nested_loops(cursor):
            cursor.execute("""
                CREATE TEMP TABLE registry_pairs ON COMMIT DROP AS
                SELECT pid, oid, d FROM (
                    SELECT c.*, min(c.d) OVER (PARTITION BY c.oid) AS nearest
                    FROM (
                        SELECT DISTINCT ON (p.id) p.id AS pid, o.id AS oid, ST_Distance(p.g, o.g) AS d
                        FROM {keys} p
                        JOIN osm_houses o ON o.k = p.k AND ST_DWithin(p.g, o.g, {metres})
                        ORDER BY p.id, ST_Distance(p.g, o.g), o.id
                    ) c
                ) c
                WHERE d <= nearest + {house}
            """.format(keys='registry_keys' if cls.NAME_SEPARATOR else 'registry_houses',
                       metres=cls.PAIR_METRES, house=cls.HOUSE_METRES))
        cursor.execute("CREATE INDEX ON registry_pairs (pid)")
        cursor.execute("CREATE INDEX ON registry_pairs (oid)")
        cursor.execute("ANALYZE registry_pairs")
        # OSM's rows of a house paired, a building and the shop in it with its
        # address, until the recalculation merges them: none is another's
        with cls._without_nested_loops(cursor):
            cursor.execute("""
                CREATE TEMP TABLE osm_paired ON COMMIT DROP AS
                SELECT DISTINCT o.id FROM registry_pairs x
                JOIN osm_houses t ON t.id = x.oid
                JOIN osm_houses o ON o.k = t.k AND ST_DWithin(o.g, t.g, {house})
            """.format(house=cls.HOUSE_METRES))
        cursor.execute("CREATE INDEX ON osm_paired (id)")
        cursor.execute("ANALYZE osm_paired")
        # not paired: the OSM address of the number nearby, not paired
        # either, of its street first and failing that the nearest, and of
        # the points that take one OSM address the one of its street, failing
        # that the nearest: one house is one. Gen. Józefa Bema 1 takes the
        # Generała Józefa Bema 1 OSM has at the corner, and not the Tadeusza
        # Kościuszki 1 nearer that the register's Kościuszki 1 takes; Leśna 1
        # beside the Kościuszki 1 is added. Of two streets' names within
        # OTHER_STREET_METRES: of PRG's 17,102 pairs of two names in December
        # 2026, 87% were within 10 m, many a street renamed (Wiązowa,
        # Grabowa); of 40 of the 672 beyond 25 m, 27 were the house beside
        # (Sportowa 1, Chłodna 1), 9 a square's corner, 4 a name spelled
        # otherwise (Tysiąclecia PP, Tysiąclecia Państwa Polskiego)
        cursor.execute("""
            CREATE TEMP TABLE registry_near ON COMMIT DROP AS
            SELECT DISTINCT ON (o.id) p.id AS pid, o.id AS oid
            FROM registry_houses p
            CROSS JOIN LATERAL (
                SELECT o.id, o.g <-> p.g AS d, p.lasts && o.words AS alike
                FROM osm_houses o
                WHERE ST_DWithin(o.g, p.g, {metres}) AND o.n = p.n
                  AND NOT EXISTS (SELECT 1 FROM osm_paired x WHERE x.id = o.id)
                  AND (cardinality(p.lasts) = 0 OR NOT o.named OR p.lasts && o.words
                       OR ST_DWithin(o.g, p.g, {other}))
                ORDER BY p.lasts && o.words DESC, o.g <-> p.g, o.id LIMIT 1
            ) o
            WHERE p.n <> '' AND NOT EXISTS (SELECT 1 FROM registry_pairs x WHERE x.pid = p.id)
            ORDER BY o.id, o.alike DESC, o.d, p.id
        """.format(metres=cls.NEAR_METRES, other=cls.OTHER_STREET_METRES))
        cursor.execute("CREATE INDEX ON registry_near (pid)")
        cursor.execute("ANALYZE registry_near")

    #: Its postcode where OSM's house has none, from the nearest point paired
    #: with it, or of the number nearby on the street OSM names as its own;
    #: never in place of one OSM has.
    POSTCODES = """
        UPDATE "locations_address" AS a SET postcode = v.postcode, postcode_registry = %s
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

    #: The OSM names of each of its streets, by its houses OSM has: and how
    #: many of them by their town, street and number, the rest by the number.
    LEARNED = """
        SELECT p.settlement_id, p.street_id, min(p.street), a.street_name, count(*), count(*) FILTER (WHERE x.exact)
        FROM (SELECT pid, oid, true AS exact FROM registry_pairs
              UNION ALL SELECT pid, oid, false FROM registry_near) x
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
          -- a box of its metres at the house's latitude: one of 0.002 degrees
          -- held 128 m east and west in Poland, and 72 m in Lapland
          ON s.lines && {box}
         AND ST_DWithin(s.lines::geography, w.at::geography, {metres})
        WHERE p.street_id <> '' AND s.name <> '' AND NOT s.is_merged{{theirs}}
          AND NOT EXISTS (SELECT 1 FROM registry_pairs x WHERE x.pid = p.id)
          AND NOT EXISTS (SELECT 1 FROM registry_near x WHERE x.pid = p.id)
          -- named already by its houses
          AND NOT EXISTS (SELECT 1 FROM registry_names n
                          WHERE n.settlement_id = p.settlement_id AND n.street_id = p.street_id)
        GROUP BY p.settlement_id, p.street_id, s.name
    """.format(metres=BESIDE_METRES, box=within_reach('w.at', BESIDE_METRES))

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
    def _add(cls, importer, cursor, say=print):
        """
        Write its houses OSM has not, as the import writes OSM's: ``(added,
        outside)``. Each one written is in registry_added.
        """
        from psycopg2.extras import execute_values

        from ..models import Address

        added = outside = unnamed = 0
        with connection.chunked_cursor() as rows:
            rows.execute(cls.MISSING)
            while True:
                batch = rows.fetchmany(10000)
                if not batch:
                    break
                written = []
                for rid, number, postcode, street, settlement, lon, lat in batch:
                    if rid == cls.code + ':':
                        # by nothing to write it by, another would be written over it
                        unnamed += 1
                        continue
                    point = Point(lon, lat, srid=4326)
                    # kept where it is already: a database imported before has
                    # its border clipped to the land, which an import's is not
                    written.append((rid,))
                    if not importer._within_country(point):
                        outside += 1
                        continue
                    defaults = importer._address_defaults(cls.tags(number, postcode, street, settlement))
                    defaults['center'] = point
                    # its id is what it is written by, as an OSM id is
                    importer._upsert(Address, 'registry_id', rid, defaults)
                    added += 1
                execute_values(cursor, "INSERT INTO registry_added VALUES %s ON CONFLICT DO NOTHING",
                               written, page_size=5000)
        importer._flush_writes()
        if unnamed:
            say('  {} of its points with no id left out'.format(unnamed))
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

