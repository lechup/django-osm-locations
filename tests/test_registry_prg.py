"""
Poland's register of addresses (PRG) beside OSM's: what is paired, named, added.
"""
import os
import shutil
import zipfile

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon

from django_osm_locations.registries.prg import (
    Prg, compatible, learned_names, registry_id, same_street, street_name,
)
from django_osm_locations.utils.duplicates import keeper, merged_center, merged_postcode


class TestItsStreetsNames:
    @pytest.mark.parametrize('typed,named', [
        ('ulica Enklawa', 'Enklawa'), ('ul. Aliny Bolechowskiej', 'Aliny Bolechowskiej'),
        ('al. Róż', 'Aleja Róż'), ('aleja Jana Pawła II', 'Aleja Jana Pawła II'),
        ('pl. Wolności', 'Plac Wolności'), ('os. Kalinowe', 'Osiedle Kalinowe'),
        ('Floriańska', 'Floriańska'), ('Rynek', 'Rynek'), ('gen. Józefa Bema', 'gen. Józefa Bema'),
        ('  ulica   Enklawa ', 'Enklawa'), ('ulica', 'ulica'), ('', ''),
    ])
    def test_begin_as_osm_begins_them(self, typed, named):
        assert street_name(typed) == named

    @pytest.mark.parametrize('registry,osm', [
        ('Kościuszki', 'Tadeusza Kościuszki'), ('gen. Józefa Bema', 'Generała Józefa Bema'),
        ('ul. Floriańska', 'Floriańska'), ('Marii Curie-Skłodowskiej', 'Marii Skłodowskiej-Curie'),
        ('Jana Sobieskiego', 'Jana III Sobieskiego'), ('3-go Maja', '3 Maja'),
    ])
    def test_osms_can_be_its_own(self, registry, osm):
        assert compatible(registry, osm)

    @pytest.mark.parametrize('registry,osm', [('Polna', 'Leśna'), ('', 'Leśna'), ('Polna', '')])
    def test_but_not_the_corner_houses_other_street(self, registry, osm):
        assert not compatible(registry, osm)

    def test_learned_as_the_most_of_its_houses_name_it(self):
        assert learned_names([
            ('0950463', '05727', 'Kościuszki', 'Kościuszki', 3),
            ('0950463', '05727', 'Kościuszki', 'Tadeusza Kościuszki', 40),
            ('0950463', '05727', 'Kościuszki', 'Leśna', 90),
        ]) == {('0950463', '05727'): 'Tadeusza Kościuszki'}

    @pytest.mark.parametrize('registry,osm,same', [
        ('gen. Józefa Bema', 'Generała Józefa Bema', True), ('Kościuszki', 'Tadeusza Kościuszki', True),
        ('al. Róż', 'Aleja Róż', True), ('Polna', 'Polna Boczna', False), ('Polna', 'Leśna', False),
    ])
    def test_a_street_beside_by_its_name_both_ways(self, registry, osm, same):
        assert same_street(registry, osm) is same

    def test_and_by_its_name_on_a_tie(self):
        assert learned_names([
            ('1', '2', 'Bema', 'Józefa Bema', 4), ('1', '2', 'Bema', 'Generała Józefa Bema', 4),
        ]) == {('1', '2'): 'Generała Józefa Bema'}


class TestItsIds:
    def test_without_the_version(self):
        assert registry_id('PL.PZGIK.200_d7329c9b-5d6f-441c-8c97-8506b5073aa0_2016-03-09T10:38:51+01:00') \
            == 'PRG:d7329c9b-5d6f-441c-8c97-8506b5073aa0'

    def test_or_whole_where_it_has_none(self):
        assert registry_id('abc') == 'PRG:abc'


class TestTheTagsItWouldHave:
    def test_a_house_on_a_street_of_its_town(self):
        assert Prg.tags('7', '30-105', 'Tadeusza Kościuszki', 'Kraków') == {
            'addr:housenumber': '7', 'addr:postcode': '30-105',
            'addr:street': 'Tadeusza Kościuszki', 'addr:city': 'Kraków'}

    def test_a_house_of_a_village_without_streets(self):
        assert Prg.tags('14', '', '', 'Zabierzów') == {
            'addr:housenumber': '14', 'addr:postcode': '', 'addr:place': 'Zabierzów'}


class TestOsmsHouseStands:
    def test_for_a_registers_of_the_same_house(self):
        assert keeper([False, False], registered=[True, False]) == 1

    def test_an_outline_before_anything(self):
        assert keeper([False, True, False], registered=[False, False, True]) == 1

    def test_and_as_before_without_a_register(self):
        assert keeper([False, False]) == 0

    def test_where_osm_puts_it(self):
        assert merged_center([(0, 0), (2, 2)], [False, False], [True, False]) == (2, 2)

    def test_with_its_postcode(self):
        assert merged_postcode(['30-999', '30-999', '30-105'], [True, True, False]) == '30-105'

    def test_or_the_registers_where_it_has_none(self):
        assert merged_postcode(['30-999', ''], [True, False]) == '30-999'

    def test_in_the_recalculation(self):
        from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
            Command as Denorm,
        )
        rows = [(1, 'kosciuszki-krakow-7', '', 19.94, 50.06, False, '30-999', True, 'PRG'),
                (2, 'kosciuszki-krakow-7', '', 19.9401, 50.06, False, '30-105', False, '')]
        assert Denorm.resolve_repeated_houses(rows) == ([(2, 19.9401, 50.06, '30-105', '')], [(1, 2)])

    def test_and_the_register_it_is_from_goes_with_it(self):
        """OSM's row stands for the house, with the postcode its register's row had."""
        from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
            Command as Denorm,
        )
        rows = [(1, 'kosciuszki-krakow-7', '', 19.94, 50.06, False, '30-999', True, 'PRG'),
                (2, 'kosciuszki-krakow-7', '', 19.9401, 50.06, False, '', False, '')]
        assert Denorm.resolve_repeated_houses(rows)[0] == [(2, 19.9401, 50.06, '30-999', 'PRG')]

    def test_and_osms_own_before_one_a_register_gave_osms_row(self):
        from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
            Command as Denorm,
        )
        rows = [(1, 'kosciuszki-krakow-7', '', 19.94, 50.06, False, '30-999', False, 'PRG'),
                (2, 'kosciuszki-krakow-7', '', 19.9401, 50.06, False, '30-105', False, '')]
        (kept,), _ = Denorm.resolve_repeated_houses(rows)
        assert (kept[0], kept[3], kept[4]) == (1, '30-105', '')


