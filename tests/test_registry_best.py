"""
Belgium's registers of addresses (BeST-Address, of the three regions) beside
OSM's: their files read, a house for each number and not for each of its
letter boxes, named as OSM names each region's streets, and credited as each
region asks.
"""
import csv
import io
import os
import zipfile
import zlib
from datetime import date

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon

from django_osm_locations.registries import RegistryError, registry_token
from django_osm_locations.registries.best import BestBrussels, BestFlanders, BestWallonia, joined

HEADER = ('EPSG:3812_x,EPSG:3812_y,EPSG:4326_lat,EPSG:4326_lon,address_id,box_number,house_number,municipality_id,'
          'municipality_name_de,municipality_name_fr,municipality_name_nl,postcode,postname_fr,postname_nl,'
          'street_id,streetname_de,streetname_fr,streetname_nl,region_code,status').split(',')
#: Ghent's Korenmarkt, Brussels' Grand-Place, Namur's Place d'Armes, Eupen's
#: Marktplatz and Liège's Place Saint-Lambert.
GENT, BRUSSELS, NAMUR, EUPEN, LIEGE, SANKT_VITH, MALMEDY = (
    (3.7219, 51.0547), (4.3525, 50.8467), (4.8670, 50.4640), (6.0361, 50.6285), (5.5729, 50.6450),
    (6.1264, 50.2830), (6.0285, 50.4260))


def in_metres(lon, lat):
    point = Point(lon, lat, srid=4326)
    point.transform(3812)
    return point.x, point.y


def east(origin, metres):
    # a degree of longitude at 51° north is 70.2 km
    return origin[0] + metres / 70200.0, origin[1]


def row(at, number, street_nl='', street_fr='', street_de='', address_id=200001, box='', street_id='14602',
        municipality=('', '', 'Gent'), municipality_id='44021', postcode='9000', post=('', 'GENT'),
        region='BE-VLG', status='current'):
    """A line of BeST's CSV, as BOSA writes it."""
    x, y = ('{:.5f}'.format(v) for v in in_metres(*at)) if at else ('0.00000', '0.00000')
    values = {
        'EPSG:3812_x': x, 'EPSG:3812_y': y, 'EPSG:4326_lat': str(at[1]) if at else '44.50415',
        'EPSG:4326_lon': str(at[0]) if at else '-3.77998', 'address_id': str(address_id), 'box_number': box,
        'house_number': number, 'municipality_id': municipality_id, 'municipality_name_de': municipality[0],
        'municipality_name_fr': municipality[1], 'municipality_name_nl': municipality[2], 'postcode': postcode,
        'postname_fr': post[0], 'postname_nl': post[1], 'street_id': street_id, 'streetname_de': street_de,
        'streetname_fr': street_fr, 'streetname_nl': street_nl, 'region_code': region, 'status': status,
    }
    return [values[name] for name in HEADER]


def brussels(at, number, fr, nl, **kwargs):
    kwargs.setdefault('municipality', ('', 'Bruxelles', 'Brussel'))
    kwargs.setdefault('municipality_id', '21004')
    kwargs.setdefault('postcode', '1000')
    kwargs.setdefault('post', ('', ''))
    return row(at, number, street_nl=nl, street_fr=fr, region='BE-BRU', **kwargs)


def wallonia(at, number, fr, de='', **kwargs):
    kwargs.setdefault('municipality', ('Namur', 'Namur', 'Namen'))
    kwargs.setdefault('municipality_id', '92094')
    kwargs.setdefault('postcode', '5000')
    kwargs.setdefault('post', ('Namur', ''))
    return row(at, number, street_fr=fr, street_de=de, region='BE-WAL', **kwargs)


def csv_text(rows, header=HEADER):
    text = io.StringIO()
    writer = csv.writer(text, lineterminator='\n')
    writer.writerow(header)
    writer.writerows(rows)
    return text.getvalue()


def write_register(directory, rows, header=HEADER, made=(2026, 12, 27, 10, 39, 32), members=None,
                   compression=zipfile.ZIP_DEFLATED, name='openaddress-bevlg.zip'):
    """A zip as BOSA publishes it, of ``rows``: its one CSV, or ``members``."""
    path = os.path.join(str(directory), name)
    member = name.replace('.zip', '.csv')
    with zipfile.ZipFile(path, 'w', compression) as archive:
        for entry, text in (members or {member: csv_text(rows, header).encode('utf-8')}).items():
            archive.writestr(zipfile.ZipInfo(entry, date_time=made), text)
    return path


