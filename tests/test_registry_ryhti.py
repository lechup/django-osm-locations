"""
Finland's register of addresses (Syke Ryhti) beside OSM's: its file read, its
houses paired by either language, one point for each address, and named.
"""
import csv
import gzip
import io
import os
import zlib
from datetime import date, datetime, timezone

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon

from django_osm_locations.registries import RegistryError
from django_osm_locations.registries.ryhti import Ryhti, house_number, registry_id, town

HEADER = ('X,Y,Z,address_key,building_key,address_fin,address_swe,postal_office_fin,postal_office_swe,'
          'address_number,address_name_fin,address_name_swe,number_part_of_address_number,'
          'number_part_of_address_number2,municipality_number,subdivision_letter_of_address_number,'
          'subdivision_letter_of_address_number2,postal_code,location_srid,modified_timestamp_utc,'
          'structure_key,area_key,deviation_object_key,location_permit_object_key').split(',')


def in_metres(lon, lat):
    point = Point(lon, lat, srid=4326)
    point.transform(3067)
    return point.x, point.y


def east(origin, metres):
    # a degree of longitude at 60° north is 55.8 km
    return origin[0] + metres / 55800.0, origin[1]


#: Helsinki's Senate Square, and Porvoo's old town.
HELSINKI, PORVOO = (24.9525, 60.1693), (25.6612, 60.3943)


def row(fin, swe, number, at, letter='', number2='', letter2='', municipality='091', postcode='00170',
        office_fin='HELSINKI', office_swe='HELSINGFORS', srid='3067'):
    """A line of Ryhti's file, as Syke writes it."""
    x, y = in_metres(*at) if at else ('', '')
    written = house_number(number, letter, number2, letter2)
    values = {
        'X': x, 'Y': y, 'Z': '0', 'address_key': 'k', 'building_key': 'b',
        'address_fin': '{} {}'.format(fin, written).strip() if fin else '',
        'address_swe': '{} {}'.format(swe, written).strip() if swe else '',
        'postal_office_fin': office_fin, 'postal_office_swe': office_swe, 'address_number': '1',
        'address_name_fin': fin, 'address_name_swe': swe,
        'number_part_of_address_number': number, 'number_part_of_address_number2': number2,
        'municipality_number': municipality, 'subdivision_letter_of_address_number': letter,
        'subdivision_letter_of_address_number2': letter2, 'postal_code': postcode, 'location_srid': srid,
        'modified_timestamp_utc': '2026/12/29 05:00:00.000',
    }
    return [values.get(name, '') for name in HEADER]


def write_register(directory, rows, mtime=None, header=HEADER):
    """A gzip as Syke publishes it, of ``rows``."""
    path = os.path.join(str(directory), 'open_address.csv.gz')
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(header)
    writer.writerows(rows)
    with open(path, 'wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', mtime=mtime) as file:
        file.write(text.getvalue().encode('utf-8'))
    return path


def read(path):
    return [point for rows in Ryhti.points(path, say=lambda *a: None) for point in rows]


class TestItsNumbers:
    @pytest.mark.parametrize('parts,written', [
        (('41', 'a', '', ''), '41a'),
        (('76', '', '78', ''), '76-78'),
        (('108', '', '8', ''), '108-8'),
        (('3', 'b', '', 'c'), '3b-c'),
        (('', '', '', ''), ''),
    ])
    def test_as_the_address_writes_them(self, parts, written):
        assert house_number(*parts) == written


class TestItsTowns:
    @pytest.mark.parametrize('office,name', [
        ('YLÄ-KOLKKI', 'Ylä-Kolkki'), ('JYVÄSKYLÄ', 'Jyväskylä'), ('VÄSTRA ÅBOLAND', 'Västra Åboland'),
    ])
    def test_as_a_town_is_written(self, office, name):
        assert town(office) == name


class TestItsIds:
    def test_one_for_an_address_whatever_its_spaces(self):
        assert registry_id('091', '00170', '41 a', 'Koulutie') == registry_id('091', '00170', '41a', ' Koulutie')

    def test_another_for_another_house(self):
        assert registry_id('091', '00170', '41a', 'Koulutie') != registry_id('091', '00170', '41b', 'Koulutie')

    def test_told_apart_in_a_slug_as_prgs_are(self):
        from django_osm_locations.registries import registry_token

        rid = registry_id('091', '00170', '1', 'Koulutie')
        assert registry_token(rid) == 'ryhti-' + rid.split(':')[1][:8]