def write_register(directory, points):
    """A zip as GUGiK publishes it, of ``points``: ``(fields..., x, y)`` in PL-1992."""
    import numpy
    import pyogrio.raw
    import shapely

    shp = os.path.join(directory, Prg.layer)
    geometry = numpy.array([shapely.to_wkb(shapely.Point(p[-2], p[-1])) for p in points], dtype=object)
    fields = list(Prg.FIELDS)
    data = [numpy.array([p[i] for p in points], dtype=object) for i in range(len(fields))]
    pyogrio.raw.write(shp, geometry, data, fields, driver='ESRI Shapefile', geometry_type='Point',
                      crs='EPSG:2180', encoding='UTF-8')
    path = os.path.join(directory, 'register.zip')
    base = shp[:-len('.shp')]
    with zipfile.ZipFile(path, 'w') as archive:
        for ending in ('.shp', '.shx', '.dbf', '.prj', '.cpg'):
            if os.path.exists(base + ending):
                archive.write(base + ending, os.path.basename(base + ending))
    return path


class TestItsFile:
    def test_read_a_batch_at_a_time(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Prg, 'BATCH', 2)
        path = write_register(str(tmp_path), [
            ('PL.PZGIK.200_aaa_2016', '14', '31-019', 'ul. Floriańska', '05112', 'Kraków', '0950463', 566000.5, 244000.25),
            ('PL.PZGIK.200_bbb_2016', '12', '3-091', None, None, 'Zabierzów', '0089001', 560000.0, 250000.0),
            ('PL.PZGIK.200_ccc_2016', '7', None, 'Kościuszki', '05727', 'Kraków', '0950463', 566100.0, 244100.0),
        ])
        batches = list(Prg.points(path))
        assert [len(batch) for batch in batches] == [2, 1]
        assert batches[0][0] == ('PRG:aaa', '14', '31-019', 'ul. Floriańska', 'Floriańska', '05112',
                                 'Kraków', '0950463', 566000.5, 244000.25)
        # a postcode Poland does not write, and no street
        assert batches[0][1][2:6] == ('', '', '', '')


THREE = [
    ('PL.PZGIK.200_aaa_2016', '14', '31-019', 'ul. Floriańska', '05112', 'Kraków', '0950463', 566000.5, 244000.25),
    ('PL.PZGIK.200_bbb_2016', '12', '3-091', None, None, 'Zabierzów', '0089001', 560000.0, 250000.0),
    ('PL.PZGIK.200_ccc_2016', '7', None, 'Kościuszki', '05727', 'Kraków', '0950463', 566100.0, 244100.0),
]


def unpacked_beside(directory):
    return sorted(name for name in os.listdir(directory) if name.startswith('.prg-unpacked-'))


@pytest.fixture
def room(monkeypatch):
    """A disk with room for a copy, whatever the one of the tests has."""
    usage = shutil.disk_usage('.')
    monkeypatch.setattr(shutil, 'disk_usage', lambda where: usage._replace(free=Prg.UNPACK_SPARE * 10))


@pytest.mark.usefixtures('room')
class TestItsFileUnpacked:
    """
    GUGiK packs it with Deflate64, which GDAL unpacks slowly, and again up to
    each batch: Poland's points took 35 to 60 s a batch from the zip, 5 to 6 s
    from a copy unzip had unpacked.
    """

    @staticmethod
    def sources(monkeypatch, directory):
        """What each batch is read from, and the copies beside the zip as it is read."""
        import pyogrio.raw

        read, seen = pyogrio.raw.read, []

        def spy(source, **kwargs):
            seen.append((source, unpacked_beside(directory)))
            return read(source, **kwargs)

        monkeypatch.setattr(pyogrio.raw, 'read', spy)
        return seen

    @pytest.mark.skipif(shutil.which('unzip') is None, reason='unzip is not installed')
    def test_read_from_a_copy_beside_the_zip_and_gone_after(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Prg, 'BATCH', 2)
        path = write_register(str(tmp_path), THREE)
        seen = self.sources(monkeypatch, str(tmp_path))
        batches = list(Prg.points(path))
        assert [len(batch) for batch in batches] == [2, 1]
        assert batches[0][0][0] == 'PRG:aaa'
        (copy,) = seen[0][1]
        assert [source for source, _ in seen] == [os.path.join(str(tmp_path), copy, Prg.layer)] * 2
        assert unpacked_beside(str(tmp_path)) == []

    def test_without_unzip_from_the_zip(self, tmp_path, monkeypatch):
        path = write_register(str(tmp_path), THREE)
        seen = self.sources(monkeypatch, str(tmp_path))
        monkeypatch.setattr(shutil, 'which', lambda name: None)
        said = []
        assert sum(len(batch) for batch in Prg.points(path, say=said.append)) == 3
        assert [source for source, _ in seen] == [Prg.source(path)]
        assert 'unzip is not installed' in said[0]

    @staticmethod
    def from_the_zip(path, said):
        return sum(len(batch) for batch in Prg.points(path, say=said.append)) == 3

    def test_an_unzip_that_fails_from_the_zip_and_its_copy_gone_first(self, tmp_path, monkeypatch):
        import subprocess

        path = write_register(str(tmp_path), THREE)
        seen = self.sources(monkeypatch, str(tmp_path))
        monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/unzip')
        monkeypatch.setattr(subprocess, 'run', lambda args, **kwargs: subprocess.CompletedProcess(
            args, 9, b'', b'unsupported compression method 9 \xff'))
        said = []
        assert self.from_the_zip(path, said)
        assert seen == [(Prg.source(path), [])]
        assert 'unsupported compression method 9' in said[0]

    def test_nor_where_it_cannot_run(self, tmp_path, monkeypatch):
        import subprocess

        def cannot(args, **kwargs):
            raise PermissionError(13, 'Permission denied', args[0])

        path = write_register(str(tmp_path), THREE)
        monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/unzip')
        monkeypatch.setattr(subprocess, 'run', cannot)
        said = []
        assert self.from_the_zip(path, said)
        assert 'Permission denied' in said[0] and unpacked_beside(str(tmp_path)) == []

    def test_nor_where_no_directory_can_be_made_beside_it(self, tmp_path, monkeypatch):
        """A data directory mounted read-only, the register in it already."""
        import tempfile

        def cannot(**kwargs):
            raise OSError(30, 'Read-only file system')

        path = write_register(str(tmp_path), THREE)
        monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/unzip')
        monkeypatch.setattr(tempfile, 'mkdtemp', cannot)
        said = []
        assert self.from_the_zip(path, said)
        assert 'Read-only file system' in said[0]

    @pytest.mark.skipif(shutil.which('unzip') is None, reason='unzip is not installed')
    def test_a_copy_on_a_disk_with_no_lock_to_be_had(self, tmp_path, monkeypatch):
        """NFS without its lock service: the copy all the same, and nothing of unzip said."""
        import errno

        from django_osm_locations.registries import prg

        def refused(*args):
            raise OSError(errno.ENOLCK, 'No locks available')

        path = write_register(str(tmp_path), THREE)
        seen = self.sources(monkeypatch, str(tmp_path))
        monkeypatch.setattr(prg.fcntl, 'flock', refused)
        said = []
        assert sum(len(batch) for batch in Prg.points(path, say=said.append)) == 3
        (copy,) = seen[0][1]
        assert seen[0][0] == os.path.join(str(tmp_path), copy, Prg.layer)
        assert said == [] and unpacked_beside(str(tmp_path)) == []

    def test_stopped_as_it_unpacks_leaves_nothing(self, tmp_path, monkeypatch):
        import subprocess

        def stopped(args, **kwargs):
            raise KeyboardInterrupt

        path = write_register(str(tmp_path), THREE)
        monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/unzip')
        monkeypatch.setattr(subprocess, 'run', stopped)
        with pytest.raises(KeyboardInterrupt):
            list(Prg.points(path))
        assert unpacked_beside(str(tmp_path)) == []

    def test_nor_where_the_disk_has_no_room_for_it(self, tmp_path, monkeypatch):
        """unzip would fill the disk the database writes to before it failed."""
        import subprocess

        path = write_register(str(tmp_path), THREE)
        monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/unzip')
        usage = shutil.disk_usage(str(tmp_path))
        monkeypatch.setattr(shutil, 'disk_usage', lambda where: usage._replace(free=Prg.UNPACK_SPARE))
        monkeypatch.setattr(subprocess, 'run', lambda *a, **k: pytest.fail('unzip run'))
        said = []
        assert self.from_the_zip(path, said)
        assert 'GB free beside it' in said[0] and unpacked_beside(str(tmp_path)) == []


