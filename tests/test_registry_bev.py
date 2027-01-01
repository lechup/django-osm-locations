"""
Austria's register of addresses (BEV's address register, of a reference
date) beside OSM's: its tables read, its points from three zones of MGI into
one, parcels and numbers beside another's left out, and credited with its
reference date as BEV asks.
"""
import csv
import io
import os
import zipfile
import zlib
from datetime import date

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon

from django_osm_locations.registries import RegistryError
from django_osm_locations.registries.bev import Bev, number_of

ADDRESS = ('ADRCD;GKZ;OKZ;PLZ;SKZ;ZAEHLSPRENGEL;HAUSNRTEXT;HAUSNRZAHL1;HAUSNRBUCHSTABE1;HAUSNRVERBINDUNG1;'
           'HAUSNRZAHL2;HAUSNRBUCHSTABE2;HAUSNRBEREICH;HNR_ADR_ZUSAMMEN;GNRADRESSE;HOFNAME;RW;HW;EPSG;'
           'QUELLADRESSE;BESTIMMUNGSART').split(';')
STREET = 'SKZ;STRASSENNAME;STRASSENNAMENZUSATZ;SZUSADRBEST;GKZ;ZUSTELLORT;ZUSTELLORT_ID'.split(';')
MUNICIPALITY = ['GKZ', 'GEMEINDENAME']
#: (SKZ, its name, its Gemeinde, the name beside it, whether that is part of the address)
STREETS = [
    ('000001', 'Josef Stanislaus Albach-Gasse', '10101', '', '0'), ('000002', 'Hauptstraße', '10101', '', '0'),
    ('100001', 'Herrengasse', '60101', '', '0'), ('200001', 'Getreidegasse', '50101', '', '0'),
    ('300001', 'Maria-Theresien-Straße', '70101', '', '0'), ('400001', 'Unterpurkla', '62347', '', '0'),
    # a Gemeinde's two Hauptstraßen, of two of its villages, whose names are part of their addresses;
    # and a street whose name beside it is not
    ('111451', 'Hauptstraße', '10408', 'Neusiedl', '1'), ('115729', 'Hauptstraße', '10408', 'Limbach', '1'),
    ('111452', 'Kirchengasse', '10408', 'Neusiedl', '0'),
]
MUNICIPALITIES = [('10101', 'Eisenstadt'), ('60101', 'Graz'), ('50101', 'Salzburg'), ('70101', 'Innsbruck'),
                  ('62347', 'Halbenrain'), ('10408', 'Güssing')]
#: Eisenstadt's Hauptstraße and Graz's Herrengasse (M34), Salzburg's
#: Getreidegasse (M31), Innsbruck's Maria-Theresien-Straße (M28), and a
#: village of Styria whose streets are its name.
EISENSTADT, GRAZ, SALZBURG, INNSBRUCK, PURKLA, GUSSING = (
    (16.5239, 47.8470), (15.4391, 47.0712), (13.0433, 47.7999), (11.3946, 47.2660), (15.9317, 46.7211),
    (16.3247, 47.0577))
ZONE_OF = {EISENSTADT: '31256', GRAZ: '31256', SALZBURG: '31255', INNSBRUCK: '31254', PURKLA: '31256'}
DATE = ('BEV - Bundesamt für Eich- und Vermessungswesen\r\n\r\nProdukt: Adresse Relationale Tabellen - '
        'Stichtagsdaten\r\n\r\nAktualitätsstand (Stichtag) der enthaltenen Daten: 01.10.2026\r\n\r\nwww.bev.gv.at')


def in_zone(at, zone):
    point = Point(*at, srid=4326)
    point.transform(int(zone))
    return point.x, point.y


def in_lambert(at):
    point = Point(*at, srid=4326)
    point.transform(31287)
    return point.x, point.y


def east(origin, metres):
    # a degree of longitude at 47° north is 75.8 km
    return origin[0] + metres / 75800.0, origin[1]


