"""
Switzerland's and Liechtenstein's addresses, from the official directory of
building addresses (amtliches Gebäudeadressverzeichnis) the Federal Office of
Topography swisstopo publishes each morning: a CSV of each country in a zip,
its points in LV95 (EPSG:2056). Liechtenstein's is the Amt für Tiefbau und
Geoinformation's, published by swisstopo beside Switzerland's.

Under swisstopo's terms of use for its free geodata (OGD): to be used,
distributed, processed and used commercially, the source named -- in a
database of many sources, swisstopo in its list of sources.

Of its 3.3 million Swiss addresses of 2026-12-29, 3.26 million were real (the
rest planned), 718,771 of those a sub-number -- "31.1", a building beside the
house of 31, nine in ten a shed or a garage -- and 73,120 without a number.
Of the 2.47 million real ones with a number of their own, 341,415 were not
among OSM's. Only those are added: an address planned, one without a number
and a sub-number are left out.

A house is its address's point, and its id is the address's federal id, its
EGAID, which stays as its street is renamed: in hex, so that the eight
characters of it a slug takes (registry_token) tell every one apart. It is
paired by its street and number, not its town: its town is the post's,
ZIP_LABEL's "3084 Wabern", which OSM's address names or not. A street of a
municipality of two languages is named in both, "Brüggstrasse / Route de
Brügg", and paired by either.
"""
import csv
import io
import math
import re
import zipfile
import zlib
from datetime import date

from . import Registry, RegistryError
from .points import PointRegister

#: A number's key: as a point's (points.NUMBER), but with its dot, at the
#: end alone off it. OSM numbers a sub-number as the post does, "3.1" for
#: the shed beside the house of 3, which without its dot would be the house
#: of 31: the register's 31, 400 m on, would be taken for it, and not added.
DOTTED_NUMBER = ("regexp_replace(regexp_replace(lower(coalesce({}, '')), '[[:space:]\"]+', '', 'g'), "
                 "'\\.+$', '')")

#: A postcode as the Swiss post writes it, Liechtenstein's too.
POSTCODE = re.compile(r'^\d{4}$')
#: What a file that cannot be read as a zip of text raises.
UNREADABLE = (OSError, EOFError, zipfile.BadZipFile, zlib.error, UnicodeDecodeError, csv.Error)
#: LV95's reach about the two countries, in metres: a file in LV03, whose
#: points are 2,000,000 and 1,000,000 less, or in degrees, is outside it.
BOUNDS = (2_400_000, 1_000_000, 2_900_000, 1_350_000)


def registry_id(code, egaid):
    """
    ``code:<EGAID in hex>``, or ``code:`` where it has none: in hex, eight
    characters up to 2**32, where a slug takes eight of it (registry_token).
    """
    egaid = (egaid or '').strip()
    return '{}:{}'.format(code, format(int(egaid), 'x') if egaid.isdigit() else '')


def postcode_and_town(label):
    """ZIP_LABEL's "3084 Wabern": its postcode, and its town; no postcode where the label begins with none."""
    label = ' '.join((label or '').split())
    code, _, town = label.partition(' ')
    if POSTCODE.match(code):
        return code, town
    return '', label


