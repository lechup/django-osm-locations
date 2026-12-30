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
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime

try:
    import fcntl
except ImportError:
    # not POSIX: no copy is told apart as left, and none is removed
    fcntl = None
from . import RegistryError
from .points import PointRegister, learned_names as _learned_names, normalized, number_key  # noqa: F401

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


def street_name(name):
    """PRG's name of a street as OSM would begin it: "ulica Enklawa" is Enklawa, "al. Róż" Aleja Róż."""
    name = ' '.join((name or '').split())
    first, _, rest = name.partition(' ')
    spelled = PREFIXES.get(first.lower())
    if spelled is None or not rest:
        return name
    return '{} {}'.format(spelled, rest).strip()


def compatible(registry_name, osm_name):
    """Whether OSM's name can be PRG's street's (PointRegister.compatible)."""
    return Prg.compatible(registry_name, osm_name)


def same_street(registry_name, osm_name):
    """Whether the two names are one street's (PointRegister.same_street)."""
    return Prg.same_street(registry_name, osm_name)


def learned_names(rows, check=compatible):
    """PointRegister's learned_names, by PRG's names."""
    return _learned_names(rows, check)


def registry_id(value):
    found = LOCAL_ID.match(value or '')
    return 'PRG:' + (found.group(1) if found else value or '')[:60]


class Prg(PointRegister):
    code = 'PRG'
    attribution = 'PRG, GUGiK'
    title = 'PRG, punkty adresowe (address points of the Państwowy Rejestr Granic)'
    credit = 'PRG, GUGiK'
    licence = ('free of charge and of any licence, for any use (Prawo geodezyjne i kartograficzne, '
               'art. 40a ust. 2 pkt 1 lit. a, art. 40c ust. 5)')
    url = 'https://opendata.geoportal.gov.pl/prg/adresy/PunktyAdresowe/POLSKA.zip'
    file_name = 'prg-punkty-adresowe-polska.zip'
    layer = 'PRG_PunktyAdresowe_POLSKA.shp'
    #: PL-1992, in metres
    srid = 2180
    FIELDS = ('ID_IIP', 'NUMER_PORZ', 'KOD_POCZT', 'NAZWA_ULC', 'ID_ULIC', 'NAZWA_MSC', 'ID_SIMC')
    #: Points read from the file at a time.
    BATCH = 500_000

    @classmethod
    def street_name(cls, name):
        return street_name(name)

    @classmethod
    def data_date(cls, path):
        """The newest of its files in the zip: the day GUGiK made it."""
        with zipfile.ZipFile(path) as archive:
            return datetime(*max(entry.date_time for entry in archive.infolist())).date()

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