class TestItsFile:
    def test_read_as_points_in_its_metres(self, tmp_path):
        path = write_register(tmp_path, [row('Koulutie', '', '5', HELSINKI, letter='a')])
        (point,) = read(path)
        rid, number, postcode, street, named, street_id, settlement, settlement_id, x, y = point
        assert (number, postcode, street, named, settlement, settlement_id) == (
            '5a', '00170', 'Koulutie', 'Koulutie', 'Helsinki', '091|00170')
        assert rid == registry_id('091', '00170', '5a', 'Koulutie')
        assert (x, y) == pytest.approx(in_metres(*HELSINKI))

    def test_a_street_of_two_languages_by_both(self, tmp_path):
        path = write_register(tmp_path, [row('Kirkkotie', 'Kyrkvägen', '3', PORVOO, municipality='638',
                                             office_fin='PORVOO', office_swe='BORGÅ')])
        (point,) = read(path)
        assert point[3] == point[4] == 'Kirkkotie / Kyrkvägen'
        assert point[6] == 'Porvoo'

    def test_and_of_swedish_alone_by_its_post_office_in_swedish(self, tmp_path):
        path = write_register(tmp_path, [row('', 'Strandvägen', '9', HELSINKI, office_fin='', office_swe='NÄRPES')])
        (point,) = read(path)
        assert (point[4], point[6]) == ('Strandvägen', 'Närpes')

    def test_each_building_of_an_address_under_its_one_id(self, tmp_path):
        path = write_register(tmp_path, [row('Koulutie', '', '5', HELSINKI), row('Koulutie', '', '5', east(HELSINKI, 30))])
        assert len({point[0] for point in read(path)}) == 1

    @pytest.mark.parametrize('postcode', ['0017', '00000'])
    def test_without_a_postcode_where_it_is_not_one(self, tmp_path, postcode):
        path = write_register(tmp_path, [row('Koulutie', '', '5', HELSINKI, postcode=postcode)])
        assert read(path)[0][2] == ''

    @pytest.mark.parametrize('x', ['NaN', 'inf', ''])
    def test_nor_a_point_where_it_has_no_position(self, tmp_path, x):
        line = row('Koulutie', '', '5', HELSINKI)
        line[HEADER.index('X')] = x
        path = write_register(tmp_path, [line, row('Koulutie', '', '7', HELSINKI)])
        assert [point[1] for point in read(path)] == ['7']

    def test_leaves_out_and_counts_what_it_cannot_add(self, tmp_path):
        said = []
        path = write_register(tmp_path, [
            row('Koulutie', '', '5', None),
            row('Koulutie', '', '', HELSINKI),
            row('', '', '7', HELSINKI),
            row('Koulutie', '', '9', HELSINKI, srid='3879'),
            row('Koulutie', '', '11', HELSINKI),
        ])
        points = [point for rows in Ryhti.points(path, say=said.append) for point in rows]
        assert [point[1] for point in points] == ['11']
        assert said == ['  1 points with no position left out', '  2 points with no number or street left out',
                        '  1 points in another coordinate system left out']

    def test_a_batch_at_a_time(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Ryhti, 'BATCH', 2)
        path = write_register(tmp_path, [row('Koulutie', '', str(n), HELSINKI) for n in range(1, 6)])
        assert [len(rows) for rows in Ryhti.points(path, say=lambda *a: None)] == [2, 2, 1]