def read(path, register=BestFlanders):
    return [point for rows in register.points(path, say=lambda *a: None) for point in rows]


class TestItsNames:
    def test_of_brussels_in_both_languages(self):
        assert joined('Rue Laneau', 'Laneaustraat') == 'Rue Laneau - Laneaustraat'
        assert joined('Anderlecht', 'Anderlecht') == 'Anderlecht'
        assert joined('', 'Laneaustraat') == 'Laneaustraat'

    def test_its_ids_whole_in_a_slug(self):
        assert registry_token('BEST-VLG:12345678') == 'best-vlg-12345678'


class TestItsFile:
    def test_read_as_points_in_its_metres(self, tmp_path):
        (point,) = read(write_register(tmp_path, [row(GENT, '5', street_nl='Korenmarkt')]))
        rid, number, postcode, street, named, street_id, settlement, settlement_id, x, y = point
        assert (rid, number, postcode, street, named, street_id, settlement, settlement_id) == (
            'BEST-VLG:200001', '5', '9000', 'Korenmarkt', 'Korenmarkt', '14602', 'Gent', '44021')
        assert (x, y) == pytest.approx(in_metres(*GENT), abs=0.01)

    def test_a_house_once_and_not_for_each_of_its_letter_boxes(self, tmp_path):
        said = []
        path = write_register(tmp_path, [
            # a box before its house, and after
            row(GENT, '5', street_nl='Korenmarkt', address_id=11, box='0001'),
            row(GENT, '5', street_nl='Korenmarkt', address_id=10),
            row(GENT, '5', street_nl='Korenmarkt', address_id=12, box='0002'),
            # a house of boxes alone: the one of the least id, whatever their order
            row(east(GENT, 40), '7', street_nl='Korenmarkt', address_id=22, box='0001'),
            row(east(GENT, 40), '7', street_nl='Korenmarkt', address_id=21, box='RDC'),
            row(east(GENT, 40), '7', street_nl='Korenmarkt', address_id=23, box='0002'),
        ])
        points = [point for rows in BestFlanders.points(path, say=said.append) for point in rows]
        assert [(point[0], point[1]) for point in points] == [('BEST-VLG:10', '5'), ('BEST-VLG:21', '7')]
        assert said == ['  4 points of a letter box, or a house again left out']

    def test_a_number_of_a_street_of_one_name_in_two_municipalities_twice(self, tmp_path):
        path = write_register(tmp_path, [
            row(GENT, '1', street_nl='Kerkstraat', street_id='', municipality_id='44021'),
            row(east(GENT, 9000), '1', street_nl='Kerkstraat', street_id='', municipality_id='44083', address_id=2),
        ])
        assert [point[7] for point in read(path)] == ['44021', '44083']

    def test_leaves_out_and_counts_what_it_does_not_add(self, tmp_path):
        said = []
        path = write_register(tmp_path, [
            row(GENT, '1', street_nl='Korenmarkt', status='proposed'),
            row(GENT, '2', street_nl='Korenmarkt', status='retired'),
            row(GENT, '3', street_nl='Korenmarkt', status='rejected'),
            row(GENT, '', street_nl='Korenmarkt'),
            row(GENT, '4', street_nl=''),
            # no position: Lambert 2008's origin
            row(None, '5', street_nl='Korenmarkt'),
            row(GENT, '6', street_nl='Korenmarkt'),
        ])
        points = [point for rows in BestFlanders.points(path, say=said.append) for point in rows]
        assert [point[1] for point in points] == ['6']
        assert said == ['  3 points proposed, retired or rejected left out',
                        '  2 points with no number or street left out', '  1 points with no position left out']

    def test_a_batch_at_a_time(self, tmp_path, monkeypatch):
        monkeypatch.setattr(BestFlanders, 'BATCH', 2)
        path = write_register(tmp_path, [row(GENT, str(n), street_nl='Korenmarkt', address_id=n)
                                         for n in range(1, 6)])
        assert [len(rows) for rows in BestFlanders.points(path, say=lambda *a: None)] == [2, 2, 1]

    def test_brussels_in_both_languages_and_paired_by_either(self, tmp_path):
        (point,) = read(write_register(tmp_path, [brussels(BRUSSELS, '1', 'Grand-Place', 'Grote Markt')],
                                       name='openaddress-bebru.zip'), BestBrussels)
        assert (point[3], point[6]) == ('Grand-Place - Grote Markt', 'Bruxelles - Brussel')
        assert BestBrussels.names(point[4]) == ['Grand-Place', 'Grote Markt']

    def test_wallonia_in_its_section_and_in_german_in_its_german_speaking_community(self, tmp_path):
        path = write_register(tmp_path, [
            wallonia(EUPEN, '1', 'Place du Marché', de='Marktplatz', municipality=('Eupen', 'Eupen', 'Eupen'),
                     municipality_id='63023', post=('', '')),
            # which BeST gives no section of the post: its municipality's German name
            wallonia(SANKT_VITH, '2', 'Rue Principale', de='Hauptstraße',
                     municipality=('Sankt Vith', 'Saint-Vith', 'Sankt Vith'), municipality_id='63067', post=('', '')),
            # and not elsewhere, where OSM names its streets in French
            wallonia(MALMEDY, '4', 'Rue Neuve', de='Neue Straße', municipality=('Malmedy', 'Malmedy', 'Malmedy'),
                     municipality_id='63049', post=('Malmedy', '')),
            wallonia(NAMUR, '3', "Place d'Armes", post=('Jambes (5100)', '')),
            wallonia(LIEGE, '5', 'Place Saint-Lambert', municipality=('Lüttich', 'Liège', 'Luik'),
                     post=('Liège_', '')),
            wallonia(east(NAMUR, 500), '7', 'Rue de Fer', post=('', '')),
        ], name='openaddress-bewal.zip')
        assert [(point[3], point[6]) for point in read(path, BestWallonia)] == [
            ('Marktplatz', 'Eupen'), ('Hauptstraße', 'Sankt Vith'), ('Rue Neuve', 'Malmedy'),
            ("Place d'Armes", 'Jambes'), ('Place Saint-Lambert', 'Liège'), ('Rue de Fer', 'Namur')]