class BuildingAddresses(PointRegister):
    """The directory of a country, as swisstopo writes it: its CSV, in its zip."""
    licence = 'Terms of use for free geodata and geoservices (OGD) from swisstopo'
    licence_url = 'https://www.swisstopo.admin.ch/ogd-conditions'
    changes = ('Only the houses OpenStreetMap does not have were added: real addresses with a number, not '
               'those planned nor the sub-numbers ("31.1") of the buildings beside a house, their street '
               'named as OpenStreetMap names it where it does; OpenStreetMap\'s addresses without a postcode '
               'were given the register\'s.')
    #: LV95, in metres
    srid = 2056
    KEY_BY_SETTLEMENT = False
    NAME_SEPARATOR = ' / '
    NUMBER_KEY = DOTTED_NUMBER
    FIELDS = ('ADR_EGAID', 'STR_ESID', 'STN_LABEL', 'ADR_NUMBER', 'ZIP_LABEL', 'COM_FOSNR', 'ADR_STATUS',
              'ADR_EASTING', 'ADR_NORTHING')
    #: Points read from the file at a time.
    BATCH = 500_000
    #: Its first points check() reads: one of them at least where it reads
    #: them, in LV95.
    SAMPLE = 1000

    @classmethod
    def town(cls, name):
        """The post's name of a town, as OSM's addresses name it."""
        return name

    @classmethod
    def _member(cls, archive, path):
        """The CSV in the zip: the one file of its name there."""
        found = [entry for entry in archive.infolist() if entry.filename.lower().endswith('.csv')]
        if len(found) != 1:
            raise RegistryError('{} holds {} CSV files, not one: {}'.format(
                path, len(found), ', '.join(entry.filename for entry in found) or 'none'))
        return found[0]

    @classmethod
    def _rows(cls, archive, path):
        """Its header, and a reader of the rest."""
        file = io.TextIOWrapper(archive.open(cls._member(archive, path)), encoding='utf-8-sig', newline='')
        reader = csv.reader(file, delimiter=';')
        return next(reader, []), reader

    @classmethod
    def _placed(cls, row, x, y):
        """Whether ``row`` has a position it reads, in LV95."""
        try:
            east, north = float(row[x]), float(row[y])
        except (ValueError, IndexError):
            return False
        return BOUNDS[0] <= east <= BOUNDS[2] and BOUNDS[1] <= north <= BOUNDS[3]

    @classmethod
    def check(cls, path):
        """
        A zip of one CSV whose first line names the columns read from it, as
        swisstopo names them, and whose first points it can read: one in
        another coordinate system would put every point it adds outside the
        country.
        """
        try:
            with zipfile.ZipFile(path) as archive:
                header, reader = cls._rows(archive, path)
                missing = [name for name in cls.FIELDS if name not in header]
                if missing:
                    raise RegistryError('{} has no {}'.format(path, ', '.join(missing)))
                x, y = header.index('ADR_EASTING'), header.index('ADR_NORTHING')
                sample = [row for row, _ in zip(reader, range(cls.SAMPLE))]
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read: {}'.format(path, exc)) from exc
        if not any(cls._placed(row, x, y) for row in sample):
            raise RegistryError('none of the first {} points of {} has a position in LV95 (EPSG:{})'.format(
                len(sample), path, cls.srid))

    @classmethod
    def check_download(cls, path):
        """
        Of a download, every file of the zip unpacked, which checks its CRC:
        swisstopo publishes no checksum, and makes the file anew each
        morning, so one broken where its length is right would pass the
        header and be found only at the import's end, the file that worked
        gone. Seconds.
        """
        cls.check(path)
        try:
            with zipfile.ZipFile(path) as archive:
                broken = archive.testzip()
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read whole: {}'.format(path, exc)) from exc
        if broken is not None:
            raise RegistryError('{} cannot be read whole: {} is broken'.format(path, broken))

    @classmethod
    def data_date(cls, path):
        """The day swisstopo made it, as its CSV in the zip says; the day it was downloaded where that says nothing."""
        with zipfile.ZipFile(path) as archive:
            made = cls._member(archive, path).date_time
        if made[0] <= 1980:
            # what a zip says where it was given no time
            return Registry.data_date(path)
        return date(*made[:3])

    @classmethod
    def points(cls, path, say=print):
        """
        Its points, a list of rows at a time, as registry_points holds them.
        A point planned, without a position or a number, or of a sub-number,
        is left out, and counted.
        """
        left = {'planned': 0, 'of a sub-number': 0, 'with no number or street': 0, 'with no position': 0}
        try:
            with zipfile.ZipFile(path) as archive:
                yield from cls._points(archive, path, left)
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read: {}'.format(path, exc)) from exc
        for why, count in left.items():
            if count:
                say('  {} points {} left out'.format(count, why))

    @classmethod
    def _points(cls, archive, path, left):
        header, reader = cls._rows(archive, path)
        missing = [name for name in cls.FIELDS if name not in header]
        if missing:
            raise RegistryError('{} has no {}'.format(path, ', '.join(missing)))
        at = [header.index(name) for name in cls.FIELDS]
        rows = []
        for row in reader:
            egaid, street_id, street, number, label, municipality, status, x, y = (
                row[i].strip() if i < len(row) else '' for i in at)
            if status != 'real':
                left['planned'] += 1
                continue
            number = ''.join(number.split())
            street = ' '.join(street.split())
            if '.' in number:
                left['of a sub-number'] += 1
                continue
            if not number or not street:
                left['with no number or street'] += 1
                continue
            try:
                x, y = float(x), float(y)
            except ValueError:
                x = y = math.nan
            if not (math.isfinite(x) and math.isfinite(y)):
                left['with no position'] += 1
                continue
            postcode, town = postcode_and_town(label)
            named = cls.street_name(street)
            rows.append((registry_id(cls.code, egaid), number, postcode, street, named,
                         street_id or named.lower(), cls.town(town), municipality, x, y))
            if len(rows) >= cls.BATCH:
                yield rows
                rows = []
        if rows:
            yield rows


class SwissBuildingAddresses(BuildingAddresses):
    code = 'SWISSTOPO'
    attribution = 'swisstopo'
    title = ('Official directory of building addresses (amtliches Gebäudeadressverzeichnis), '
             'Federal Office of Topography swisstopo')
    credit = 'Federal Office of Topography swisstopo'
    url = ('https://data.geo.admin.ch/ch.swisstopo.amtliches-gebaeudeadressverzeichnis/'
           'amtliches-gebaeudeadressverzeichnis_ch/amtliches-gebaeudeadressverzeichnis_ch_2056.csv.zip')
    file_name = 'swisstopo-gebaeudeadressen-ch.csv.zip'


class LiechtensteinBuildingAddresses(BuildingAddresses):
    """
    Liechtenstein's 12,966 addresses of 2026-12-29, all with a number and
    none a sub-number; 516 were not among OSM's. The post names a town of
    Liechtenstein whose name a Swiss one has too with "FL" after it,
    "9493 Mauren FL", and OSM's addresses without: "Mauren".
    """
    code = 'SWISSTOPO-LI'
    attribution = 'Amt für Tiefbau und Geoinformation, Liechtenstein, by swisstopo'
    title = ('Official directory of building addresses of Liechtenstein (amtliches '
             'Gebäudeadressverzeichnis), Amt für Tiefbau und Geoinformation, published by the Federal '
             'Office of Topography swisstopo')
    credit = 'Federal Office of Topography swisstopo; Amt für Tiefbau und Geoinformation, Fürstentum Liechtenstein'
    url = ('https://data.geo.admin.ch/ch.swisstopo.amtliches-gebaeudeadressverzeichnis/'
           'amtliches-gebaeudeadressverzeichnis_li/amtliches-gebaeudeadressverzeichnis_li_2056.csv.zip')
    file_name = 'swisstopo-gebaeudeadressen-li.csv.zip'

    @classmethod
    def town(cls, name):
        return re.sub(r'\s+FL$', '', name)