@pytest.mark.usefixtures('room')
class TestACopyLeftBeside:
    """A copy is read with its lock held; one a step killed holds none."""

    @staticmethod
    def copy(directory, name, lock=True):
        os.makedirs(os.path.join(directory, name))
        if lock:
            open(os.path.join(directory, name, Prg.LOCK), 'w').close()
        return name

    def test_one_no_step_reads_is_removed(self, tmp_path):
        self.copy(str(tmp_path), '.prg-unpacked-a')
        Prg._remove_left_unpacked(str(tmp_path))
        assert os.listdir(tmp_path) == []

    def test_one_being_read_is_kept(self, tmp_path):
        import fcntl

        name = self.copy(str(tmp_path), '.prg-unpacked-a')
        with open(os.path.join(str(tmp_path), name, Prg.LOCK)) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            Prg._remove_left_unpacked(str(tmp_path))
        assert os.listdir(tmp_path) == [name]

    def test_one_without_a_lock_an_hour_on(self, tmp_path):
        import time

        new = self.copy(str(tmp_path), '.prg-unpacked-new', lock=False)
        old = self.copy(str(tmp_path), '.prg-unpacked-old', lock=False)
        hours_ago = time.time() - 7200
        os.utime(os.path.join(str(tmp_path), old), (hours_ago, hours_ago))
        Prg._remove_left_unpacked(str(tmp_path))
        assert os.listdir(tmp_path) == [new]

    def test_on_a_disk_with_no_lock_to_be_had_by_its_age(self, tmp_path, monkeypatch):
        """NFS, where a lock is refused rather than held: one an hour on."""
        import errno
        import time

        from django_osm_locations.registries import prg

        def refused(*args):
            raise OSError(errno.EBADF, 'Bad file descriptor')

        new = self.copy(str(tmp_path), '.prg-unpacked-new')
        old = self.copy(str(tmp_path), '.prg-unpacked-old')
        hours_ago = time.time() - 7200
        os.utime(os.path.join(str(tmp_path), old), (hours_ago, hours_ago))
        monkeypatch.setattr(prg.fcntl, 'flock', refused)
        Prg._remove_left_unpacked(str(tmp_path))
        assert os.listdir(tmp_path) == [new]

    def test_and_nothing_else(self, tmp_path):
        self.copy(str(tmp_path), 'kept')
        (tmp_path / '.prg-unpacked-file').write_text('')
        Prg._remove_left_unpacked(str(tmp_path))
        assert sorted(os.listdir(tmp_path)) == ['.prg-unpacked-file', 'kept']

    @pytest.mark.skipif(shutil.which('unzip') is None, reason='unzip is not installed')
    def test_a_copy_being_read_holds_its_lock(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Prg, 'BATCH', 2)
        path = write_register(str(tmp_path), THREE)
        batches = Prg.points(path)
        next(batches)
        # another step beside it, as it reads
        Prg._remove_left_unpacked(str(tmp_path))
        assert len(unpacked_beside(str(tmp_path))) == 1
        assert [len(batch) for batch in batches] == [1]
        assert unpacked_beside(str(tmp_path)) == []


class TestItsBuffersLetGo:
    """A session keeps the temporary tables' buffers it took until it ends."""

    @staticmethod
    def closed(monkeypatch, inside, taken, autocommit=True):
        import types

        from django_osm_locations.registries import points

        closed = []
        monkeypatch.setattr(points, 'connection', types.SimpleNamespace(
            in_atomic_block=inside, get_autocommit=lambda: autocommit, close=lambda: closed.append(True)))
        Prg._let_go_of_buffers(taken)
        return closed

    def test_the_session_is_closed_after(self, monkeypatch):
        assert self.closed(monkeypatch, inside=False, taken=True) == [True]

    @pytest.mark.parametrize('taken,inside', [(False, False), (True, True)])
    def test_not_where_none_were_taken_or_inside_its_callers_transaction(self, monkeypatch, taken, inside):
        assert self.closed(monkeypatch, inside=inside, taken=taken) == []

    def test_nor_where_its_caller_commits_it(self, monkeypatch):
        """With autocommit off a transaction is open outside every atomic block."""
        assert self.closed(monkeypatch, inside=False, taken=True, autocommit=False) == []