def row(street, number, at, code=5151833, postcode='7000', municipality='10101', text='', parcel='0', zone=None):
    """A line of ADRESSE.csv, as BEV writes it, of its street's code (STREETS)."""
    zone = zone or (ZONE_OF.get(at, '31256') if at else '31256')
    x, y = ('{:.2f}'.format(v) for v in in_zone(at, zone)) if at else ('', '')
    values = {
        'ADRCD': str(code), 'GKZ': municipality, 'OKZ': '00001', 'PLZ': postcode, 'SKZ': street,
        'ZAEHLSPRENGEL': municipality + '000', 'HAUSNRTEXT': text, 'HAUSNRBEREICH': 'keine Angabe',
        'HNR_ADR_ZUSAMMEN': number, 'GNRADRESSE': parcel, 'RW': x, 'HW': y, 'EPSG': zone,
        'QUELLADRESSE': 'G', 'BESTIMMUNGSART': 'Q',
    }
    return [values.get(name, '') for name in ADDRESS]


def csv_text(header, rows):
    text = io.StringIO()
    writer = csv.writer(text, delimiter=';', lineterminator='\r\n')
    writer.writerow(header)
    writer.writerows(rows)
    return text.getvalue()


def tables(rows, address=ADDRESS):
    return {
        'ADRESSE.csv': csv_text(address, rows).encode('utf-8'),
        'STRASSE.csv': csv_text(STREET, [(code, name, beside, flag, gkz, '', '')
                                         for code, name, gkz, beside, flag in STREETS]).encode('utf-8'),
        'GEMEINDE.csv': csv_text(MUNICIPALITY, MUNICIPALITIES).encode('utf-8'),
        'ORTSCHAFT.csv': csv_text(['GKZ', 'OKZ', 'ORTSNAME'], []).encode('utf-8'),
        'Aktualitaetsstand.txt': DATE.encode('cp1252'),
    }


def write_register(directory, rows, members=None, compression=zipfile.ZIP_DEFLATED, name='bev.zip'):
    """A zip as BEV publishes it, of ``rows``, or of its ``members``."""
    path = os.path.join(str(directory), name)
    with zipfile.ZipFile(path, 'w', compression) as archive:
        for member, data in (tables(rows) if members is None else members).items():
            archive.writestr(zipfile.ZipInfo(member, date_time=(2026, 10, 2, 12, 6, 34)), data)
    return path


def read(path):
    return [point for rows in Bev.points(path, say=lambda *a: None) for point in rows]


class TestItsNumbers:
    @pytest.mark.parametrize('number,found', [('12 - 14', '12-14'), ('12-14', '12-14'), ('3a', '3a'),
                                              (' 7 ', '7'), ('9 - 9a', '9-9a')])
    def test_as_osm_writes_them(self, number, found):
        assert number_of(number) == found


