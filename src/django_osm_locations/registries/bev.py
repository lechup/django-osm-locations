"""
Austria's addresses, from the address register (Adressregister) of the
Bundesamt für Eich- und Vermessungswesen (BEV): its data of a reference date,
the Stichtagsdaten, which BEV makes twice a year, the register's tables as
CSVs in a zip.

Under CC BY 4.0, with its credit as BEV asks for it in every product, the
reference date in it: "© Österreichisches Adressregister, Stichtagsdaten vom
01.10.2026". No pack is made where the date cannot be told (needs_date).

Of its 2,529,222 addresses of 2026-10-01, 17,553 are a parcel's, numbered by
it ("GNR 480/3"), no house; 650 are beside another's number ("neben 1", "vor
3"), and 1,792 more have no number ("Parz.", "Haus"). The rest are houses, by
the measurement of 2026-12-30 about 276,685 of them (11%) were not among
OSM's 2.34 million. Only houses are added.

A house is its address's point, and its id is the address's code in the
register, its ADRCD, seven digits: whole in the eight characters a slug takes
(registry_token). Its position is in the Gauss-Krüger zone of its row, MGI's
M28, M31 or M34 (EPSG:31254, 31255, 31256), read into MGI's Lambert of the
whole country (EPSG:31287), the same datum, so that the pairing measures
metres in one system. It is paired by its street and number, not its town,
and named in its Gemeinde, as 92% of OSM's addresses it has are: 62% name the
Ortschaft, the village within it, and 74% the post's town. Where a Gemeinde
has two streets of one name, in two of its villages, the register gives each
the village's name beside it, "Hauptstraße" in "Neusiedl" and in "Limbach",
and says where that is part of the address (SZUSADRBEST): there the house is
named in it, and not twice as "Hauptstraße 5" of one Gemeinde -- of 7,302
such names of 2026-10-01, 275 are left, each twice in the register. OSM's
houses there name the one or the other about as often: of those where the
two differ, 36% the village's, 41% the Gemeinde. A village without
streets has its name for a street, "Unterpurkla 12", which OSM names as an
addr:place as often; a house of it OSM has is found by its number within 50 m.
"""
import csv
import io
import math
import os
import re
import struct
import zipfile
import zlib
from datetime import date

from . import RegistryError
from .points import PointRegister

#: A postcode as Austria writes it.
POSTCODE = re.compile(r'^\d{4}$')
#: What a file that cannot be read as the zip of the register raises.
UNREADABLE = (OSError, EOFError, zipfile.BadZipFile, zlib.error, UnicodeDecodeError, csv.Error, KeyError)
#: The Gauss-Krüger zones of MGI its rows are in, and where a point of each
#: can be: x from the zone's meridian, y from 5,000 km south of the equator.
#: Those of 2026-10-01 were within 121 km of it, and 141 to 432 km north.
ZONES = {'31254': 'M28', '31255': 'M31', '31256': 'M34'}
BOUNDS = (-300_000, 50_000, 300_000, 500_000)
#: "Stichtag", the word alone (not "Stichtagsdaten", the product's name), in
#: Aktualitaetsstand.txt, and the date after it on its line.
REFERENCE_DATE = re.compile(r'\bStichtag\b[^\d\r\n]*(\d{1,2})\.(\d{1,2})\.(\d{4})')


def number_of(text):
    """HNR_ADR_ZUSAMMEN as OSM writes a number: "12 - 14" is 12-14."""
    return re.sub(r'\s*-\s*', '-', ' '.join((text or '').split()))