def in_metres(lon, lat):
    point = Point(lon, lat, srid=4326)
    point.transform(2180)
    return point.x, point.y


#: Kraków's market square, and a village west of it.
KRAKOW, ZABIERZOW = (19.9373, 50.0617), (19.7930, 50.1150)


def east(origin, metres):
    return origin[0] + metres / 71500.0, origin[1]


@pytest.fixture
def importer(country):
    from django_osm_locations.management.commands.importers.poland import PolandImporter

    importer = PolandImporter('polska', None, show_progress=False)
    border = MultiPolygon(Polygon(((19, 49.5), (21, 49.5), (21, 51), (19, 51), (19, 49.5))))
    importer.country_border, importer.country_boundary = border, border.prepared
    return importer


def osm(name, number, at, street='', settlement='Kraków', postcode=''):
    from django_osm_locations.models import Address

    return Address.objects.create(
        name='{} {}'.format(street or settlement, number), house_number=number, street_name=street,
        settlement_name=settlement, postcode=postcode, center=Point(*at, srid=4326),
        node_osm_id=abs(hash((name, number))) % 10 ** 9)


def point(local_id, number, at, street='', street_id='', settlement='Kraków', settlement_id='0950463',
          postcode=''):
    x, y = in_metres(*at)
    return (registry_id('PL.PZGIK.200_{}_2016'.format(local_id)), number, postcode, street,
            street_name(street), street_id, settlement, settlement_id, x, y)


@pytest.fixture
def world(importer):
    from django.contrib.gis.geos import LineString, MultiLineString
    from django_osm_locations.models import Street

    # streets OSM has with none of their houses
    for name, start, end in (('Generała Józefa Bema', 2900, 3100), ('Polna Boczna', 1550, 1700)):
        Street.objects.create(name=name, lines=MultiLineString(LineString(
            (east(KRAKOW, start)[0], KRAKOW[1] + 0.0003), (east(KRAKOW, end)[0], KRAKOW[1] + 0.0003))))
    houses = {
        'florianska 14': osm('a1', '14', KRAKOW, 'Floriańska'),
        'kosciuszki 5': osm('a2', '5', east(KRAKOW, 500), 'Tadeusza Kościuszki', postcode='30-105'),
        'kosciuszki 9': osm('a5', '9', east(KRAKOW, 560), 'Tadeusza Kościuszki'),
        'lesna 5': osm('a3', '5', east(KRAKOW, 1500), 'Leśna'),
        'zabierzow 12': osm('a4', '12', ZABIERZOW, settlement='Zabierzów'),
    }
    points = [
        # OSM's houses: by town, street and number, or by the number nearby
        point('r1', '14', east(KRAKOW, 3), 'ul. Floriańska', '05112', postcode='31-019'),
        point('r2', '5', east(KRAKOW, 510), 'Kościuszki', '05727', postcode='30-999'),
        point('r11', '9', east(KRAKOW, 565), 'Kościuszki', '05727', postcode='30-106'),
        point('r4', '5', east(KRAKOW, 1510), 'Polna', '16034', postcode='30-200'),
        point('r7', '12', east(ZABIERZOW, 4), settlement='Zabierzów', settlement_id='0089001',
              postcode='32-080'),
        # what OSM has not
        point('r3', '7', east(KRAKOW, 540), 'Kościuszki', '05727', postcode='30-105'),
        point('r5', '9', east(KRAKOW, 1600), 'Polna', '16034'),
        point('r6', '1', east(KRAKOW, 2000), 'ulica Enklawa', '40001'),
        point('r8', '14', east(ZABIERZOW, 200), settlement='Zabierzów', settlement_id='0089001'),
        point('r9', '3', east(KRAKOW, 2500), 'al. Róż', '50001'),
        point('r12', '3', east(KRAKOW, 3000), 'gen. Józefa Bema', '70001'),
        point('r13', '5', east(KRAKOW, 3050), 'gen. Józefa Bema', '70001'),
        # abroad, by the border OSM draws
        point('r10', '1', (22.5, 50.0), 'Graniczna', '60001'),
    ]
    added = Prg.add_addresses(importer, say=lambda *a: None, points=[points])
    return houses, added, points


ADDED = ['PRG:r12', 'PRG:r13', 'PRG:r3', 'PRG:r5', 'PRG:r6', 'PRG:r8', 'PRG:r9']


def by_osm(houses, key):
    from django_osm_locations.models import Address
    return Address.objects.get(pk=houses[key].pk)


def registered():
    from django_osm_locations.models import Address
    return {a.registry_id: a for a in Address.objects.exclude(registry_id='')}