class TestItsFileIsChecked:
    def test_as_syke_writes_it(self, tmp_path):
        Ryhti.check(write_register(tmp_path, [row('Koulutie', '', '5', HELSINKI)]))

    def test_not_a_gzip_is_no_register(self, tmp_path):
        path = tmp_path / 'open_address.csv.gz'
        path.write_text('<html>Service Unavailable</html>')
        with pytest.raises(RegistryError):
            Ryhti.check(str(path))

    def test_nor_one_that_does_not_unpack(self, tmp_path):
        path = write_register(tmp_path, [row('Koulutie', '', str(n), HELSINKI) for n in range(100)])
        with open(path, 'r+b') as file:
            # past the header and the file's name in it, where the data begin
            file.seek(file.read().index(b'\x00', 10) + 1)
            file.write(b'\xff' * 16)
        with pytest.raises(RegistryError, match='cannot be read'):
            Ryhti.check(path)

    def test_nor_read_where_it_breaks_off(self, tmp_path):
        path = write_register(tmp_path, [row('Koulutie', '', str(n), (HELSINKI[0] + n / 1e4, HELSINKI[1]))
                                         for n in range(5000)])
        with open(path, 'r+b') as file:
            file.seek(os.path.getsize(path) // 2)
            file.write(b'\x00' * 64)
        Ryhti.check(path)
        with pytest.raises(RegistryError, match='cannot be read'):
            read(path)
        # which a download is unpacked whole to find, before it replaces the file that worked
        with pytest.raises(RegistryError, match='cannot be read whole'):
            Ryhti.check_download(path)

    def test_a_download_whole_is_one(self, tmp_path):
        Ryhti.check_download(write_register(tmp_path, [row('Koulutie', '', '5', HELSINKI)]))

    def test_a_download_cut_off_replaces_nothing(self, tmp_path, settings, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path / 'data')
        os.makedirs(os.path.dirname(Ryhti.path()))
        whole = write_register(tmp_path, [row('Koulutie', '', str(n), HELSINKI) for n in range(3000)])
        os.replace(whole, Ryhti.path())
        before = open(Ryhti.path(), 'rb').read()

        def download(url, path, say, data_dir):
            with open(path, 'wb') as file:
                file.write(before[:len(before) // 2])

        from django_osm_locations.utils import download as downloads
        monkeypatch.setattr(downloads, 'download_extract', download)
        with pytest.raises(RegistryError, match='is kept'):
            Ryhti.ensure(update=True, say=lambda *a: None)
        assert open(Ryhti.path(), 'rb').read() == before
        assert not os.path.exists(Ryhti.path() + '.new')

    def test_nor_one_whose_points_are_in_a_system_it_does_not_read(self, tmp_path):
        path = write_register(tmp_path, [row('Koulutie', '', str(n), HELSINKI, srid='EPSG:3067') for n in range(5)])
        with pytest.raises(RegistryError, match='EPSG:3067'):
            Ryhti.check(path)

    def test_but_one_whose_first_points_are_partly_without_a_position(self, tmp_path):
        Ryhti.check(write_register(tmp_path, [row('Koulutie', '', '5', None), row('Koulutie', '', '7', HELSINKI)]))

    def test_nor_one_of_its_header_alone(self, tmp_path):
        with pytest.raises(RegistryError, match='none of the first 0 points'):
            Ryhti.check_download(write_register(tmp_path, []))

    def test_nor_one_without_its_columns(self, tmp_path):
        path = write_register(tmp_path, [], header=[name for name in HEADER if name != 'address_name_swe'])
        with pytest.raises(RegistryError, match='address_name_swe'):
            Ryhti.check(path)


def utc(*when):
    return datetime(*when, tzinfo=timezone.utc).timestamp()


class TestItsDate:
    @pytest.mark.parametrize('made,day', [
        # the file of 2026-12-29: in America/Chicago, Django's zone where none
        # is set, the 28th's
        (utc(2026, 12, 29, 5, 18, 42), date(2026, 12, 29)),
        # past midnight in Finland, not yet in UTC
        (utc(2026, 12, 28, 22, 30), date(2026, 12, 29)),
    ])
    def test_the_day_syke_made_it_in_finland(self, tmp_path, made, day):
        assert Ryhti.data_date(write_register(tmp_path, [], mtime=made)) == day

    def test_or_the_day_it_was_downloaded(self, tmp_path):
        path = write_register(tmp_path, [], mtime=0)
        os.utime(path, (utc(2026, 12, 30, 2),) * 2)
        assert Ryhti.data_date(path) == date(2026, 12, 30)


class TestItsStreetsNames:
    @pytest.mark.parametrize('osm', ['Kirkkotie', 'Kyrkvägen', 'Vanha Kirkkotie'])
    def test_osms_in_either_language_can_be_its_own(self, osm):
        assert Ryhti.compatible('Kirkkotie / Kyrkvägen', osm)

    def test_but_not_the_street_besides(self):
        assert not Ryhti.compatible('Kirkkotie / Kyrkvägen', 'Koulutie')

    @pytest.mark.parametrize('osm,same', [('Kyrkvägen', True), ('Kirkkotie', True), ('Kirkkotien kuja', False)])
    def test_a_street_beside_by_its_name_both_ways(self, osm, same):
        assert Ryhti.same_street('Kirkkotie / Kyrkvägen', osm) is same


class TestFinland:
    def test_has_it(self):
        from django_osm_locations.management.commands.importers.finland import FinlandImporter

        assert FinlandImporter.registries == (Ryhti,)

    def test_its_release_notes_name_it(self):
        from django_osm_locations.registries import credited

        assert credited('fi') == 'Addresses OSM does not have from Syke Ryhti: {}.'.format(Ryhti.url)


@pytest.fixture
def importer(db):
    from django_osm_locations.management.commands.importers.finland import FinlandImporter
    from django_osm_locations.models import Country

    Country.objects.get_or_create(iso2='FI', iso3='FIN', un=246, defaults={'name': 'Suomi', 'slug': 'suomi'})
    Country.objects.filter(iso2='FI').update(slug='suomi')
    importer = FinlandImporter('suomi', None, show_progress=False)
    border = MultiPolygon(Polygon(((19, 59), (32, 59), (32, 71), (19, 71), (19, 59))))
    importer.country_border, importer.country_boundary = border, border.prepared
    return importer


def osm(number, at, street, settlement, postcode=''):
    from django_osm_locations.models import Address

    return Address.objects.create(
        name='{} {}'.format(street, number), house_number=number, street_name=street,
        settlement_name=settlement, postcode=postcode, center=Point(*at, srid=4326),
        node_osm_id=zlib.crc32('{}|{}|{}'.format(street, number, settlement).encode()))


KOULUTIE = east(HELSINKI, 2000)


@pytest.fixture
def world(importer, tmp_path):
    from django.contrib.gis.geos import LineString, MultiLineString

    from django_osm_locations.models import Street

    # a street OSM has with none of its houses
    rantatie = east(HELSINKI, 4000)
    Street.objects.create(name='Rantatie', lines=MultiLineString(LineString(
        (rantatie[0] - 0.002, rantatie[1] + 0.0003), (rantatie[0] + 0.002, rantatie[1] + 0.0003))))
    houses = {
        'mannerheimintie 1': osm('1', HELSINKI, 'Mannerheimintie', 'Helsinki'),
        # in Swedish, and of the town OSM gives it, not Ryhti's post office
        'kyrkvagen 3': osm('3', PORVOO, 'Kyrkvägen', 'Borgå'),
    }
    path = write_register(tmp_path, [
        # OSM's houses
        row('Mannerheimintie', 'Mannerheimvägen', '1', east(HELSINKI, 5)),
        row('Kirkkotie', 'Kyrkvägen', '3', east(PORVOO, 8), municipality='638', postcode='06100',
            office_fin='PORVOO', office_swe='BORGÅ'),
        # what OSM has not: on a street OSM has houses of, and has not
        row('Mannerheimintie', 'Mannerheimvägen', '3', east(HELSINKI, 60)),
        row('Rantatie', 'Strandvägen', '4', rantatie),
        row('Uusitie', 'Nyvägen', '2', east(HELSINKI, 6000)),
        # three buildings of one address: the house is the one in their middle
        row('Koulutie', '', '5', KOULUTIE),
        row('Koulutie', '', '5', east(KOULUTIE, 20)),
        row('Koulutie', '', '5', east(KOULUTIE, 200)),
    ])
    added = Ryhti.add_addresses(importer, say=lambda *a: None, points=Ryhti.points(path, say=lambda *a: None))
    return houses, added, path


def registered():
    from django_osm_locations.models import Address
    return {(a.street_name, a.house_number): a for a in Address.objects.filter(registry_id__startswith='RYHTI:')}


@pytest.mark.django_db
class TestTheImport:
    def test_adds_what_osm_has_not(self, world):
        _, added, _ = world
        assert added == 4
        assert sorted(registered()) == [('Koulutie', '5'), ('Mannerheimintie', '3'), ('Rantatie', '4'),
                                        ('Uusitie / Nyvägen', '2')]

    def test_pairs_a_house_osm_names_in_swedish_of_another_town(self, world):
        assert not any(street.startswith('Kirkkotie') for street, _ in registered())

    def test_one_house_for_an_address_of_three_buildings_where_the_middle_one_is(self, world):
        house = registered()[('Koulutie', '5')]
        assert house.center.x == pytest.approx(east(KOULUTIE, 20)[0], abs=1e-6)
        assert house.registry_id == registry_id('091', '00170', '5', 'Koulutie')

    def test_on_the_street_as_osm_names_it(self, world):
        house = registered()[('Mannerheimintie', '3')]
        assert (house.name, house.settlement_name, house.postcode) == ('Mannerheimintie 3', 'Helsinki', '00170')

    def test_or_by_the_osm_street_it_is_on(self, world):
        assert ('Rantatie', '4') in registered()

    def test_or_in_both_languages_where_osm_has_none(self, world):
        assert registered()[('Uusitie / Nyvägen', '2')].name == 'Uusitie / Nyvägen 2'

    def test_gives_its_postcode_to_osms_house_without_one(self, world):
        from django_osm_locations.models import Address

        houses, _, _ = world
        found = {key: Address.objects.get(pk=house.pk) for key, house in houses.items()}
        assert (found['mannerheimintie 1'].postcode, found['mannerheimintie 1'].postcode_registry) == (
            '00170', 'RYHTI')
        assert found['kyrkvagen 3'].postcode == '06100'

    def test_a_step_that_fails_before_it_loads_lets_go_of_what_it_read(self, importer, monkeypatch):
        """PRG's copy of 7.3 GB, unpacked for the first batch, goes as the step stops."""
        from django_osm_locations.registries.points import PointRegister

        stopped = []

        def points():
            try:
                yield [('RYHTI:x',)]
                yield [('RYHTI:y',)]
            finally:
                stopped.append(True)

        def fails(cls, cursor, points):
            raise RuntimeError('the UPDATE before it was cancelled')

        monkeypatch.setattr(PointRegister, '_load', classmethod(fails))
        with pytest.raises(RuntimeError):
            Ryhti.add_addresses(importer, say=lambda *a: None, points=points())
        assert stopped == [True]

    def test_reading_no_point_keeps_what_it_added(self, world, importer):
        from django_osm_locations.models import Address

        before = {key: a.pk for key, a in registered().items()}
        said = []
        assert Ryhti.add_addresses(importer, say=said.append, points=[[], []]) == 0
        assert {key: a.pk for key, a in registered().items()} == before
        assert Address.objects.filter(postcode_registry='RYHTI').count() == 2
        assert any('kept as they were' in line for line in said)

    def test_again_rewrites_what_it_added_in_place(self, world, importer):
        _, _, path = world
        before = {key: a.pk for key, a in registered().items()}
        assert Ryhti.add_addresses(importer, say=lambda *a: None, points=Ryhti.points(path, say=lambda *a: None)) == 4
        assert {key: a.pk for key, a in registered().items()} == before


@pytest.mark.django_db
class TestItsEdition:
    def test_noted_in_the_database_with_its_addresses(self, importer, settings, tmp_path):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(os.path.dirname(Ryhti.path()))
        write_register(os.path.dirname(Ryhti.path()), [row('Koulutie', '', '5', HELSINKI)],
                       mtime=utc(2026, 12, 29, 5, 18))
        os.replace(os.path.join(os.path.dirname(Ryhti.path()), 'open_address.csv.gz'), Ryhti.path())
        assert Ryhti.edition() is None
        Ryhti.add_addresses(importer, say=lambda *a: None)
        assert Ryhti.edition() == {'data_date': date(2026, 12, 29), 'url': Ryhti.url}

    @pytest.mark.parametrize('before', [True, False])
    def test_not_of_a_file_put_in_its_place_while_it_is_read(self, importer, settings, tmp_path, monkeypatch,
                                                             before):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(os.path.dirname(Ryhti.path()))
        write_register(os.path.dirname(Ryhti.path()), [row('Koulutie', '', '5', HELSINKI)],
                       mtime=utc(2026, 12, 29, 5, 18))
        os.replace(os.path.join(os.path.dirname(Ryhti.path()), 'open_address.csv.gz'), Ryhti.path())
        read_points = Ryhti.points

        def newer():
            write_register(tmp_path, [row('Koulutie', '', '7', HELSINKI)], mtime=utc(2026, 12, 31, 5, 18))
            os.replace(os.path.join(str(tmp_path), 'open_address.csv.gz'), Ryhti.path())

        def points(path, say=print):
            # another import downloads a newer file, before this one opens it or after
            if before:
                newer()
            yield from read_points(path, say=say)
            if not before:
                newer()

        said = []
        monkeypatch.setattr(Ryhti, 'points', points)
        assert Ryhti.add_addresses(importer, say=said.append) == 1
        assert Ryhti.edition() is None
        assert any('replaced while it was read' in line for line in said)

    def test_and_of_one_read_whole_where_none_was(self, importer, settings, tmp_path):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(os.path.dirname(Ryhti.path()))
        write_register(os.path.dirname(Ryhti.path()), [row('Koulutie', '', '5', HELSINKI)],
                       mtime=utc(2026, 12, 28, 22, 30))
        os.replace(os.path.join(os.path.dirname(Ryhti.path()), 'open_address.csv.gz'), Ryhti.path())
        Ryhti.add_addresses(importer, say=lambda *a: None)
        assert Ryhti.edition()['data_date'] == date(2026, 12, 29)

    def test_none_where_it_cannot_be_told_and_the_houses_stay(self, importer, settings, tmp_path, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(os.path.dirname(Ryhti.path()))
        write_register(os.path.dirname(Ryhti.path()), [row('Koulutie', '', '5', HELSINKI)])
        os.replace(os.path.join(os.path.dirname(Ryhti.path()), 'open_address.csv.gz'), Ryhti.path())
        said = []

        def no_date(path):
            raise OSError('gone')

        monkeypatch.setattr(Ryhti, 'data_date', classmethod(lambda cls, path: no_date(path)))
        from django_osm_locations import registries
        monkeypatch.setattr(registries.Registry, 'data_date', classmethod(lambda cls, path: no_date(path)))
        assert Ryhti.add_addresses(importer, say=said.append) == 1
        assert Ryhti.edition() is None
        assert any('cannot be told' in line for line in said)

    def test_forgotten_where_the_houses_it_dated_are_replaced_by_points_it_cannot_date(self, importer, settings,
                                                                                         tmp_path):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(os.path.dirname(Ryhti.path()))
        write_register(os.path.dirname(Ryhti.path()), [row('Koulutie', '', '5', HELSINKI)],
                       mtime=utc(2026, 12, 29, 5, 18))
        os.replace(os.path.join(os.path.dirname(Ryhti.path()), 'open_address.csv.gz'), Ryhti.path())
        Ryhti.add_addresses(importer, say=lambda *a: None)
        assert Ryhti.edition()['data_date'] == date(2026, 12, 29)
        Ryhti.add_addresses(importer, say=lambda *a: None, points=Ryhti.points(Ryhti.path(), say=lambda *a: None))
        assert Ryhti.edition() is None

    def test_not_where_its_addresses_are_not_added(self, importer, settings, tmp_path, monkeypatch):
        from django_osm_locations.registries.points import PointRegister

        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        os.makedirs(os.path.dirname(Ryhti.path()))
        write_register(os.path.dirname(Ryhti.path()), [row('Koulutie', '', '5', HELSINKI)])
        os.replace(os.path.join(os.path.dirname(Ryhti.path()), 'open_address.csv.gz'), Ryhti.path())

        def fails(*args, **kwargs):
            raise RuntimeError('pairing failed')

        monkeypatch.setattr(PointRegister, '_pair', classmethod(fails))
        with pytest.raises(RuntimeError):
            Ryhti.add_addresses(importer, say=lambda *a: None)
        assert Ryhti.edition() is None

    def test_carried_by_an_index_built_of_the_database(self):
        from django.utils import timezone

        from django_osm_locations.models import RegistryEdition
        from django_osm_locations.registries import registry_editions
        from django_osm_locations.search.indexer import Reindexer
        from django_osm_locations.search.indexes import INDEXES

        assert registry_editions() == {}
        RegistryEdition.objects.create(code='RYHTI', data_date=date(2026, 12, 29), read=timezone.now())
        assert registry_editions() == {'RYHTI': {'data_date': '2026-12-29'}}
        created = []

        class Indices:
            @staticmethod
            def create(index, body):
                created.append((index, body['mappings'].get('_meta')))

        client = type('Client', (), {'indices': Indices})()
        Reindexer(INDEXES['addresses'], client=client, prefix='locations', suffix='1', token='fi').create()
        assert [meta for _index, meta in created] == [{'registries': {'RYHTI': {'data_date': '2026-12-29'}},
                                                       'built': {'complete': False}}]


class FakeSearch:
    """
    A cluster whose indexes hold ``houses`` of each register (``{code: {index:
    count}}``), carrying ``carried`` in their mappings' _meta, and a snapshot
    whose metadata is ``metadata``.
    """

    def __init__(self, houses=None, carried=None, metadata=None):
        self.houses, self.asked = houses or {}, []
        outer = self

        class Snapshots:
            @staticmethod
            def get(repository, snapshot):
                outer.asked.append((repository, snapshot))
                return {'snapshots': [{'snapshot': snapshot, 'metadata': metadata}]}

        class Indices:
            @staticmethod
            def get_mapping(index):
                outer.asked.append(('mapping', index))
                return {name: {'mappings': {'_meta': {'registries': held}} if held else {}}
                        for name, held in (carried or {}).items()}

        self.snapshot, self.indices = Snapshots(), Indices()

    def search(self, index, body):
        self.asked.append((index, body['aggs']['registries']['terms']['field']))
        return {'aggregations': {'registries': {'buckets': [
            {'key': code, 'doc_count': sum(by_index.values()),
             'indexes': {'buckets': [{'key': name, 'doc_count': n} for name, n in by_index.items()]}}
            for code, by_index in self.houses.items()]}}}


class TestTheExport:
    INDEXES = ['locations-addresses-fi-1', 'locations-places-fi-1']

    def test_says_which_registers_its_houses_come_from_and_of_when(self):
        from django_osm_locations.registries import exported_registries

        client = FakeSearch({'RYHTI': {'locations-addresses-fi-1': 1094393}, 'PRG': {'locations-addresses-fi-1': 3}},
                            carried={'locations-addresses-fi-1': {'RYHTI': {'data_date': '2026-12-29'}},
                                     'locations-places-fi-1': {'RYHTI': {'data_date': '2026-12-29'}}})
        assert exported_registries(self.INDEXES, client) == {
            'RYHTI': {'houses': 1094393, 'data_date': '2026-12-29'},
            'PRG': {'houses': 3, 'data_date': None}}
        assert client.asked[0] == ('locations-addresses-fi-1,locations-places-fi-1', 'registry')

    def test_by_the_indexes_holding_its_houses_not_another(self):
        from django_osm_locations.registries import exported_registries

        client = FakeSearch({'RYHTI': {'locations-addresses-fi-1': 5}},
                            carried={'locations-places-fi-1': {'RYHTI': {'data_date': '2026-12-31'}}})
        assert exported_registries(self.INDEXES, client) == {'RYHTI': {'houses': 5, 'data_date': None}}

    def test_and_with_none_where_they_carry_two(self):
        from django_osm_locations.registries import exported_registries

        client = FakeSearch({'RYHTI': {'locations-addresses-fi-1': 5, 'locations-addresses-fi-2': 5}},
                            carried={'locations-addresses-fi-1': {'RYHTI': {'data_date': '2026-12-29'}},
                                     'locations-addresses-fi-2': {'RYHTI': {'data_date': '2026-12-31'}}})
        assert exported_registries(self.INDEXES, client)['RYHTI']['data_date'] is None

    def test_and_says_none_where_it_holds_none(self):
        from django_osm_locations.registries import exported_registries

        client = FakeSearch()
        assert exported_registries(['locations-addresses-se-1'], client) == {}
        assert [asked for asked in client.asked if asked[0] == 'mapping'] == []

    def test_puts_it_in_the_snapshot(self):
        from django_osm_locations.registries import snapshot_registries

        held = {'RYHTI': {'houses': 5, 'data_date': '2026-12-29'}}
        client = FakeSearch(metadata={'version': '0.4.28', 'registries': held})
        assert snapshot_registries('fi', 'fi-2026-12-30', client=client) == held
        assert client.asked == [('locations-fi', 'fi-2026-12-30')]

    def test_which_an_earlier_one_did_not(self):
        from django_osm_locations.registries import snapshot_registries

        assert snapshot_registries('fi', 'fi-2026-12-20', client=FakeSearch(metadata={'version': '0.4.27'})) is None
        assert snapshot_registries('fi', 'fi-2026-12-20', client=FakeSearch(metadata=None)) is None


RYHTI_HELD = {'RYHTI': {'houses': 1094393, 'data_date': '2026-12-29'}}


class TestTheNotice:
    def test_of_a_pack_without_registers_osms_alone(self):
        from django_osm_locations.registries import notice

        text = notice('se', 'se-2026-12-30')
        assert text.startswith('se-2026-12-30: a pack of django-osm-locations')
        assert 'Open Database License (ODbL) 1.0' in text and 'were added from' not in text

    def test_names_each_register_as_its_licence_asks(self):
        from django_osm_locations.registries import notice

        text = notice('fi', 'fi-2026-12-30', RYHTI_HELD)
        for line in ('Credit: Lähde: Syke Ryhti',
                     'Licence: Creative Commons Attribution 4.0 International (CC BY 4.0), '
                     'https://creativecommons.org/licenses/by/4.0/',
                     'Data: ' + Ryhti.url, 'Data as of: 2026-12-29', 'one point for each address'):
            assert line in text

    def test_none_its_houses_do_not_come_from(self):
        from django_osm_locations.registries import credited, notice

        assert 'were added from' not in notice('fi', 'fi-2026-12-30', {})
        assert credited('fi', {}) == ''

    def test_by_its_country_without_a_date_where_its_snapshot_says_nothing(self):
        from django_osm_locations.registries import credited, notice

        text = notice('fi', 'fi-2026-12-20')
        assert 'Credit: Lähde: Syke Ryhti' in text and 'Data as of' not in text
        assert credited('fi') == credited('fi', RYHTI_HELD)
        assert 'Credit: PRG, GUGiK' in notice('pl', 'pl-2026-12-30')

    def test_and_none_made_where_its_licence_asks_for_a_date(self, monkeypatch):
        from django_osm_locations.registries import NoticeError, notice

        monkeypatch.setattr(Ryhti, 'needs_date', True)
        with pytest.raises(NoticeError, match='Syke Ryhti.*fi-2026-12-30 does not say.*Export it again'):
            notice('fi', 'fi-2026-12-30')
        with pytest.raises(NoticeError, match='Syke Ryhti.*locations_add_registry_addresses finland'):
            notice('fi', 'fi-2026-12-30', {'RYHTI': {'houses': 5}})
        with pytest.raises(NoticeError, match='fi-2026-12-30 gives none'):
            notice('fi', 'fi-2026-12-30', {'RYHTI': {'houses': 5, 'data_date': None}})
        assert 'Data as of: 2026-12-29' in notice('fi', 'fi-2026-12-30', RYHTI_HELD)

    def test_nor_of_a_register_this_code_does_not_know(self):
        from django_osm_locations.registries import NoticeError, notice

        with pytest.raises(NoticeError, match='NO-SUCH-REGISTER'):
            notice('at', 'at-2027-01-10', {'NO-SUCH-REGISTER': {'houses': 5, 'data_date': '2027-01-02'}})


def test_the_batch_read_ahead_is_let_go_of_once_read():
    from django_osm_locations.registries.points import _Resumed

    rest = iter([['b']])
    resumed = _Resumed(['a'], rest)
    assert next(resumed) == ['a'] and resumed.first is None
    assert list(resumed) == [['b']]