class TestItsFileIsChecked:
    def test_as_bosa_writes_it(self, tmp_path):
        BestFlanders.check_download(write_register(tmp_path, [row(GENT, '5', street_nl='Korenmarkt')]))

    def test_not_a_zip_is_no_register(self, tmp_path):
        path = tmp_path / 'openaddress-bevlg.zip'
        path.write_text('<html>Service Unavailable</html>')
        with pytest.raises(RegistryError, match='cannot be read'):
            BestFlanders.check(str(path))

    def test_nor_one_of_two_files(self, tmp_path):
        text = csv_text([row(GENT, '5', street_nl='Korenmarkt')]).encode('utf-8')
        path = write_register(tmp_path, [], members={'a.csv': text, 'b.csv': text})
        with pytest.raises(RegistryError, match='2 CSV files'):
            BestFlanders.check(path)

    def test_nor_one_without_its_columns(self, tmp_path):
        path = write_register(tmp_path, [], header=[name for name in HEADER if name != 'box_number'])
        with pytest.raises(RegistryError, match='box_number'):
            BestFlanders.check(path)

    def test_nor_one_of_its_header_alone(self, tmp_path):
        with pytest.raises(RegistryError, match='none of the first 0 points'):
            BestFlanders.check(write_register(tmp_path, []))

    def test_but_one_whose_first_points_have_no_position(self, tmp_path):
        rows = [row(None, str(n), street_nl='Korenmarkt', address_id=n) for n in range(1, 1501)]
        BestFlanders.check(write_register(tmp_path, rows + [row(GENT, '5', street_nl='Korenmarkt')]))

    def test_and_one_whose_first_point_is_wrong(self, tmp_path):
        line = row(GENT, '4', street_nl='Korenmarkt')
        line[HEADER.index('EPSG:3812_x')] = '1e300'
        BestFlanders.check(write_register(tmp_path, [line, row(GENT, '5', street_nl='Korenmarkt')]))

    def test_nor_one_in_lambert_72(self, tmp_path):
        line = row(GENT, '5', street_nl='Korenmarkt')
        for name in ('EPSG:3812_x', 'EPSG:3812_y'):
            line[HEADER.index(name)] = str(float(line[HEADER.index(name)]) - 500_000)
        with pytest.raises(RegistryError, match='Lambert 2008'):
            BestFlanders.check(write_register(tmp_path, [line]))

    def test_nor_read_where_it_is_broken(self, tmp_path):
        rows = [row(GENT, str(n), street_nl='Korenmarkt', address_id=n) for n in range(1, 3001)]
        path = write_register(tmp_path, rows, compression=zipfile.ZIP_STORED)
        with open(path, 'r+b') as file:
            data = file.read()
            # a number of a late row, the zip's CRC no longer its
            file.seek(data.index(b',2999,,2999,'))
            file.write(b',2999,,2998,')
        BestFlanders.check(path)
        with pytest.raises(RegistryError, match='cannot be read'):
            read(path)
        with pytest.raises(RegistryError, match='cannot be read whole'):
            BestFlanders.check_download(path)

    def test_nor_a_download_not_in_utf_8_further_on(self, tmp_path):
        rows = [row(GENT, str(n), street_nl='Korenmarkt', address_id=n) for n in range(1, 3001)]
        text = csv_text(rows).encode('utf-8').replace(b',2999,,2999,', b',2999,,2999\xdf,')
        path = write_register(tmp_path, [], members={'openaddress-bevlg.csv': text})
        BestFlanders.check(path)
        with pytest.raises(RegistryError, match='cannot be read whole'):
            BestFlanders.check_download(path)

    def test_a_download_cut_off_replaces_nothing(self, tmp_path, settings, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path / 'data')
        os.makedirs(os.path.dirname(BestFlanders.path()))
        whole = write_register(tmp_path, [row(GENT, str(n), street_nl='Korenmarkt', address_id=n)
                                          for n in range(1, 3000)])
        os.replace(whole, BestFlanders.path())
        before = open(BestFlanders.path(), 'rb').read()

        def download(url, path, say, data_dir):
            with open(path, 'wb') as file:
                file.write(before[:len(before) // 2])

        from django_osm_locations.utils import download as downloads
        monkeypatch.setattr(downloads, 'download_extract', download)
        with pytest.raises(RegistryError, match='is kept'):
            BestFlanders.ensure(update=True, say=lambda *a: None)
        assert open(BestFlanders.path(), 'rb').read() == before


class TestItsDate:
    def test_the_day_bosa_made_it(self, tmp_path):
        assert BestFlanders.data_date(write_register(tmp_path, [])) == date(2026, 12, 27)

    def test_or_the_day_it_was_downloaded(self, tmp_path):
        from datetime import datetime, timezone

        path = write_register(tmp_path, [], made=(1980, 1, 1, 0, 0, 0))
        when = datetime(2026, 12, 30, 2, tzinfo=timezone.utc).timestamp()
        os.utime(path, (when, when))
        assert BestFlanders.data_date(path) == date(2026, 12, 30)

    def test_but_not_of_wallonia_whose_credit_carries_it(self, tmp_path):
        """Not the day it was downloaded for SPW's: no pack is made (needs_date)."""
        path = write_register(tmp_path, [], made=(1980, 1, 1, 0, 0, 0), name='openaddress-bewal.zip')
        with pytest.raises(RegistryError, match='does not say when'):
            BestWallonia.data_date(path)
        assert BestWallonia.edition_date(path, say=lambda *a: None) is None

    def test_nor_replaces_a_file_of_wallonia_that_gives_it(self, tmp_path, settings, monkeypatch):
        settings.LOCATIONS_DATA_DIR = str(tmp_path / 'data')
        os.makedirs(os.path.dirname(BestWallonia.path()))
        rows = [wallonia(NAMUR, '3', "Place d'Armes")]
        undated = open(write_register(tmp_path, rows, made=(1980, 1, 1, 0, 0, 0), name='undated.zip'), 'rb').read()

        def download(url, path, say, data_dir):
            with open(path, 'wb') as file:
                file.write(undated)

        from django_osm_locations.utils import download as downloads
        monkeypatch.setattr(downloads, 'download_extract', download)
        # the first is taken, with no date noted
        assert BestWallonia.ensure(say=lambda *a: None) == BestWallonia.path()
        os.replace(write_register(tmp_path, rows, name='openaddress-bewal.zip'), BestWallonia.path())
        before = open(BestWallonia.path(), 'rb').read()
        with pytest.raises(RegistryError, match='gives no date of its data.*is kept'):
            BestWallonia.ensure(update=True, say=lambda *a: None)
        assert open(BestWallonia.path(), 'rb').read() == before

    def test_in_wallonias_credit(self):
        assert BestWallonia.credit_of(date(2026, 12, 27)) == (
            "BeST-Address, FPS BOSA; Source : Service public de Wallonie (SPW) - ICAR - Points d'adresses "
            "(27/12/2026) - https://geodata.wallonie.be/id/2998bccd-dae4-49fb-b6a5-867e6c37680f")


HELD = {'BEST-VLG': {'houses': 345720, 'data_date': '2026-12-27'},
        'BEST-WAL': {'houses': 259510, 'data_date': '2026-12-27'},
        'BEST-BRU': {'houses': 1435, 'data_date': '2026-12-27'}}


class TestTheCountry:
    def test_has_them(self):
        from django_osm_locations.management.commands.importers.belgium import BelgiumImporter

        assert BelgiumImporter.registries == (BestFlanders, BestWallonia, BestBrussels)

    def test_its_notice_credits_bosa_and_each_region_as_it_asks(self):
        from django_osm_locations.registries import notice

        text = notice('be', 'be-2027-01-05', HELD)
        for line in ('Credit: BeST-Address, FPS BOSA; Bron: Digitaal Vlaanderen',
                     'Modellicentie Gratis Hergebruik Vlaanderen v1.0',
                     "Credit: BeST-Address, FPS BOSA; Source : Service public de Wallonie (SPW) - ICAR - Points "
                     "d'adresses (27/12/2026) - https://geodata.wallonie.be/id/2998bccd-dae4-49fb-b6a5-867e6c37680f",
                     'Credit: BeST-Address, FPS BOSA; BeSt Brussels, paradigm.brussels', 'CC0 1.0',
                     'Data: ' + BestFlanders.url, 'Data: ' + BestWallonia.url, 'Data: ' + BestBrussels.url,
                     'Data as of: 2026-12-27', 'not for each of its letter boxes'):
            assert line in text

    def test_its_release_notes_name_them_wallonias_with_its_date(self):
        from django_osm_locations.registries import credited

        lines = credited('be', HELD).splitlines()
        assert lines == [
            'Addresses OSM does not have from BeST-Address (FPS BOSA), of paradigm.brussels: {}.'.format(
                BestBrussels.url),
            'Addresses OSM does not have from BeST-Address (FPS BOSA), of Digitaal Vlaanderen: {}.'.format(
                BestFlanders.url),
            'Addresses OSM does not have from BeST-Address (FPS BOSA), of the Service public de Wallonie (SPW) '
            '("{}"): {}.'.format(BestWallonia.credit_of(date(2026, 12, 27)), BestWallonia.url),
        ]


@pytest.fixture
def importer(db):
    from django_osm_locations.management.commands.importers.belgium import BelgiumImporter
    from django_osm_locations.models import Country

    slug = 'belgie-belgique-belgien'
    Country.objects.get_or_create(iso2='BE', iso3='BEL', un=56, defaults={'name': 'België', 'slug': slug})
    Country.objects.filter(iso2='BE').update(slug=slug)
    importer = BelgiumImporter(slug, None, show_progress=False)
    border = MultiPolygon(Polygon(((2.5, 49.4), (6.5, 49.4), (6.5, 51.6), (2.5, 51.6), (2.5, 49.4))))
    importer.country_border, importer.country_boundary = border, border.prepared
    return importer


def osm(number, at, street, settlement='', postcode=''):
    from django_osm_locations.models import Address

    return Address.objects.create(
        name='{} {}'.format(street, number), house_number=number, street_name=street,
        settlement_name=settlement, postcode=postcode, center=Point(*at, srid=4326),
        node_osm_id=zlib.crc32('{}|{}|{}'.format(street, number, settlement).encode()))


@pytest.fixture
def world(importer, tmp_path):
    houses = {
        'korenmarkt 5': osm('5', GENT, 'Korenmarkt'),
        # as OSM names Brussels' streets, and one in French alone
        'grand-place 1': osm('1', BRUSSELS, 'Grand-Place - Grote Markt'),
        'rue au beurre 3': osm('3', east(BRUSSELS, 150), 'Rue au Beurre', postcode='1000'),
    }
    quiet = dict(say=lambda *a: None)
    flanders = write_register(tmp_path, [
        row(east(GENT, 4), '5', street_nl='Korenmarkt', address_id=1),
        row(east(GENT, 4), '5', street_nl='Korenmarkt', address_id=2, box='0001'),
        row(east(GENT, 60), '7', street_nl='Korenmarkt', address_id=3),
    ])
    capital = write_register(tmp_path, [
        brussels(east(BRUSSELS, 5), '1', 'Grand-Place', 'Grote Markt', address_id=1, street_id='1'),
        brussels(east(BRUSSELS, 152), '3', 'Rue au Beurre', 'Boterstraat', address_id=2, street_id='2'),
        brussels(east(BRUSSELS, 300), '9', 'Rue au Beurre', 'Boterstraat', address_id=3, street_id='2'),
    ], name='openaddress-bebru.zip')
    walloon = write_register(tmp_path, [
        wallonia(EUPEN, '1', 'Place du Marché', de='Marktplatz', address_id=1, municipality_id='63023',
                 municipality=('Eupen', 'Eupen', 'Eupen'), post=('', ''), postcode='4700'),
    ], name='openaddress-bewal.zip')
    added = {register.code: register.add_addresses(importer, points=register.points(path, **quiet), **quiet)
             for register, path in ((BestFlanders, flanders), (BestBrussels, capital), (BestWallonia, walloon))}
    return houses, added


def registered():
    from django_osm_locations.models import Address
    return {a.registry_id: a for a in Address.objects.filter(registry_id__startswith='BEST-')}


@pytest.mark.django_db
class TestTheImport:
    def test_adds_what_osm_has_not(self, world):
        _, added = world
        assert added == {'BEST-VLG': 1, 'BEST-BRU': 1, 'BEST-WAL': 1}
        assert sorted((a.registry_id, a.name) for a in registered().values()) == [
            ('BEST-BRU:3', 'Rue au Beurre 9'), ('BEST-VLG:3', 'Korenmarkt 7'),
            ('BEST-WAL:1', 'Marktplatz 1')]

    def test_in_its_town_with_its_postcode(self, world):
        found = registered()
        assert (found['BEST-VLG:3'].settlement_name, found['BEST-VLG:3'].postcode) == ('Gent', '9000')
        assert (found['BEST-BRU:3'].settlement_name, found['BEST-BRU:3'].postcode) == ('Bruxelles - Brussel', '1000')
        assert (found['BEST-WAL:1'].settlement_name, found['BEST-WAL:1'].postcode) == ('Eupen', '4700')

    def test_gives_its_postcode_to_osms_houses_without_one(self, world):
        from django_osm_locations.models import Address

        houses, _ = world
        found = {key: Address.objects.get(pk=house.pk) for key, house in houses.items()}
        assert (found['korenmarkt 5'].postcode, found['korenmarkt 5'].postcode_registry) == ('9000', 'BEST-VLG')
        assert (found['grand-place 1'].postcode, found['grand-place 1'].postcode_registry) == ('1000', 'BEST-BRU')
        assert (found['rue au beurre 3'].postcode, found['rue au beurre 3'].postcode_registry) == ('1000', '')

    def test_again_rewrites_what_it_added_in_place(self, world, importer, tmp_path):
        before = {rid: a.pk for rid, a in registered().items()}
        path = write_register(tmp_path, [row(east(GENT, 60), '7', street_nl='Korenmarkt', address_id=3)],
                              name='again.zip')
        assert BestFlanders.add_addresses(importer, say=lambda *a: None,
                                          points=BestFlanders.points(path, say=lambda *a: None)) == 1
        assert {rid: a.pk for rid, a in registered().items()} == before