@pytest.mark.django_db
class TestTheImport:
    def test_adds_what_osm_has_not(self, world):
        _, added, _ = world
        assert added == 7
        assert sorted(registered()) == ADDED

    def test_on_the_street_as_osm_names_it(self, world):
        house = registered()['PRG:r3']
        assert (house.name, house.street_name, house.settlement_name, house.postcode) == (
            'Tadeusza Kościuszki 7', 'Tadeusza Kościuszki', 'Kraków', '30-105')

    def test_or_as_it_names_it_without_ulica(self, world):
        assert registered()['PRG:r6'].street_name == 'Enklawa'
        assert registered()['PRG:r9'].street_name == 'Aleja Róż'

    def test_not_by_the_corner_houses_other_street(self, world):
        """nor by the street beside, Polna Boczna, 33 m off"""
        assert registered()['PRG:r5'].street_name == 'Polna'

    def test_or_by_the_osm_street_it_is_on_where_osm_has_none_of_its_houses(self, world):
        assert {registered()[key].street_name for key in ('PRG:r12', 'PRG:r13')} == {'Generała Józefa Bema'}

    def test_a_village_house_by_its_village(self, world):
        house = registered()['PRG:r8']
        assert (house.name, house.street_name, house.settlement_name) == ('Zabierzów 14', '', 'Zabierzów')

    def test_where_it_is_and_sorted_as_a_house(self, world):
        house = registered()['PRG:r6']
        assert house.center.x == pytest.approx(east(KRAKOW, 2000)[0], abs=1e-6)
        assert house.center.y == pytest.approx(KRAKOW[1], abs=1e-6)
        assert house.house_number_sort == 1 and house.node_osm_id is None

    def test_gives_its_postcode_to_osms_house_without_one(self, world):
        houses, _, _ = world
        assert by_osm(houses, 'florianska 14').postcode == '31-019'
        assert by_osm(houses, 'zabierzow 12').postcode == '32-080'

    def test_and_to_one_nearby_on_the_street_osm_names_as_its_own(self, world):
        houses, _, _ = world
        assert by_osm(houses, 'kosciuszki 9').postcode == '30-106'

    def test_not_to_the_corner_houses_other_street(self, world):
        houses, _, _ = world
        assert by_osm(houses, 'lesna 5').postcode == ''

    def test_nor_in_place_of_osms(self, world):
        houses, _, _ = world
        assert by_osm(houses, 'kosciuszki 5').postcode == '30-105'

    def test_again_rewrites_what_it_added_in_place(self, world, importer):
        """Its own keep what the recalculation derived of them, as OSM's do."""
        from django_osm_locations.models import Address

        _, _, points = world
        before = {key: a.pk for key, a in registered().items()}
        Address.objects.filter(registry_id='PRG:r3').update(place=[['Kraków', 'krakow']])
        assert Prg.add_addresses(importer, say=lambda *a: None, points=[points]) == 7
        assert {key: a.pk for key, a in registered().items()} == before
        assert registered()['PRG:r3'].place == [['Kraków', 'krakow']]

    def test_a_step_that_fails_lets_go_of_its_file_as_it_stops(self, world, importer):
        """Its copy of 7.3 GB goes then, not when the traceback lets go of it."""
        import psycopg2

        stopped = []

        def points():
            try:
                yield [('PRG:bad',)]
            finally:
                stopped.append(True)

        reading = points()
        with pytest.raises(psycopg2.DataError):
            Prg.add_addresses(importer, say=lambda *a: None, points=reading)
        assert stopped == [True]

    def test_again_in_a_session_that_has_had_temporary_tables(self, world, importer):
        """Its temporary tables' gigabyte only before a session's first one."""
        from django.db import connection

        _, _, points = world
        with connection.cursor() as cursor:
            cursor.execute("CREATE TEMP TABLE before_it (id int) ON COMMIT DROP")
        assert Prg.add_addresses(importer, say=lambda *a: None, points=[points]) == 7

    def test_its_joins_by_the_key_without_nested_loops(self, world, importer):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        _, _, points = world
        with CaptureQueriesContext(connection) as queries:
            Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        sql = [' '.join(q['sql'].split()) for q in queries]
        for table in ('registry_pairs', 'osm_paired'):
            at = next(i for i, q in enumerate(sql) if q.startswith('CREATE TEMP TABLE {} '.format(table)))
            assert sql[at - 1] == "SELECT set_config('enable_nestloop', 'off', true)"
            assert sql[at + 1].startswith("SELECT set_config('enable_nestloop', ")

    @pytest.mark.parametrize('setting', ['on', 'off'])
    def test_and_the_planner_as_it_was_after(self, world, importer, setting):
        from django.db import connection

        _, _, points = world
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_nestloop = " + setting)
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('enable_nestloop')")
            assert cursor.fetchone()[0] == setting

    def test_and_removes_what_the_register_has_no_longer(self, world, importer):
        _, _, points = world
        Prg.add_addresses(importer, say=lambda *a: None,
                          points=[[p for p in points if p[0] != 'PRG:r3']])
        assert 'PRG:r3' not in registered() and 'PRG:r5' in registered()

    def test_and_merges_into_osms_house_what_osm_has_now(self, world, importer):
        """Merged, not removed: the house OSM has carries its id, and an old link to it."""
        _, _, points = world
        polna = osm('a6', '9', east(KRAKOW, 1601), 'Polna')
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        house = registered()['PRG:r5']
        assert (house.is_merged, house.merged_into_id) == (True, polna.pk)

    def test_and_again_alike(self, world, importer):
        _, _, points = world
        polna = osm('a6', '9', east(KRAKOW, 1601), 'Polna')
        for _ in range(2):
            Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        house = registered()['PRG:r5']
        assert (house.is_merged, house.merged_into_id) == (True, polna.pk)

    def test_or_removes_it_where_the_register_has_it_no_longer_either(self, world, importer):
        _, _, points = world
        osm('a6', '9', east(KRAKOW, 1601), 'Polna')
        Prg.add_addresses(importer, say=lambda *a: None, points=[[p for p in points if p[0] != 'PRG:r5']])
        assert 'PRG:r5' not in registered()

    def test_what_the_recalculation_merged_is_a_house_again_for_it_to_merge(self, world, importer):
        """
        With the postcode it gave the house it went into taken back, the
        recalculation gives it again: no step merges again what is merged.
        """
        from django_osm_locations.models import Address

        houses, _, points = world
        lesna = houses['lesna 5']
        Address.objects.filter(pk=lesna.pk).update(postcode='30-201', postcode_registry='PRG')
        Address.objects.filter(registry_id='PRG:r5').update(is_merged=True, merged_into=lesna)
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        house = registered()['PRG:r5']
        assert (house.is_merged, house.merged_into_id) == (False, None)
        assert (by_osm(houses, 'lesna 5').postcode, by_osm(houses, 'lesna 5').postcode_registry) == ('', '')

    def test_pairs_with_no_house_another_country_has(self, world, importer):
        """Görlitz across the river from Zgorzelec, in a database that holds both."""
        from django_osm_locations.models import Address

        _, _, points = world
        gorlitz = osm('g1', '3', east(KRAKOW, 2510), 'Róż')
        Address.objects.filter(pk=gorlitz.pk).update(country=[['Deutschland', 'deutschland']])
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        assert 'PRG:r9' in registered() and not registered()['PRG:r9'].is_merged

    def test_but_with_one_of_its_own_placed_already(self, world, importer):
        from django_osm_locations.models import Address

        _, _, points = world
        roz = osm('g1', '3', east(KRAKOW, 2510), 'Róż')
        Address.objects.filter(pk=roz.pk).update(country=[['Polska', importer.country.slug]])
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        assert registered()['PRG:r9'].merged_into_id == roz.pk

    def test_leaves_out_a_point_with_no_id(self, importer):
        """Written by its id, one would be written over the other."""
        said = []
        nameless = [point('x', '1', east(KRAKOW, 2000), 'Enklawa', '40001')[:0] + ('PRG:',)
                    + point('x', n, east(KRAKOW, 2000 + 40 * int(n)), 'Enklawa', '40001')[1:]
                    for n in ('1', '2')]
        assert Prg.add_addresses(importer, say=said.append, points=[nameless]) == 0
        assert registered() == {}
        assert any('2 of its points with no id' in line for line in said)

    def test_what_was_merged_into_one_removed_is_a_house_again(self, world, importer):
        """No step ever takes a merge back: it would be gone from the index for good."""
        from django_osm_locations.models import Address

        _, _, points = world
        twin = Address.objects.create(name='Tadeusza Kościuszki 7', house_number='7', registry_id='PRG:r3b',
                                      center=Point(*east(KRAKOW, 541), srid=4326), is_merged=True,
                                      merged_into=registered()['PRG:r3'])
        Prg.add_addresses(importer, say=lambda *a: None, points=[[p for p in points if p[0] != 'PRG:r3']])
        twin = Address.objects.filter(pk=twin.pk).first()
        # gone too, as the register has it no longer; or, were it OSM's, a house
        assert twin is None or (not twin.is_merged and twin.merged_into_id is None)

    def test_an_osm_house_merged_into_one_removed_is_a_house_again(self, world, importer):
        from django_osm_locations.models import Address

        houses, _, points = world
        Address.objects.filter(pk=houses['kosciuszki 9'].pk).update(
            is_merged=True, merged_into=registered()['PRG:r3'])
        Prg.add_addresses(importer, say=lambda *a: None, points=[[p for p in points if p[0] != 'PRG:r3']])
        house = by_osm(houses, 'kosciuszki 9')
        assert (house.is_merged, house.merged_into_id) == (False, None)

    def test_one_outside_a_border_clipped_since_stays(self, world, importer):
        """A database imported before has its border clipped to the land; the import's is not."""
        _, _, points = world
        importer.country_border = MultiPolygon(Polygon(((19.9, 50.0), (20.1, 50.0), (20.1, 50.1),
                                                       (19.9, 50.1), (19.9, 50.0))))
        importer.country_boundary = importer.country_border.prepared
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        # Zabierzów's is outside that one
        assert 'PRG:r8' in registered()

    def test_its_postcodes_given_are_told_from_osms(self, world):
        houses, _, _ = world
        assert by_osm(houses, 'florianska 14').postcode_registry == 'PRG'
        assert by_osm(houses, 'kosciuszki 5').postcode_registry == ''

    def test_and_a_newer_registers_take_their_place(self, world, importer):
        houses, _, points = world
        newer = [p[:2] + ('31-020',) + p[3:] if p[0] == 'PRG:r1' else p for p in points]
        Prg.add_addresses(importer, say=lambda *a: None, points=[newer])
        assert by_osm(houses, 'florianska 14').postcode == '31-020'
        assert by_osm(houses, 'kosciuszki 5').postcode == '30-105'

    def test_an_import_takes_them_back(self):
        """OSM's own, or none, until the register gives its own again."""
        from django_osm_locations.management.commands.importers.base import BaseImporter

        defaults = BaseImporter._address_defaults({'addr:housenumber': '14', 'addr:street': 'Floriańska'})
        assert (defaults['postcode'], defaults['postcode_registry']) == ('', '')

    def test_never_pairs_with_its_own(self, world, importer):
        """A second run finds OSM's houses, not the ones it added the first time."""
        _, _, points = world
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        assert registered()['PRG:r3'].street_name == 'Tadeusza Kościuszki'


