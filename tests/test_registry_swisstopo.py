"""
Switzerland's and Liechtenstein's registers of addresses (swisstopo's
directory of building addresses) beside OSM's: their files read, a house
paired by either language of its street, sub-numbers left out, and named.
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
from django_osm_locations.registries.swisstopo import (
    LiechtensteinBuildingAddresses, SwissBuildingAddresses, postcode_and_town, registry_id,
)

Swiss, Liechtenstein = SwissBuildingAddresses, LiechtensteinBuildingAddresses

HEADER = ('ADR_EGAID;STR_ESID;BDG_EGID;ADR_EDID;STN_LABEL;ADR_NUMBER;BDG_CATEGORY;BDG_NAME;ZIP_LABEL;COM_FOSNR;'
          'COM_NAME;COM_CANTON;ADR_STATUS;ADR_OFFICIAL;ADR_MODIFIED;ADR_EASTING;ADR_NORTHING').split(';')
MEMBER = 'amtliches-gebaeudeadressverzeichnis_ch_2056.csv'

#: Biel/Bienne's Zentralplatz, Basel's Marktplatz, and Mauren's church.
BIEL, BASEL, MAUREN = (7.2474, 47.1368), (7.5886, 47.5582), (9.5440, 47.2196)


def in_metres(lon, lat):
    point = Point(lon, lat, srid=4326)
    point.transform(2056)
    return point.x, point.y


def east(origin, metres):
    # a degree of longitude at 47° north is 75.8 km
    return origin[0] + metres / 75800.0, origin[1]


def row(street, number, at, egaid=102435015, status='real', label='2502 Biel/Bienne', esid='10025912',
        fosnr='371'):
    """A line of the directory, as swisstopo writes it."""
    x, y = in_metres(*at) if at else ('', '')
    values = {
        'ADR_EGAID': str(egaid), 'STR_ESID': esid, 'BDG_EGID': '243056020', 'ADR_EDID': '0',
        'STN_LABEL': street, 'ADR_NUMBER': number, 'BDG_CATEGORY': 'residential', 'ZIP_LABEL': label,
        'COM_FOSNR': fosnr, 'COM_NAME': 'Biel/Bienne', 'COM_CANTON': 'BE', 'ADR_STATUS': status,
        'ADR_OFFICIAL': 'true', 'ADR_MODIFIED': '23.07.2024', 'ADR_EASTING': str(x), 'ADR_NORTHING': str(y),
    }
    return [values.get(name, '') for name in HEADER]


def csv_text(rows, header=HEADER, bom=''):
    text = io.StringIO()
    writer = csv.writer(text, delimiter=';', lineterminator='\r\n')
    writer.writerow(header)
    writer.writerows(rows)
    return bom + text.getvalue()


def write_register(directory, rows, header=HEADER, made=(2026, 12, 29, 4, 44, 22), members=None, bom='',
                   compression=zipfile.ZIP_DEFLATED, name='register.csv.zip'):
    """A zip as swisstopo publishes it, of ``rows``: its one CSV, or ``members``."""
    path = os.path.join(str(directory), name)
    with zipfile.ZipFile(path, 'w', compression) as archive:
        for member, text in (members or {MEMBER: csv_text(rows, header, bom)}).items():
            archive.writestr(zipfile.ZipInfo(member, date_time=made), text.encode('utf-8'))
    return path


def read(path, register=Swiss):
    return [point for rows in register.points(path, say=lambda *a: None) for point in rows]


class TestItsIds:
    def test_its_egaid_in_hex(self):
        assert registry_id('SWISSTOPO', '102435015') == 'SWISSTOPO:61b08c7'

    def test_told_apart_in_a_slug_from_the_next_one(self):
        from django_osm_locations.registries import registry_token

        tokens = {registry_token(registry_id('SWISSTOPO', str(egaid))) for egaid in range(102435010, 102435030)}
        assert len(tokens) == 20
        # Liechtenstein's are the largest, of nine digits
        assert registry_token(registry_id('SWISSTOPO-LI', '299022569')) == 'swisstopo-li-11d2b8e9'

    def test_none_where_it_has_none(self):
        assert registry_id('SWISSTOPO', '') == registry_id('SWISSTOPO', 'x') == 'SWISSTOPO:'


class TestItsPostcodes:
    @pytest.mark.parametrize('label,found', [
        ('3084 Wabern', ('3084', 'Wabern')),
        ('2502 Biel/Bienne', ('2502', 'Biel/Bienne')),
        ('4153 Reinach BL', ('4153', 'Reinach BL')),
        ('Wabern', ('', 'Wabern')),
    ])
    def test_and_towns_of_its_label(self, label, found):
        assert postcode_and_town(label) == found


class TestItsFile:
    def test_read_as_points_in_its_metres(self, tmp_path):
        path = write_register(tmp_path, [row('Bahnhofstrasse', '14a', BASEL, label='4051 Basel', fosnr='2701')])
        (point,) = read(path)
        rid, number, postcode, street, named, street_id, settlement, settlement_id, x, y = point
        assert (rid, number, postcode, street, named, street_id, settlement, settlement_id) == (
            'SWISSTOPO:61b08c7', '14a', '4051', 'Bahnhofstrasse', 'Bahnhofstrasse', '10025912', 'Basel', '2701')
        assert (x, y) == pytest.approx(in_metres(*BASEL))

    def test_a_street_of_two_languages_by_both(self, tmp_path):
        (point,) = read(write_register(tmp_path, [row('Brüggstrasse / Route de Brügg', '3', BIEL)]))
        assert point[3] == point[4] == 'Brüggstrasse / Route de Brügg'
        assert Swiss.names(point[4]) == ['Brüggstrasse', 'Route de Brügg']
        assert point[6] == 'Biel/Bienne'

    def test_and_its_header_with_a_byte_order_mark(self, tmp_path):
        assert len(read(write_register(tmp_path, [row('Bahnhofstrasse', '1', BASEL)], bom='﻿'))) == 1

    def test_leaves_out_and_counts_what_it_does_not_add(self, tmp_path):
        said = []
        path = write_register(tmp_path, [
            row('Bahnhofstrasse', '9', BASEL, status='planned'),
            row('Bahnhofstrasse', '31.1', BASEL),
            row('Bahnhofstrasse', '1.199', BASEL),
            row('Bahnhofstrasse', '', BASEL),
            row('Bahnhofstrasse', '5', None),
            row('Bahnhofstrasse', '7', BASEL),
        ])
        points = [point for rows in Swiss.points(path, say=said.append) for point in rows]
        assert [point[1] for point in points] == ['7']
        assert said == ['  1 points planned left out', '  2 points of a sub-number left out',
                        '  1 points with no number or street left out', '  1 points with no position left out']

    def test_a_batch_at_a_time(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Swiss, 'BATCH', 2)
        path = write_register(tmp_path, [row('Bahnhofstrasse', str(n), BASEL, egaid=n) for n in range(1, 6)])
        assert [len(rows) for rows in Swiss.points(path, say=lambda *a: None)] == [2, 2, 1]

    def test_liechtensteins_towns_as_osm_names_them(self, tmp_path):
        path = write_register(tmp_path, [row('Auf Berg', '9', MAUREN, egaid=299002752, label='9493 Mauren FL')])
        (point,) = read(path, Liechtenstein)
        assert (point[0], point[2], point[6]) == ('SWISSTOPO-LI:11d26b80', '9493', 'Mauren')


class TestItsFileIsChecked:
    def test_as_swisstopo_writes_it(self, tmp_path):
        Swiss.check(write_register(tmp_path, [row('Bahnhofstrasse', '1', BASEL)]))

    def test_not_a_zip_is_no_register(self, tmp_path):
        path = tmp_path / 'register.csv.zip'
        path.write_text('<html>Service Unavailable</html>')
        with pytest.raises(RegistryError, match='cannot be read'):
            Swiss.check(str(path))

    def test_nor_one_of_two_files(self, tmp_path):
        text = csv_text([row('Bahnhofstrasse', '1', BASEL)])
        path = write_register(tmp_path, [], members={MEMBER: text, 'other.csv': text})
        with pytest.raises(RegistryError, match='2 CSV files'):
            Swiss.check(path)

    def test_nor_one_without_its_columns(self, tmp_path):
        path = write_register(tmp_path, [], header=[name for name in HEADER if name != 'ZIP_LABEL'])
        with pytest.raises(RegistryError, match='ZIP_LABEL'):
            Swiss.check(path)

    def test_nor_one_of_its_header_alone(self, tmp_path):
        with pytest.raises(RegistryError, match='none of the first 0 points'):
            Swiss.check_download(write_register(tmp_path, []))

    def test_nor_one_in_lv03(self, tmp_path):
        line = row('Bahnhofstrasse', '1', BASEL)
        for name, by in (('ADR_EASTING', 2_000_000), ('ADR_NORTHING', 1_000_000)):
            line[HEADER.index(name)] = str(float(line[HEADER.index(name)]) - by)
        with pytest.raises(RegistryError, match='LV95'):
            Swiss.check(write_register(tmp_path, [line]))

    def test_but_one_whose_first_points_are_partly_without_a_position(self, tmp_path):
        Swiss.check(write_register(tmp_path, [row('Bahnhofstrasse', '1', None), row('Bahnhofstrasse', '3', BASEL)]))

    def test_nor_read_where_it_is_broken(self, tmp_path):
        rows = [row('Bahnhofstrasse', str(n), BASEL, egaid=n) for n in range(1, 3001)]
        path = write_register(tmp_path, rows, compression=zipfile.ZIP_STORED)
        with open(path, 'r+b') as file:
            data = file.read()
            # a number of a late row, the zip's CRC no longer its
            file.seek(data.index(b';Bahnhofstrasse;2999;'))
            file.write(b';Bahnhofstrasse;2998;')
        Swiss.check(path)
        with pytest.raises(RegistryError, match='cannot be read'):
            read(path)
        # which a download is unpacked whole to find, before it replaces the file that worked
        with pytest.raises(RegistryError, match='cannot be read whole'):
            Swiss.check_download(path)

    def test_a_download_whole_is_one(self, tmp_path):
        Swiss.check_download(write_register(tmp_path, [row('Bahnhofstrasse', '1', BASEL)]))

    def test_a_download_cut_off_replaces_nothing(self, tmp_path, settings, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path / 'data')
        os.makedirs(os.path.dirname(Swiss.path()))
        whole = write_register(tmp_path, [row('Bahnhofstrasse', str(n), BASEL, egaid=n) for n in range(1, 3000)])
        os.replace(whole, Swiss.path())
        before = open(Swiss.path(), 'rb').read()

        def download(url, path, say, data_dir):
            with open(path, 'wb') as file:
                file.write(before[:len(before) // 2])

        from django_osm_locations.utils import download as downloads
        monkeypatch.setattr(downloads, 'download_extract', download)
        with pytest.raises(RegistryError, match='is kept'):
            Swiss.ensure(update=True, say=lambda *a: None)
        assert open(Swiss.path(), 'rb').read() == before
        assert not os.path.exists(Swiss.path() + '.new')


class TestItsDate:
    def test_the_day_swisstopo_made_it(self, tmp_path):
        assert Swiss.data_date(write_register(tmp_path, [])) == date(2026, 12, 29)

    def test_or_the_day_it_was_downloaded(self, tmp_path):
        from datetime import datetime, timezone

        path = write_register(tmp_path, [], made=(1980, 1, 1, 0, 0, 0))
        when = datetime(2026, 12, 30, 2, tzinfo=timezone.utc).timestamp()
        os.utime(path, (when, when))
        assert Swiss.data_date(path) == date(2026, 12, 30)


class TestItsStreetsNames:
    @pytest.mark.parametrize('osm', ['Brüggstrasse', 'Route de Brügg', 'Brüggstrasse / Route de Brügg'])
    def test_osms_in_either_language_can_be_its_own(self, osm):
        assert Swiss.compatible('Brüggstrasse / Route de Brügg', osm)

    def test_but_not_the_street_besides(self):
        assert not Swiss.compatible('Brüggstrasse / Route de Brügg', 'Hohlenweg')


class TestTheCountries:
    def test_have_them(self):
        from django_osm_locations.management.commands.importers.liechtenstein import LiechtensteinImporter
        from django_osm_locations.management.commands.importers.switzerland import SwitzerlandImporter

        assert SwitzerlandImporter.registries == (Swiss,)
        assert LiechtensteinImporter.registries == (Liechtenstein,)

    def test_their_release_notes_name_them(self):
        from django_osm_locations.registries import credited

        assert credited('ch') == 'Addresses OSM does not have from swisstopo: {}.'.format(Swiss.url)
        assert credited('li') == ('Addresses OSM does not have from Amt für Tiefbau und Geoinformation, '
                                  'Liechtenstein, by swisstopo: {}.'.format(Liechtenstein.url))

    def test_their_notice_credits_swisstopo_as_its_terms_ask(self):
        from django_osm_locations.registries import notice

        text = notice('ch', 'ch-2027-01-02', {'SWISSTOPO': {'houses': 341415, 'data_date': '2026-12-29'}})
        for line in ('Credit: Federal Office of Topography swisstopo',
                     'Licence: Terms of use for free geodata and geoservices (OGD) from swisstopo, '
                     'https://www.swisstopo.admin.ch/ogd-conditions',
                     'Data: ' + Swiss.url, 'Data as of: 2026-12-29', 'not those planned nor the sub-numbers'):
            assert line in text
        text = notice('li', 'li-2027-01-02', {'SWISSTOPO-LI': {'houses': 516, 'data_date': '2026-12-29'}})
        assert ('Credit: Federal Office of Topography swisstopo; Amt für Tiefbau und Geoinformation, '
                'Fürstentum Liechtenstein') in text


@pytest.fixture
def importer(db):
    from django_osm_locations.management.commands.importers.switzerland import SwitzerlandImporter
    from django_osm_locations.models import Country

    slug = 'schweiz-suisse-svizzera-svizra'
    Country.objects.get_or_create(iso2='CH', iso3='CHE', un=756, defaults={'name': 'Schweiz', 'slug': slug})
    Country.objects.filter(iso2='CH').update(slug=slug)
    importer = SwitzerlandImporter(slug, None, show_progress=False)
    border = MultiPolygon(Polygon(((5.9, 45.8), (10.5, 45.8), (10.5, 47.9), (5.9, 47.9), (5.9, 45.8))))
    importer.country_border, importer.country_boundary = border, border.prepared
    return importer


def osm(number, at, street, settlement, postcode=''):
    from django_osm_locations.models import Address

    return Address.objects.create(
        name='{} {}'.format(street, number), house_number=number, street_name=street,
        settlement_name=settlement, postcode=postcode, center=Point(*at, srid=4326),
        node_osm_id=zlib.crc32('{}|{}|{}'.format(street, number, settlement).encode()))


@pytest.fixture
def world(importer, tmp_path):
    houses = {
        'bahnhofstrasse 1': osm('1', BASEL, 'Bahnhofstrasse', 'Basel'),
        # in German alone, where the register names it in both
        'bruggstrasse 3': osm('3', BIEL, 'Brüggstrasse', 'Biel/Bienne', postcode='2503'),
    }
    path = write_register(tmp_path, [
        # OSM's houses
        row('Bahnhofstrasse', '1', east(BASEL, 5), egaid=1, label='4051 Basel', esid='1', fosnr='2701'),
        row('Brüggstrasse / Route de Brügg', '3', east(BIEL, 8), egaid=2, label='2503 Biel/Bienne', esid='2'),
        # what OSM has not: on a street OSM has houses of, and has not
        row('Bahnhofstrasse', '3', east(BASEL, 60), egaid=3, label='4051 Basel', esid='1', fosnr='2701'),
        row('Ländtestrasse / Rue du Débarcadère', '7', east(BIEL, 3000), egaid=4, esid='4'),
        # the shed beside the house of 1, and a house to be built
        row('Bahnhofstrasse', '1.1', east(BASEL, 15), egaid=5, label='4051 Basel', esid='1', fosnr='2701'),
        row('Bahnhofstrasse', '9', east(BASEL, 200), egaid=6, label='4051 Basel', esid='1', fosnr='2701',
            status='planned'),
    ])
    added = Swiss.add_addresses(importer, say=lambda *a: None, points=Swiss.points(path, say=lambda *a: None))
    return houses, added, path


def registered():
    from django_osm_locations.models import Address
    return {(a.street_name, a.house_number): a for a in Address.objects.filter(registry_id__startswith='SWISSTOPO:')}


@pytest.mark.django_db
class TestTheImport:
    def test_adds_what_osm_has_not(self, world):
        _, added, _ = world
        assert added == 2
        assert sorted(registered()) == [('Bahnhofstrasse', '3'), ('Ländtestrasse / Rue du Débarcadère', '7')]

    def test_pairs_a_house_osm_names_in_one_language(self, world):
        assert not any(street.startswith('Brüggstrasse') for street, _ in registered())

    def test_as_osm_names_its_town_and_by_its_egaid(self, world):
        house = registered()[('Bahnhofstrasse', '3')]
        assert (house.name, house.settlement_name, house.postcode) == ('Bahnhofstrasse 3', 'Basel', '4051')
        assert house.registry_id == 'SWISSTOPO:3'

    def test_gives_its_postcode_to_osms_house_without_one(self, world):
        from django_osm_locations.models import Address

        houses, _, _ = world
        found = {key: Address.objects.get(pk=house.pk) for key, house in houses.items()}
        assert (found['bahnhofstrasse 1'].postcode, found['bahnhofstrasse 1'].postcode_registry) == (
            '4051', 'SWISSTOPO')
        assert (found['bruggstrasse 3'].postcode, found['bruggstrasse 3'].postcode_registry) == ('2503', '')

    def test_again_rewrites_what_it_added_in_place(self, world, importer):
        _, _, path = world
        before = {key: a.pk for key, a in registered().items()}
        assert Swiss.add_addresses(importer, say=lambda *a: None, points=Swiss.points(path, say=lambda *a: None)) == 2
        assert {key: a.pk for key, a in registered().items()} == before

    def test_leaves_liechtensteins_where_both_are_in_one_database(self, world, tmp_path):
        """Each register's own are those of its code: the other's are none of its houses from before."""
        from django_osm_locations.management.commands.importers.liechtenstein import LiechtensteinImporter
        from django_osm_locations.models import Address, Country

        Country.objects.get_or_create(iso2='LI', iso3='LIE', un=438,
                                      defaults={'name': 'Liechtenstein', 'slug': 'liechtenstein'})
        importer = LiechtensteinImporter('liechtenstein', None, show_progress=False)
        border = MultiPolygon(Polygon(((9.47, 47.04), (9.64, 47.04), (9.64, 47.28), (9.47, 47.28), (9.47, 47.04))))
        importer.country_border, importer.country_boundary = border, border.prepared
        path = write_register(tmp_path, [row('Auf Berg', '9', MAUREN, egaid=299002752, label='9493 Mauren FL')],
                              name='li.csv.zip')
        assert Liechtenstein.add_addresses(importer, say=lambda *a: None,
                                           points=Liechtenstein.points(path, say=lambda *a: None)) == 1
        house = Address.objects.get(registry_id='SWISSTOPO-LI:11d26b80')
        assert (house.name, house.settlement_name, house.postcode) == ('Auf Berg 9', 'Mauren', '9493')
        assert sorted(registered()) == [('Bahnhofstrasse', '3'), ('Ländtestrasse / Rue du Débarcadère', '7')]


@pytest.mark.django_db
class TestItsNumbersKeys:
    @pytest.mark.parametrize('number,key', [('3.1', '3.1'), ('14.', '14'), (' 14 a', '14a'), ('"7"', '7')])
    def test_keep_the_dot_of_a_sub_number(self, number, key):
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute('SELECT ' + Swiss._number('%s'), [number])
            assert cursor.fetchone()[0] == key

    def test_a_house_numbered_as_osms_shed_without_its_dot_is_added(self, importer, tmp_path):
        """OSM's 3.1, the shed beside the house of 3, is no 31."""
        from django_osm_locations.models import Address

        shed = osm('3.1', east(BASEL, 400), 'Bahnhofstrasse', 'Basel')
        path = write_register(tmp_path, [row('Bahnhofstrasse', '31', BASEL, egaid=31, label='4051 Basel', esid='1')])
        assert Swiss.add_addresses(importer, say=lambda *a: None, points=Swiss.points(path, say=lambda *a: None)) == 1
        assert ('Bahnhofstrasse', '31') in registered()
        assert Address.objects.get(pk=shed.pk).postcode == ''