class Bev(PointRegister):
    code = 'BEV'
    attribution = 'BEV, Österreichisches Adressregister'
    title = ('Adresse Relationale Tabellen - Stichtagsdaten (the address register of a reference date), '
             'Bundesamt für Eich- und Vermessungswesen (BEV)')
    credit = '© Österreichisches Adressregister'
    licence = 'Creative Commons Attribution 4.0 International (CC BY 4.0)'
    licence_url = 'https://creativecommons.org/licenses/by/4.0/'
    changes = ('Only the houses OpenStreetMap does not have were added: addresses with a house number, not '
               'those of a parcel ("GNR") nor those beside another\'s number ("neben 1"), their street named '
               'as OpenStreetMap names it where it does, their points projected from MGI to WGS 84; '
               'OpenStreetMap\'s addresses without a postcode were given the register\'s.')
    needs_date = True
    url = 'https://data.bev.gv.at/download/Adressregister/Adresse_Relationale_Tabellen_Stichtagsdaten.zip'
    file_name = 'bev-adresse-stichtagsdaten.zip'
    #: MGI / Austria Lambert, in metres: the country's zones in one system
    srid = 31287
    KEY_BY_SETTLEMENT = False
    ADDRESSES, STREETS, MUNICIPALITIES, DATE = 'ADRESSE.csv', 'STRASSE.csv', 'GEMEINDE.csv', 'Aktualitaetsstand.txt'
    FIELDS = {
        ADDRESSES: ('ADRCD', 'GKZ', 'PLZ', 'SKZ', 'HAUSNRTEXT', 'HNR_ADR_ZUSAMMEN', 'GNRADRESSE', 'RW', 'HW', 'EPSG'),
        STREETS: ('SKZ', 'STRASSENNAME', 'STRASSENNAMENZUSATZ', 'SZUSADRBEST'),
        MUNICIPALITIES: ('GKZ', 'GEMEINDENAME'),
    }
    #: Points read from the file at a time.
    BATCH = 500_000
    #: Its first points check() reads: one of them at least where it reads
    #: them, in a zone it knows.
    SAMPLE = 1000

    @classmethod
    def credit_of(cls, day):
        """Its credit as BEV asks for it, with its reference date: "Stichtagsdaten vom 01.10.2026"."""
        if day is None:
            return cls.credit
        return '{}, Stichtagsdaten vom {:%d.%m.%Y}'.format(cls.credit, day)

    @classmethod
    def _table(cls, archive, name):
        """Its header, and a reader of the rest, of the table ``name``; RegistryError where it lacks a column read."""
        file = io.TextIOWrapper(archive.open(name), encoding='utf-8-sig', newline='')
        reader = csv.reader(file, delimiter=';')
        header = next(reader, [])
        missing = [field for field in cls.FIELDS[name] if field not in header]
        if missing:
            raise RegistryError('{} of {} has no {}'.format(name, archive.filename, ', '.join(missing)))
        return [header.index(field) for field in cls.FIELDS[name]], reader

    @classmethod
    def _placed(cls, zone, x, y):
        """Whether a point is in a zone it knows, where a point of the zone can be."""
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return False
        return zone in ZONES and BOUNDS[0] <= x <= BOUNDS[2] and BOUNDS[1] <= y <= BOUNDS[3]

    @classmethod
    def check(cls, path):
        """
        A zip of the register's tables with the columns read from them, as
        BEV names them, its streets and Gemeinden read whole (seconds), and
        first points it can read: points it cannot read would leave the
        import of hours with no house. Not its reference date: a file that
        gives none is imported with none noted, and makes no pack
        (needs_date), rather than no import.
        """
        try:
            with zipfile.ZipFile(path) as archive:
                cls._names(archive)
                at, reader = cls._table(archive, cls.ADDRESSES)
                sample = [[row[i] if i < len(row) else '' for i in at] for row, _ in zip(reader, range(cls.SAMPLE))]
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read: {}'.format(path, exc)) from exc
        if not any(cls._placed(row[9].strip(), row[7], row[8]) for row in sample):
            raise RegistryError('none of the first {} points of {} has a position in a zone of MGI ({})'.format(
                len(sample), path, ', '.join('EPSG:' + zone for zone in ZONES)))

    @classmethod
    def check_download(cls, path):
        """
        Of a download, every file of the zip unpacked, which checks its CRC,
        and its addresses read whole as text: BEV publishes no checksum, and
        replaces the file at its address twice a year. Seconds. And its
        reference date, where it would replace a file: one that gives none
        makes no pack, and the one before may have.
        """
        cls.check(path)
        try:
            with zipfile.ZipFile(path) as archive:
                broken = archive.testzip()
                if broken is None:
                    with io.TextIOWrapper(archive.open(cls.ADDRESSES), encoding='utf-8-sig', newline='') as text:
                        while text.read(1 << 20):
                            pass
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read whole: {}'.format(path, exc)) from exc
        if broken is not None:
            raise RegistryError('{} cannot be read whole: {} is broken'.format(path, broken))
        if os.path.exists(cls.path()):
            try:
                cls.data_date(path)
            except (RegistryError, *UNREADABLE) as exc:
                raise RegistryError('{} gives no reference date, which its credit needs: {}'.format(path, exc)) from exc

    @classmethod
    def _reference_date(cls, archive):
        """The reference date Aktualitaetsstand.txt gives: RegistryError where it gives none."""
        text = archive.read(cls.DATE).decode('cp1252')
        found = REFERENCE_DATE.search(text)
        if found is None:
            raise RegistryError('{} of {} gives no reference date (Stichtag)'.format(cls.DATE, archive.filename))
        day, month, year = (int(part) for part in found.groups())
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise RegistryError('{} of {} gives no date: {}'.format(cls.DATE, archive.filename, exc)) from exc

    @classmethod
    def data_date(cls, path):
        """Its reference date, the Stichtag, as the zip says: not the day it was downloaded, which its credit is not."""
        with zipfile.ZipFile(path) as archive:
            return cls._reference_date(archive)

    @classmethod
    def edition_date(cls, path, say=print):
        """
        Its reference date, or None where it cannot be told, said: not the day
        it was downloaded, which would be credited as the register's date.
        """
        try:
            return cls.data_date(path)
        except (RegistryError, *UNREADABLE) as exc:
            say('  the date of its data cannot be told, and is not noted: {}'.format(exc))
            return None

    @classmethod
    def points(cls, path, say=print):
        """
        Its points, a list of rows at a time, as registry_points holds them,
        in MGI's Lambert. A parcel's address, one beside another's number,
        one with no number, street or position, in a zone it does not know
        or outside where a point of its zone can be, is left out, and
        counted: GDAL projects a zone's points together, and a point it
        cannot would fail them all.
        """
        left = {'of a parcel': 0, 'beside another\'s number': 0, 'with no number or street': 0,
                'with no position': 0, 'in another coordinate system': 0, 'outside its zone': 0}
        try:
            with zipfile.ZipFile(path) as archive:
                yield from cls._points(archive, left)
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read: {}'.format(path, exc)) from exc
        for why, count in left.items():
            if count:
                say('  {} points {} left out'.format(count, why))

    @classmethod
    def _names(cls, archive):
        """
        Its streets' names by their codes, each with the name beside it where
        that is part of the address, or '' (SZUSADRBEST); and its Gemeinden's.
        """
        at, reader = cls._table(archive, cls.STREETS)
        streets = {}
        for row in reader:
            code, name, beside, of_the_address = (' '.join(row[i].split()) if i < len(row) else '' for i in at)
            streets[code] = (name, beside if of_the_address == '1' else '')
        at, reader = cls._table(archive, cls.MUNICIPALITIES)
        municipalities = {row[at[0]].strip(): ' '.join(row[at[1]].split()) for row in reader if len(row) > max(at)}
        return streets, municipalities

    @classmethod
    def _points(cls, archive, left):
        streets, municipalities = cls._names(archive)
        at, reader = cls._table(archive, cls.ADDRESSES)
        rows = []
        for row in reader:
            (code, municipality, postcode, street_code, text, number, parcel,
             x, y, zone) = (row[i].strip() if i < len(row) else '' for i in at)
            if parcel == '1':
                left['of a parcel'] += 1
                continue
            if text:
                left['beside another\'s number'] += 1
                continue
            number = number_of(number)
            street, town = streets.get(street_code, ('', ''))
            if not re.search(r'\d', number) or not street:
                left['with no number or street'] += 1
                continue
            try:
                x, y = float(x), float(y)
            except ValueError:
                x = y = math.nan
            if not (math.isfinite(x) and math.isfinite(y)):
                left['with no position'] += 1
                continue
            if zone not in ZONES:
                left['in another coordinate system'] += 1
                continue
            if not cls._placed(zone, x, y):
                left['outside its zone'] += 1
                continue
            rows.append(('BEV:' + code if code.isdigit() else 'BEV:', number,
                         postcode if POSTCODE.match(postcode) else '', street, cls.street_name(street),
                         street_code, town or municipalities.get(municipality, ''), municipality, x, y, zone))
            if len(rows) >= cls.BATCH:
                yield cls._projected(rows)
                rows = []
        if rows:
            yield cls._projected(rows)

    @classmethod
    def _projected(cls, rows):
        """
        ``rows`` with their zone's x and y read into MGI's Lambert, the zone
        left off: a zone's points at a time, in one geometry GDAL projects.
        """
        from django.contrib.gis.gdal import CoordTransform, OGRGeometry, SpatialReference

        target = SpatialReference(cls.srid)
        by_zone = {}
        for index, point in enumerate(rows):
            by_zone.setdefault(point[10], []).append(index)
        out = [None] * len(rows)
        for zone, indexes in by_zone.items():
            # a multipoint's WKB: the header, then each point's
            wkb = struct.pack('<BII', 1, 4, len(indexes)) + b''.join(
                struct.pack('<BIdd', 1, 1, rows[i][8], rows[i][9]) for i in indexes)
            points = OGRGeometry(memoryview(wkb), srs=int(zone))
            points.transform(CoordTransform(SpatialReference(int(zone)), target))
            projected = bytes(points.wkb)
            for i, (_, _, x, y) in zip(indexes, struct.iter_unpack('<BIdd', projected[9:])):
                out[i] = rows[i][:8] + (x, y)
        return out