class TestItsFile:
    def test_read_as_points_in_one_system_of_metres(self, tmp_path):
        path = write_register(tmp_path, [row('000001', '4', EISENSTADT)])
        (point,) = read(path)
        rid, number, postcode, street, named, street_id, settlement, settlement_id, x, y = point
        assert (rid, number, postcode, street, named, street_id, settlement, settlement_id) == (
            'BEV:5151833', '4', '7000', 'Josef Stanislaus Albach-Gasse', 'Josef Stanislaus Albach-Gasse', '000001',
            'Eisenstadt', '10101')
        assert (x, y) == pytest.approx(in_lambert(EISENSTADT), abs=0.05)

    def test_of_each_zone(self, tmp_path):
        places = [(GRAZ, '100001', '60101'), (SALZBURG, '200001', '50101'), (INNSBRUCK, '300001', '70101')]
        path = write_register(tmp_path, [row(street, '1', at, code=n, municipality=gkz)
                                         for n, (at, street, gkz) in enumerate(places, 1)])
        points = read(path)
        assert [point[6] for point in points] == ['Graz', 'Salzburg', 'Innsbruck']
        for point, (at, _, _) in zip(points, places):
            assert (point[8], point[9]) == pytest.approx(in_lambert(at), abs=0.05)

    def test_in_the_village_where_its_name_is_part_of_the_address(self, tmp_path):
        """Not as two Hauptstraße 5 of one Gemeinde."""
        path = write_register(tmp_path, [
            row('111451', '5', GUSSING, code=1, municipality='10408'),
            row('115729', '5', east(GUSSING, 2500), code=2, municipality='10408'),
            row('111452', '2', GUSSING, code=3, municipality='10408'),
        ])
        assert [(point[3], point[1], point[6]) for point in read(path)] == [
            ('Hauptstraße', '5', 'Neusiedl'), ('Hauptstraße', '5', 'Limbach'), ('Kirchengasse', '2', 'Güssing')]

    def test_a_range_as_osm_writes_it(self, tmp_path):
        (point,) = read(write_register(tmp_path, [row('000002', '12 - 14', EISENSTADT)]))
        assert point[1] == '12-14'

    def test_leaves_out_and_counts_what_it_does_not_add(self, tmp_path):
        said = []
        far = row('000002', '8', EISENSTADT)
        # no point PROJ could project, which would fail its zone's others with it
        far[ADDRESS.index('RW')] = '1e300'
        path = write_register(tmp_path, [
            row('000002', 'GNR 480/3', EISENSTADT, parcel='1'),
            row('000002', 'neben 1', EISENSTADT, text='neben'),
            row('000002', 'Parz.', EISENSTADT),
            row('999999', '3', EISENSTADT),
            row('000002', '5', None),
            row('000002', '6', EISENSTADT, zone='4326'),
            row('000002', '7', EISENSTADT),
            far,
        ])
        points = [point for rows in Bev.points(path, say=said.append) for point in rows]
        assert [point[1] for point in points] == ['7']
        assert said == ['  1 points of a parcel left out', "  1 points beside another's number left out",
                        '  2 points with no number or street left out', '  1 points with no position left out',
                        '  1 points in another coordinate system left out', '  1 points outside its zone left out']

    def test_a_batch_at_a_time(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Bev, 'BATCH', 2)
        path = write_register(tmp_path, [row('000002', str(n), EISENSTADT, code=n) for n in range(1, 6)])
        assert [len(rows) for rows in Bev.points(path, say=lambda *a: None)] == [2, 2, 1]
        assert [point[0] for point in read(path)] == ['BEV:{}'.format(n) for n in range(1, 6)]