@pytest.mark.django_db
class TestOneHouseIsOne:
    def add(self, importer, points):
        Prg.add_addresses(importer, say=lambda *a: None, points=[points])
        return sorted(registered())

    def test_of_the_same_number_nearby_only_one_is_osms(self, importer):
        """Leśna 1 beside the Tadeusza Kościuszki 1 OSM has, at the crossroads."""
        osm('b1', '1', KRAKOW, 'Tadeusza Kościuszki')
        assert self.add(importer, [
            point('k1', '1', east(KRAKOW, 5), 'Kościuszki', '05727'),
            point('l1', '1', east(KRAKOW, 30), 'Leśna', '05800'),
        ]) == ['PRG:l1']

    def test_the_one_of_its_street_though_another_is_nearer(self, importer):
        osm('b1', '1', KRAKOW, 'Tadeusza Kościuszki')
        assert self.add(importer, [
            point('l1', '1', east(KRAKOW, 10), 'Leśna', '05800'),
            point('k1', '1', east(KRAKOW, 25), 'Kościuszki', '05727'),
        ]) == ['PRG:l1']

    def test_or_the_nearest_where_none_is(self, importer):
        osm('b1', '1', KRAKOW, 'Tadeusza Kościuszki')
        assert self.add(importer, [
            point('l1', '1', east(KRAKOW, 10), 'Leśna', '05800'),
            point('p1', '1', east(KRAKOW, 25), 'Polna', '16034'),
        ]) == ['PRG:p1']

    def test_of_two_streets_names_only_within_25_m(self, importer):
        """Sportowa 1, 45 m from the Chłodna 1 OSM has, is the house beside it."""
        osm('b1', '1', KRAKOW, 'Chłodna')
        assert self.add(importer, [point('s1', '1', east(KRAKOW, 45), 'Sportowa', '05900')]) == ['PRG:s1']

    def test_but_within_50_m_where_one_names_no_street(self, importer):
        osm('b1', '12', ZABIERZOW, settlement='Zabierzów')
        assert self.add(importer, [point('z12', '12', east(ZABIERZOW, 40), 'Polna', '16034',
                                         settlement='Zabierzów', settlement_id='0089001')]) == []

    def test_each_takes_the_one_of_its_street_at_a_crossroads(self, importer):
        """Bema 1 is OSM's Generała Józefa Bema 1, though the Tadeusza Kościuszki 1 is nearer."""
        osm('b1', '1', KRAKOW, 'Tadeusza Kościuszki')
        osm('b2', '1', east(KRAKOW, 30), 'Generała Józefa Bema')
        assert self.add(importer, [
            point('k1', '1', east(KRAKOW, 5), 'Kościuszki', '05727'),
            point('g1', '1', east(KRAKOW, 12), 'Bema', '70001'),
        ]) == []

    def test_osms_other_row_of_a_house_paired_is_no_other_house(self, importer):
        """Its building and the shop in it, until the recalculation merges them."""
        osm('b1', '14', KRAKOW, 'Floriańska')
        osm('b2', '14', east(KRAKOW, 8), 'Floriańska')
        assert self.add(importer, [
            point('f14', '14', east(KRAKOW, 9), 'ul. Floriańska', '05112'),
            point('s14', '14', east(KRAKOW, 20), 'Szpitalna', '05950'),
        ]) == ['PRG:s14']

    def test_a_villages_namesake_beside_is_another(self, importer):
        """Two villages Nowa Wieś 600 m apart, numbered without streets; OSM has one's 14."""
        osm('b1', '14', ZABIERZOW, settlement='Nowa Wieś')
        assert self.add(importer, [
            point('n1', '14', east(ZABIERZOW, 3), settlement='Nowa Wieś', settlement_id='0089101'),
            point('n2', '14', east(ZABIERZOW, 600), settlement='Nowa Wieś', settlement_id='0089102'),
        ]) == ['PRG:n2']

    def test_a_street_without_its_town_is_no_village(self, importer):
        """OSM's Zawada 5 with no town is not the village Zawada's house 5, 700 m off."""
        osm('b1', '5', KRAKOW, 'Zawada', settlement='')
        assert self.add(importer, [
            point('z5', '5', east(KRAKOW, 700), settlement='Zawada', settlement_id='0089201'),
        ]) == ['PRG:z5']

    def test_a_range_is_no_number(self, importer):
        """Polna 1-3 is not Polna 13, 150 m on."""
        osm('b2', '1-3', KRAKOW, 'Polna')
        assert self.add(importer, [point('p13', '13', east(KRAKOW, 150), 'Polna', '16034')]) == ['PRG:p13']

    def test_but_one_is_itself(self, importer):
        osm('b3', '1-3', KRAKOW, 'Polna')
        osm('b4', '5/7', ZABIERZOW, settlement='Zabierzów')
        assert self.add(importer, [
            point('p1', '1-3', east(KRAKOW, 2), 'Polna', '16034'),
            point('z5', '5/7', east(ZABIERZOW, 2), settlement='Zabierzów', settlement_id='0089001'),
        ]) == []

    def test_a_house_nearby_names_no_street_but_its_own(self, importer):
        """Polna Boczna 2, where it branches off, does not name Polna."""
        osm('b5', '2', east(KRAKOW, 20), 'Polna Boczna')
        self.add(importer, [point('p2', '2', KRAKOW, 'Polna', '16034'),
                            point('p9', '9', east(KRAKOW, 300), 'Polna', '16034')])
        assert registered()['PRG:p9'].street_name == 'Polna'

    def test_nor_gives_it_its_postcode(self, importer):
        from django_osm_locations.models import Address

        house = osm('b6', '2', east(KRAKOW, 20), 'Polna Boczna')
        self.add(importer, [point('p2', '2', KRAKOW, 'Polna', '16034', postcode='30-001')])
        assert Address.objects.get(pk=house.pk).postcode == ''


