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
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime

from django.contrib.gis.geos import Point
from django.db import DatabaseError, connection, transaction

from ..utils.duplicates import SAME_HOUSE_METRES

try:
    import fcntl
except ImportError:
    # not POSIX: no copy is told apart as left, and none is removed
    fcntl = None
from . import Registry, RegistryError

#: The key a house is paired by: the text lower-cased, with no spaces, dots,
#: hyphens or quotes. As SQL, of the expression given.
NORMALIZED = "regexp_replace(lower(coalesce({}, '')), '[[:space:].\\-\"]+', '', 'g')"

#: And its number so, with its hyphens and slashes: 1-3 is no 13, nor 5/7 57.
NUMBER = "regexp_replace(lower(coalesce({}, '')), '[[:space:].\"]+', '', 'g')"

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


def number_key(sql):
    return NUMBER.format(sql)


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


#: Not a row another country's recalculation placed: a database may hold the
#: neighbours, and Poland's box takes in Görlitz and Frankfurt (Oder) across
#: the river. A row of a fresh import is in none yet. As the recalculation
#: scopes an address (ADDRESS_SCOPE).
NOT_ANOTHERS = "coalesce(nullif({a}.country[1][2], ''), {a}.country[2][2], '') IN ('', %s)"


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
    #: Where the two name two streets, the last word of the register's not
    #: in OSM's: a house of the street beside beyond it. See _pair.
    OTHER_STREET_METRES = 25
    #: OSM's rows of one house -- a building, the shop in it -- and the
    #: register's points that take one OSM house and are one house: one
    #: number on one street within this, as the recalculation merges them.
    HOUSE_METRES = SAME_HOUSE_METRES

    @classmethod
    def source(cls, path):
        return '/vsizip/{}/{}'.format(path, cls.layer)

    @classmethod
    def check(cls, path):
        """Its layer in the zip, with the fields read from it: as GUGiK names them."""
        try:
            import pyogrio
            import shapely
        except ImportError as exc:
            raise RegistryError('{} is read with pyogrio and Shapely, which the importers extra installs: '
                                'pip install django-osm-locations[importers]'.format(cls.attribution)) from exc
        if not hasattr(shapely, 'from_wkb'):
            # its points are read a batch at a time, with Shapely 2's arrays
            raise RegistryError('{} is read with Shapely 2, and {} is installed: '
                                'pip install "Shapely>=2"'.format(cls.attribution, shapely.__version__))
        try:
            info = pyogrio.read_info(cls.source(path), encoding='UTF-8')
        except Exception as exc:
            raise RegistryError('{} cannot be read from {}: {}'.format(cls.layer, path, exc)) from exc
        missing = [name for name in cls.FIELDS if name not in list(info['fields'])]
        if missing:
            raise RegistryError('{} in {} has no {}'.format(cls.layer, path, ', '.join(missing)))

    @classmethod
    def points(cls, path, say=print):
        """
        The register's points, a list of rows at a time, as registry_points
        holds them. A point with no position is left out, and counted.
        """
        import numpy
        import pyogrio
        import shapely

        unplaced = 0
        with cls._unpacked(path, say=say) as source:
            total = pyogrio.read_info(source, encoding='UTF-8')['features']
            for skip in range(0, total, cls.BATCH):
                meta, _, geometry, values = pyogrio.raw.read(
                    source, encoding='UTF-8', columns=list(cls.FIELDS),
                    skip_features=skip, max_features=cls.BATCH)
                index = {name: i for i, name in enumerate(meta['fields'])}
                columns = [values[index[name]] for name in cls.FIELDS]
                points = shapely.from_wkb(geometry)
                xs, ys = shapely.get_x(points), shapely.get_y(points)
                rows = []
                for i in range(len(geometry)):
                    if numpy.isnan(xs[i]) or numpy.isnan(ys[i]):
                        unplaced += 1
                        continue
                    rid, number, postcode, street, street_id, settlement, settlement_id = (
                        '' if column[i] is None else str(column[i]).strip() for column in columns)
                    rows.append((registry_id(rid), number, postcode if POSTCODE.match(postcode) else '',
                                 street, street_name(street), street_id, settlement, settlement_id,
                                 xs[i], ys[i]))
                yield rows
        if unplaced:
            say('  {} points with no position left out'.format(unplaced))

    #: What a copy unpacked beside the zip is called; each holds a lock file
    #: while it is read, so that one a step killed left is known.
    UNPACKED = '.{}-unpacked-'
    LOCK = '.lock'
    #: Room the disk keeps beside a copy, for the database and the rest.
    UNPACK_SPARE = 5 * 1024 ** 3

    @classmethod
    @contextmanager
    def _unpacked(cls, path, say=print):
        """
        Where its layer is read from: a copy unpacked beside the zip for the
        while, where unzip is installed. GUGiK packs it with Deflate64, which
        GDAL unpacks slowly, and again up to each batch: Poland's 8.6 million
        points took 35 to 60 s a batch of 500,000 from the zip, 5 to 6 s from
        a copy, which unzip writes in a minute (7.3 GB). Without unzip, room
        for the copy, or where it fails, the zip itself.
        """
        copy = cls._unpack(path, say)
        if copy is None:
            yield cls.source(path)
            return
        try:
            yield os.path.join(copy[0], cls.layer)
        finally:
            cls._remove_copy(*copy)

    @classmethod
    def _unpack(cls, path, say):
        """A copy of the layer beside the zip, and its lock held: ``(directory, lock)``; or None, and why said."""
        slower = ': {} is read from the zip, which takes longer'.format(cls.layer)
        unzip = shutil.which('unzip')
        if unzip is None:
            say('  unzip is not installed' + slower)
            return None
        here = os.path.dirname(os.path.abspath(path))
        stem = os.path.splitext(cls.layer)[0]
        try:
            with zipfile.ZipFile(path) as archive:
                size = sum(entry.file_size for entry in archive.infolist()
                           if os.path.splitext(entry.filename)[0] == stem)
            cls._remove_left_unpacked(here)
            free = shutil.disk_usage(here).free
        except (OSError, zipfile.BadZipFile) as exc:
            say('  {}{}'.format(exc, slower))
            return None
        if free < size + cls.UNPACK_SPARE:
            # unzip would fill the disk the database writes to before it failed
            say('  {:.1f} GB free beside it, and a copy takes {:.1f} GB and leaves {:.0f}{}'.format(
                free / 1024 ** 3, size / 1024 ** 3, cls.UNPACK_SPARE / 1024 ** 3, slower))
            return None
        directory = lock = None
        try:
            directory = tempfile.mkdtemp(prefix=cls.UNPACKED.format(cls.code.lower()), dir=here)
            lock = open(os.path.join(directory, cls.LOCK), 'w')
            if fcntl is not None:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    # a disk with no lock to be had (NFS without its lock
                    # service): the copy is read all the same, and one left
                    # told by its age
                    pass
            done = subprocess.run(
                [unzip, '-q', '-o', '-j', os.path.abspath(path), stem + '.*', '-d', directory],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if done.returncode == 0 and os.path.exists(os.path.join(directory, cls.layer)):
                return directory, lock
            # a disk filled meanwhile, an unzip too old for Deflate64
            why = (' '.join(done.stderr.decode('utf-8', 'replace').split())[-200:]
                   or 'exit {}'.format(done.returncode))
        except OSError as exc:
            why = str(exc)
        except BaseException:
            # stopped as it unpacks: nothing of it left behind
            cls._remove_copy(directory, lock)
            raise
        cls._remove_copy(directory, lock)
        say('  unzip could not unpack it ({}){}'.format(why, slower))
        return None

    @staticmethod
    def _remove_copy(directory, lock):
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        if lock is not None:
            lock.close()

    @classmethod
    def _remove_left_unpacked(cls, directory):
        """
        The copies no step reads, of a step killed: 7.3 GB each. One is read
        while its lock is held; one without a lock, or on a disk with none to
        be had, an hour on: it is being made, or was left before its lock was
        taken, and a step reads its copy for minutes.
        """
        if fcntl is None:
            return
        prefix = cls.UNPACKED.format(cls.code.lower())
        for name in os.listdir(directory):
            copy = os.path.join(directory, name)
            if not (name.startswith(prefix) and os.path.isdir(copy)):
                continue
            try:
                # for writing, as NFS takes an exclusive lock only of a file so
                # open, and not made where there is none
                with open(os.path.join(copy, cls.LOCK), 'r+') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    shutil.rmtree(copy, ignore_errors=True)
            except BlockingIOError:
                # being read
                pass
            except OSError:
                # no lock, or none to be had on this disk: by its age
                try:
                    if time.time() - os.path.getmtime(copy) > 3600:
                        shutil.rmtree(copy, ignore_errors=True)
                except OSError:
                    pass

    @classmethod
    def add_addresses(cls, importer, say=print, points=None):
        """
        Add the register's houses OSM has not, and its postcode to OSM's that
        has none. ``points`` stands for the file, as points() reads it.
        """
        start = datetime.now()
        say('Adding the addresses of {} {} ...'.format(cls.attribution, start))
        if points is None:
            points = cls.points(cls.ensure(say=say), say=say)
        with transaction.atomic(), connection.cursor() as cursor:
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
            country = getattr(getattr(importer, 'country', None), 'slug', None)
            cls._pair(cursor, importer.country_border, country)
            cursor.execute("SELECT count(*) FROM registry_pairs")
            paired = cursor.fetchone()[0]
            cursor.execute("SELECT count(*) FROM registry_near")
            near = cursor.fetchone()[0]
            say('  {} OSM addresses of the same town, street and number, '
                '{} of the same number nearby'.format(paired, near))
            cursor.execute("CREATE TEMP TABLE registry_names "
                           "(settlement_id text, street_id text, name text) ON COMMIT DROP")
            cursor.execute(cls.LEARNED)
            by_houses = cls._name(cursor, learned_names(
                # a house of the number nearby may be the corner's of the street
                # beside: its name only where it is one street's with the register's
                [row[:5] for row in cursor.fetchall() if (compatible if row[5] else same_street)(row[2], row[3])],
                check=lambda *names: True))
            # a street none of whose houses OSM has, by the OSM street they are on
            cursor.execute(cls.BESIDE.format(theirs='' if country is None else
                                             ' AND ' + NOT_ANOTHERS.format(a='s')),
                           [] if country is None else [country])
            beside = cls._name(cursor, learned_names(cursor.fetchall(), check=same_street))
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
            cursor.execute("DROP TABLE " + ', '.join(cls.TABLES))
        cls._let_go_of_buffers(buffers)
        end = datetime.now()
        say('Addresses of {} added: {}, took: {}\n'.format(cls.attribution, end, end - start))
        return added

    #: What it is worked out in, for the transaction alone.
    TABLES = ('registry_houses', 'osm_houses', 'registry_pairs', 'osm_paired', 'registry_near', 'registry_names',
              'registry_added', 'registry_gone')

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
        cursor.execute("""
            CREATE TEMP TABLE registry_houses ON COMMIT DROP AS
            SELECT row_number() OVER () AS id, r.*,
                   -- by its street as OSM would begin it: Floriańska, not ul. Floriańska
                   CASE WHEN r.named <> ''
                        THEN {settlement} || '|' || {street} || '|' || {number}
                        -- without a street: begun so that no street's key of a house
                        -- without its town is the same, Zawada 5 of a town and of a village
                        ELSE '#' || {settlement} || '|' || {number} END AS k,
                   {number} AS n,
                   -- the word its street's name ends with, as compatible() reads it
                   lower(coalesce(substring(r.named from '([[:alnum:]]+)[^[:alnum:]]*$'), '')) AS last,
                   ST_SetSRID(ST_MakePoint(r.x, r.y), {srid}) AS g
            FROM registry_points r
        """.format(settlement=normalized('r.settlement'), street=normalized('r.named'),
                   number=number_key('r.number'), srid=cls.srid))
        cursor.execute("DROP TABLE registry_points")
        cursor.execute("CREATE INDEX ON registry_houses (k)")
        cursor.execute("CREATE INDEX ON registry_houses USING gist (g)")
        cursor.execute("ANALYZE registry_houses")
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
                        THEN {settlement} || '|' || {street} || '|' || {number}
                        -- without a street its name is the place and the number
                        ELSE '#' || {hung_on} || '|' || {number} END AS k,
                   {number} AS n,
                   regexp_split_to_array(lower(a.street_name), '[^[:alnum:]]+') AS words,
                   a.street_name <> '' AS named,
                   ST_Transform(a.center, {srid}) AS g
            FROM "locations_address" a
            WHERE NOT a.is_merged AND a.registry_id = '' AND a.center IS NOT NULL{within}
        """.format(settlement=normalized('a.settlement_name'), street=normalized('a.street_name'),
                   number=number_key('a.house_number'), srid=cls.srid,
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
                        FROM registry_houses p
                        JOIN osm_houses o ON o.k = p.k AND ST_DWithin(p.g, o.g, {metres})
                        ORDER BY p.id, ST_Distance(p.g, o.g), o.id
                    ) c
                ) c
                WHERE d <= nearest + {house}
            """.format(metres=cls.PAIR_METRES, house=cls.HOUSE_METRES))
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
        # OTHER_STREET_METRES: of the 17,102 pairs of two names in December
        # 2026, 87% were within 10 m, many a street renamed (Wiązowa,
        # Grabowa); of 40 of the 672 beyond 25 m, 27 were the house beside
        # (Sportowa 1, Chłodna 1), 9 a square's corner, 4 a name spelled
        # otherwise (Tysiąclecia PP, Tysiąclecia Państwa Polskiego)
        cursor.execute("""
            CREATE TEMP TABLE registry_near ON COMMIT DROP AS
            SELECT DISTINCT ON (o.id) p.id AS pid, o.id AS oid
            FROM registry_houses p
            CROSS JOIN LATERAL (
                SELECT o.id, o.g <-> p.g AS d, p.last <> '' AND p.last = ANY(o.words) AS alike
                FROM osm_houses o
                WHERE ST_DWithin(o.g, p.g, {metres}) AND o.n = p.n
                  AND NOT EXISTS (SELECT 1 FROM osm_paired x WHERE x.id = o.id)
                  AND (p.last = '' OR NOT o.named OR p.last = ANY(o.words) OR ST_DWithin(o.g, p.g, {other}))
                ORDER BY p.last <> '' AND p.last = ANY(o.words) DESC, o.g <-> p.g, o.id LIMIT 1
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
          ON s.lines && ST_Expand(w.at, 0.002)
         AND ST_DWithin(s.lines::geography, w.at::geography, {metres})
        WHERE p.street_id <> '' AND s.name <> '' AND NOT s.is_merged{{theirs}}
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