class TestItsFileIsChecked:
    def test_as_bev_writes_it(self, tmp_path):
        Bev.check_download(write_register(tmp_path, [row('000002', '1', EISENSTADT)]))

    def test_not_a_zip_is_no_register(self, tmp_path):
        path = tmp_path / 'bev.zip'
        path.write_text('<html>Service Unavailable</html>')
        with pytest.raises(RegistryError, match='cannot be read'):
            Bev.check(str(path))

    def test_nor_one_without_its_streets(self, tmp_path):
        members = tables([row('000002', '1', EISENSTADT)])
        del members['STRASSE.csv']
        with pytest.raises(RegistryError, match='cannot be read'):
            Bev.check(write_register(tmp_path, [], members=members))

    def test_nor_one_without_its_columns(self, tmp_path):
        members = tables([], address=[name for name in ADDRESS if name != 'GNRADRESSE'])
        with pytest.raises(RegistryError, match='GNRADRESSE'):
            Bev.check(write_register(tmp_path, [], members=members))

    @pytest.mark.parametrize('text', [b'BEV\r\n\r\nwww.bev.gv.at', b'Stichtag: 2027-04-01', None])
    def test_but_one_that_gives_no_reference_date_is_one(self, tmp_path, settings, text):
        """Imported with none noted, and no pack made of it (needs_date): not no import."""
        # where it replaces no file
        settings.LOCATIONS_DATA_DIR = str(tmp_path / 'data')
        members = tables([row('000002', '1', EISENSTADT)])
        if text is None:
            del members['Aktualitaetsstand.txt']
        else:
            members['Aktualitaetsstand.txt'] = text
        path = write_register(tmp_path, [], members=members)
        Bev.check_download(path)
        assert Bev.edition_date(path, say=lambda *a: None) is None

    def test_nor_one_whose_streets_are_not_in_utf_8(self, tmp_path):
        members = tables([row('000002', '1', EISENSTADT)])
        members['STRASSE.csv'] = members['STRASSE.csv'].decode('utf-8').encode('cp1252')
        with pytest.raises(RegistryError, match='cannot be read'):
            Bev.check(write_register(tmp_path, [], members=members))

    def test_nor_a_download_whose_addresses_are_not_in_utf_8_further_on(self, tmp_path):
        rows = [row('000002', str(n), EISENSTADT, code=n) for n in range(1, 3001)]
        members = tables(rows)
        members['ADRESSE.csv'] = members['ADRESSE.csv'].replace(b';2999;0;', b';2999\xdf;0;')
        path = write_register(tmp_path, [], members=members)
        Bev.check(path)
        with pytest.raises(RegistryError, match='cannot be read whole'):
            Bev.check_download(path)

    def test_nor_one_of_its_header_alone(self, tmp_path):
        with pytest.raises(RegistryError, match='none of the first 0 points'):
            Bev.check(write_register(tmp_path, []))

    def test_nor_one_in_degrees(self, tmp_path):
        line = row('000002', '1', EISENSTADT)
        line[ADDRESS.index('RW')], line[ADDRESS.index('HW')], line[ADDRESS.index('EPSG')] = '16.5239', '47.847', '4326'
        with pytest.raises(RegistryError, match='EPSG:31254'):
            Bev.check(write_register(tmp_path, [line]))

    def test_but_one_whose_first_points_are_partly_without_a_position(self, tmp_path):
        Bev.check(write_register(tmp_path, [row('000002', '1', None), row('000002', '3', EISENSTADT)]))

    def test_nor_read_where_it_is_broken(self, tmp_path):
        rows = [row('000002', str(n), EISENSTADT, code=n) for n in range(1, 3001)]
        path = write_register(tmp_path, rows, compression=zipfile.ZIP_STORED)
        with open(path, 'r+b') as file:
            data = file.read()
            # a number of a late row, the zip's CRC no longer its
            file.seek(data.index(b';2999;0;'))
            file.write(b';2998;0;')
        Bev.check(path)
        with pytest.raises(RegistryError, match='cannot be read'):
            read(path)
        with pytest.raises(RegistryError, match='cannot be read whole'):
            Bev.check_download(path)

    def test_a_download_without_its_date_replaces_nothing(self, tmp_path, settings, monkeypatch):
        """The file before gives its date, which a pack's credit needs: the first is taken without."""
        settings.LOCATIONS_DATA_DIR = str(tmp_path / 'data')
        os.makedirs(os.path.dirname(Bev.path()))
        members = tables([row('000002', '1', EISENSTADT)])
        del members['Aktualitaetsstand.txt']
        undated = open(write_register(tmp_path, [], members=members, name='undated.zip'), 'rb').read()

        def download(url, path, say, data_dir):
            with open(path, 'wb') as file:
                file.write(undated)

        from django_osm_locations.utils import download as downloads
        monkeypatch.setattr(downloads, 'download_extract', download)
        assert Bev.ensure(say=lambda *a: None) == Bev.path()
        assert Bev.edition_date(Bev.path(), say=lambda *a: None) is None

        os.replace(write_register(tmp_path, [row('000002', '1', EISENSTADT)]), Bev.path())
        before = open(Bev.path(), 'rb').read()
        with pytest.raises(RegistryError, match='gives no reference date.*is kept'):
            Bev.ensure(update=True, say=lambda *a: None)
        assert open(Bev.path(), 'rb').read() == before
        assert not os.path.exists(Bev.path() + '.new')

    def test_a_download_cut_off_replaces_nothing(self, tmp_path, settings, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path / 'data')
        os.makedirs(os.path.dirname(Bev.path()))
        whole = write_register(tmp_path, [row('000002', str(n), EISENSTADT, code=n) for n in range(1, 3000)])
        os.replace(whole, Bev.path())
        before = open(Bev.path(), 'rb').read()

        def download(url, path, say, data_dir):
            with open(path, 'wb') as file:
                file.write(before[:len(before) // 2])

        from django_osm_locations.utils import download as downloads
        monkeypatch.setattr(downloads, 'download_extract', download)
        with pytest.raises(RegistryError, match='is kept'):
            Bev.ensure(update=True, say=lambda *a: None)
        assert open(Bev.path(), 'rb').read() == before
        assert not os.path.exists(Bev.path() + '.new')


class TestItsDate:
    def test_the_reference_date_it_gives(self, tmp_path):
        assert Bev.data_date(write_register(tmp_path, [])) == date(2026, 10, 1)

    def test_and_not_another_date_after_the_products_name(self, tmp_path):
        members = tables([])
        members['Aktualitaetsstand.txt'] = DATE.replace(
            'Stichtagsdaten\r\n', 'Stichtagsdaten\r\nErstellt am: 03.10.2026\r\n').encode('cp1252')
        assert Bev.data_date(write_register(tmp_path, [], members=members)) == date(2026, 10, 1)

    def test_and_none_where_it_gives_none(self, tmp_path):
        """Not the day it was downloaded, which its credit would give as its reference date."""
        members = tables([])
        members['Aktualitaetsstand.txt'] = b'BEV'
        said = []
        assert Bev.edition_date(write_register(tmp_path, [], members=members), say=said.append) is None
        assert 'cannot be told' in said[0]

    def test_in_its_credit(self):
        assert Bev.credit_of(date(2026, 10, 1)) == '© Österreichisches Adressregister, Stichtagsdaten vom 01.10.2026'
        assert Bev.credit_of(None) == '© Österreichisches Adressregister'


class TestTheCountry:
    def test_has_it(self):
        from django_osm_locations.management.commands.importers.austria import AustriaImporter

        assert AustriaImporter.registries == (Bev,)

    def test_its_release_notes_credit_it_with_its_date(self):
        from django_osm_locations.registries import credited

        assert credited('at', {'BEV': {'houses': 276685, 'data_date': '2026-10-01'}}) == (
            'Addresses OSM does not have from BEV, Österreichisches Adressregister ("© Österreichisches '
            'Adressregister, Stichtagsdaten vom 01.10.2026"): {}.'.format(Bev.url))

    def test_its_notice_credits_it_as_bev_asks(self):
        from django_osm_locations.registries import notice

        text = notice('at', 'at-2027-01-05', {'BEV': {'houses': 276685, 'data_date': '2026-10-01'}})
        for line in ('Credit: © Österreichisches Adressregister, Stichtagsdaten vom 01.10.2026',
                     'Licence: Creative Commons Attribution 4.0 International (CC BY 4.0), '
                     'https://creativecommons.org/licenses/by/4.0/',
                     'Data: ' + Bev.url, 'Data as of: 2026-10-01', 'not those of a parcel'):
            assert line in text

    def test_and_no_notice_without_its_date(self):
        from django_osm_locations.registries import NoticeError, notice

        with pytest.raises(NoticeError, match='at-2027-01-05 gives none'):
            notice('at', 'at-2027-01-05', {'BEV': {'houses': 5, 'data_date': None}})

    def test_nor_of_a_snapshot_that_does_not_say_which_registers_it_holds(self):
        """Exported before 0.4.28: again, which says so, it is packed."""
        from django_osm_locations.registries import NoticeError, notice

        with pytest.raises(NoticeError, match='at-2026-12-20 does not say.*Export it again'):
            notice('at', 'at-2026-12-20')
        assert 'were added from' not in notice('at', 'at-2026-12-20', {})


@pytest.fixture
def importer(db):
    from django_osm_locations.management.commands.importers.austria import AustriaImporter
    from django_osm_locations.models import Country

    Country.objects.get_or_create(iso2='AT', iso3='AUT', un=40, defaults={'name': 'Österreich', 'slug': 'osterreich'})
    Country.objects.filter(iso2='AT').update(slug='osterreich')
    importer = AustriaImporter('osterreich', None, show_progress=False)
    border = MultiPolygon(Polygon(((9.5, 46.3), (17.2, 46.3), (17.2, 49.1), (9.5, 49.1), (9.5, 46.3))))
    importer.country_border, importer.country_boundary = border, border.prepared
    return importer


def osm(number, at, street, settlement, postcode=''):
    from django_osm_locations.models import Address

    return Address.objects.create(
        name='{} {}'.format(street or settlement, number), house_number=number, street_name=street,
        settlement_name=settlement, postcode=postcode, center=Point(*at, srid=4326),
        node_osm_id=zlib.crc32('{}|{}|{}'.format(street, number, settlement).encode()))


@pytest.fixture
def world(importer, tmp_path):
    houses = {
        'hauptstrasse 1': osm('1', EISENSTADT, 'Hauptstraße', 'Eisenstadt'),
        'herrengasse 3': osm('3', GRAZ, 'Herrengasse', 'Graz', postcode='8010'),
        'maria-theresien-strasse 5': osm('5', INNSBRUCK, 'Maria-Theresien-Straße', 'Innsbruck', postcode='6020'),
        # a house of a village OSM names by its place
        'unterpurkla 12': osm('12', PURKLA, '', 'Unterpurkla'),
    }
    path = write_register(tmp_path, [
        # OSM's houses, a few metres off
        row('000002', '1', east(EISENSTADT, 4), code=1),
        row('100001', '3', east(GRAZ, 6), code=2, postcode='8010', municipality='60101'),
        row('300001', '5', east(INNSBRUCK, 3), code=3, postcode='6020', municipality='70101', zone='31254'),
        row('400001', '12', east(PURKLA, 20), code=4, postcode='8492', municipality='62347'),
        # what OSM has not: on a street OSM has houses of, and has not
        row('000002', '3', east(EISENSTADT, 60), code=5),
        row('200001', '9', SALZBURG, code=6, postcode='5020', municipality='50101'),
        row('111451', '5', GUSSING, code=9, postcode='7540', municipality='10408'),
        row('115729', '5', east(GUSSING, 2500), code=10, postcode='7540', municipality='10408'),
        # a parcel's, and one beside another's number
        row('000002', 'GNR 480/3', east(EISENSTADT, 200), code=7, parcel='1'),
        row('000002', 'neben 1', east(EISENSTADT, 10), code=8, text='neben'),
    ])
    added = Bev.add_addresses(importer, say=lambda *a: None, points=Bev.points(path, say=lambda *a: None))
    return houses, added, path


def registered():
    from django_osm_locations.models import Address
    return {(a.street_name, a.house_number, a.settlement_name): a
            for a in Address.objects.filter(registry_id__startswith='BEV:')}


@pytest.mark.django_db
class TestTheImport:
    def test_adds_what_osm_has_not(self, world):
        _, added, _ = world
        assert added == 4
        assert sorted(registered()) == [('Getreidegasse', '9', 'Salzburg'), ('Hauptstraße', '3', 'Eisenstadt'),
                                        ('Hauptstraße', '5', 'Limbach'), ('Hauptstraße', '5', 'Neusiedl')]

    def test_in_its_gemeinde_and_by_its_code(self, world):
        house = registered()[('Getreidegasse', '9', 'Salzburg')]
        assert (house.name, house.settlement_name, house.postcode) == ('Getreidegasse 9', 'Salzburg', '5020')
        assert house.registry_id == 'BEV:6'
        # where it is, within a metre, read from its zone and back
        assert house.center.distance(Point(*SALZBURG, srid=4326)) * 75800 < 1

    def test_each_in_its_village_where_one_gemeinde_has_two_streets_of_one_name(self, world):
        from django_osm_locations.models import Address

        found = Address.objects.filter(registry_id__in=['BEV:9', 'BEV:10']).order_by('registry_id')
        assert [(a.registry_id, a.name, a.settlement_name) for a in found] == [
            ('BEV:10', 'Hauptstraße 5', 'Limbach'), ('BEV:9', 'Hauptstraße 5', 'Neusiedl')]

    def test_gives_its_postcode_to_osms_house_without_one(self, world):
        from django_osm_locations.models import Address

        houses, _, _ = world
        found = {key: Address.objects.get(pk=house.pk) for key, house in houses.items()}
        assert (found['hauptstrasse 1'].postcode, found['hauptstrasse 1'].postcode_registry) == ('7000', 'BEV')
        assert (found['herrengasse 3'].postcode, found['herrengasse 3'].postcode_registry) == ('8010', '')

    def test_again_rewrites_what_it_added_in_place(self, world, importer):
        _, _, path = world
        before = {key: a.pk for key, a in registered().items()}
        assert Bev.add_addresses(importer, say=lambda *a: None, points=Bev.points(path, say=lambda *a: None)) == 4
        assert {key: a.pk for key, a in registered().items()} == before


class TestItsIds:
    def test_told_apart_in_a_slug_by_its_code_whole(self):
        from django_osm_locations.registries import registry_token

        assert registry_token('BEV:5151833') == 'bev-5151833'