class TestTheSwitch:
    def test_on_by_default(self, settings):
        from django_osm_locations import registries
        del settings.LOCATIONS_REGISTRY_ADDRESSES
        assert registries.enabled()

    def test_poland_has_one(self):
        from django_osm_locations.management.commands.importers.poland import PolandImporter
        assert PolandImporter.registries == (Prg,)

    def test_in_the_data_directory(self, settings, tmp_path):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        assert Prg.path() == os.path.join(str(tmp_path), 'registries', Prg.file_name)

    def test_downloaded_only_where_it_is_not(self, settings, tmp_path, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        monkeypatch.setattr(Prg, 'check', classmethod(lambda cls, path: None))
        asked = []
        monkeypatch.setattr('django_osm_locations.utils.download.download_extract',
                            lambda url, path, **kwargs: asked.append(url) or open(path, 'w').close())
        Prg.ensure(say=lambda *a: None)
        Prg.ensure(say=lambda *a: None)
        assert asked == [Prg.url]
        Prg.ensure(update=True, say=lambda *a: None)
        assert asked == [Prg.url, Prg.url]


    def test_a_download_that_cannot_be_read_keeps_the_one_before(self, settings, tmp_path, monkeypatch):
        from django_osm_locations.registries import RegistryError

        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(tmp_path / 'registries')
        (tmp_path / 'registries' / Prg.file_name).write_bytes(b'good')

        def check(cls, path):
            with open(path, 'rb') as f:
                if f.read() != b'good':
                    raise RegistryError('{} has no layer'.format(path))

        monkeypatch.setattr(Prg, 'check', classmethod(check))
        monkeypatch.setattr('django_osm_locations.utils.download.download_extract',
                            lambda url, path, **kwargs: open(path, 'wb').write(b'<html>'))
        with pytest.raises(RegistryError, match='kept'):
            Prg.ensure(update=True, say=lambda *a: None)
        assert os.listdir(tmp_path / 'registries') == [Prg.file_name]
        assert (tmp_path / 'registries' / Prg.file_name).read_bytes() == b'good'

    def test_and_one_that_can_replaces_it(self, settings, tmp_path, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(tmp_path / 'registries')
        (tmp_path / 'registries' / Prg.file_name).write_bytes(b'old')
        monkeypatch.setattr(Prg, 'check', classmethod(lambda cls, path: None))
        monkeypatch.setattr('django_osm_locations.utils.download.download_extract',
                            lambda url, path, **kwargs: open(path, 'wb').write(b'new'))
        Prg.ensure(update=True, say=lambda *a: None)
        assert os.listdir(tmp_path / 'registries') == [Prg.file_name]
        assert (tmp_path / 'registries' / Prg.file_name).read_bytes() == b'new'


class TestItsHousesInASlug:
    @pytest.mark.parametrize('rid,token', [
        ('PRG:d7329c9b-5d6f-441c-8c97-8506b5073aa0', 'prg-d7329c9b'), ('PRG:abc', 'prg-abc'),
        ('', None), (None, None), ('PRG:', None),
    ])
    def test_told_apart_by_their_id_there(self, rid, token):
        from django_osm_locations.registries import registry_token
        assert registry_token(rid) == token

    @pytest.mark.django_db
    def test_in_sql_alike(self):
        from django.db import connection
        from django_osm_locations.registries import registry_token_sql

        with connection.cursor() as cursor:
            for rid in ('PRG:d7329c9b-5d6f-441c-8c97-8506b5073aa0', 'PRG:abc', '', 'PRG:'):
                cursor.execute('SELECT {} FROM (SELECT %s::text AS r) t'.format(registry_token_sql('t.r')), [rid])
                from django_osm_locations.registries import registry_token
                assert cursor.fetchone()[0] == registry_token(rid)

    def test_and_so_in_the_repair(self):
        from django_osm_locations.management.commands.locations_repair_slugs import osm_id
        assert osm_id({'id': 7, 'osm': {}, 'registry_id': 'PRG:d7329c9b-5d6f'}) == 'prg-d7329c9b'
        assert osm_id({'id': 7, 'osm': {'node_id': 12}, 'registry_id': ''}) == 12


@pytest.mark.django_db
class TestItsHousesMerged:
    def test_are_carried_by_the_house_they_went_into(self):
        from django_osm_locations.models import Address
        from django_osm_locations.search.indexes import INDEXES

        house = Address.objects.create(name='Polna 9', house_number='9', way_osm_id=77,
                                       center=Point(*KRAKOW, srid=4326))
        Address.objects.create(name='Polna 9', house_number='9', registry_id='PRG:r5', is_merged=True,
                               merged_into=house, center=Point(*KRAKOW, srid=4326))
        Address.objects.create(name='Polna 9', house_number='9', node_osm_id=78, is_merged=True,
                               merged_into=house, center=Point(*KRAKOW, srid=4326))
        merged = INDEXES['addresses'].merged_osm_ids([house.pk])[house.pk]
        assert merged['merged_registry_ids'] == ['PRG:r5'] and merged['merged_node_ids'] == [78]

    def test_and_by_none_where_none_is_a_registers(self):
        from django_osm_locations.models import Address
        from django_osm_locations.search.indexes import INDEXES

        house = Address.objects.create(name='Polna 9', house_number='9', way_osm_id=77,
                                       center=Point(*KRAKOW, srid=4326))
        Address.objects.create(name='Polna 9', house_number='9', node_osm_id=78, is_merged=True,
                               merged_into=house, center=Point(*KRAKOW, srid=4326))
        assert 'merged_registry_ids' not in INDEXES['addresses'].merged_osm_ids([house.pk])[house.pk]

    def test_and_in_the_pack_repair(self):
        from django_osm_locations.management.commands.locations_repair_addresses import merged_osm

        stays = {'osm': {'way_id': 77, 'merged_registry_ids': ['PRG:a']}}
        gone = [{'osm': {'node_id': None}, 'registry_id': 'PRG:b'},
                {'osm': {'merged_registry_ids': ['PRG:c']}, 'registry_id': None}]
        assert merged_osm(stays, gone)['merged_registry_ids'] == ['PRG:a', 'PRG:b', 'PRG:c']
        assert 'merged_registry_ids' not in merged_osm({'osm': {'way_id': 1}}, [{'osm': {'node_id': 2}}])


class TestAnUpdate:
    def test_has_the_register_first(self, monkeypatch):
        from django.core.management.base import CommandError
        from django_osm_locations import registries
        from django_osm_locations.management.commands.locations_update import Command

        def unreadable(cls, update=False, say=print):
            raise registries.RegistryError('PRG_PunktyAdresowe_POLSKA.shp cannot be read')

        monkeypatch.setattr(Prg, 'ensure', classmethod(unreadable))
        monkeypatch.setattr(registries, 'enabled', lambda: True)
        with pytest.raises(CommandError, match='cannot be read'):
            Command._ensure_registers('poland')


class TestTheReleaseNotes:
    def test_name_it_for_its_country(self):
        from django_osm_locations.registries import credited
        assert credited('pl') == 'Addresses OSM does not have from PRG, GUGiK: {}.'.format(Prg.url)

    @pytest.mark.parametrize('token', ['de', 'us-ca', 'xx'])
    def test_and_nothing_for_another(self, token):
        from django_osm_locations.registries import credited
        assert credited(token) == ''


class TestItsFileIsChecked:
    def test_as_gugik_writes_it(self, tmp_path):
        Prg.check(write_register(str(tmp_path), [
            ('PL.PZGIK.200_aaa_2016', '14', '31-019', 'ul. Floriańska', '05112', 'Kraków', '0950463', 566000.5, 244000.25),
        ]))

    def test_not_a_zip_is_no_register(self, tmp_path):
        from django_osm_locations.registries import RegistryError

        path = tmp_path / 'cut.zip'
        path.write_bytes(b'PK\x03\x04 cut off')
        with pytest.raises(RegistryError):
            Prg.check(str(path))

    def test_nor_one_without_its_fields(self, tmp_path, monkeypatch):
        from django_osm_locations.registries import RegistryError

        path = write_register(str(tmp_path), [
            ('PL.PZGIK.200_aaa_2016', '14', '31-019', 'ul. Floriańska', '05112', 'Kraków', '0950463', 566000.5, 244000.25),
        ])
        monkeypatch.setattr(Prg, 'FIELDS', Prg.FIELDS + ('NOWE_POLE',))
        with pytest.raises(RegistryError, match='NOWE_POLE'):
            Prg.check(path)

    def test_and_shapely_2_to_read_it(self, tmp_path, monkeypatch):
        import shapely
        from django_osm_locations.registries import RegistryError

        path = write_register(str(tmp_path), [
            ('PL.PZGIK.200_aaa_2016', '14', '31-019', 'ul. Floriańska', '05112', 'Kraków', '0950463', 566000.5, 244000.25),
        ])
        monkeypatch.delattr(shapely, 'from_wkb')
        with pytest.raises(RegistryError, match='Shapely 2'):
            Prg.check(path)

    def test_before_the_import(self, settings, tmp_path, monkeypatch):
        from django_osm_locations.registries import RegistryError

        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(tmp_path / 'registries')
        (tmp_path / 'registries' / Prg.file_name).write_bytes(b'nothing')
        with pytest.raises(RegistryError):
            Prg.ensure(say=lambda *a: None)
