"""
Belgium's addresses, from BeST-Address (Belgian Streets and Addresses), which
the FPS BOSA makes each week of the three regions' registers: Flanders' of
Digitaal Vlaanderen (its Adressenregister), Wallonia's of the SPW (ICAR) and
Brussels' of paradigm.brussels (BeSt Brussels). A zip of one CSV for each
region, its points in Belgian Lambert 2008 (EPSG:3812) and WGS 84.

Under CC BY 4.0, BOSA's; and each region credited as its own licence asks of
its data, BOSA's as they are: "Bron: Digitaal Vlaanderen" (the Flemish model
licence for free reuse), SPW's words with the date of its data (CC BY 4.0),
and Brussels' source, whose data are CC0, all the same -- the maintainer's
choice.

Of its 4.61 million houses of December 2026 (7.19 million rows: a row for
each letter box of a house, "RDC", "0003"), 606,665 were not among OSM's
4.09 million: 345,720 in Flanders, 259,510 in Wallonia and 1,435 in
Brussels, whose houses OSM imported early. A house is the row of its number
with no box, or the first of its boxes where it has none; an address
proposed, retired or rejected is left out.

Its id is the address's BeST id, of up to eight digits, whole in the eight
characters a slug takes (registry_token). It is paired by its street and
number, not its town, and named as OSM names Belgium's streets: in Dutch in
Flanders, in French in Wallonia and in German in its German-speaking
Community, and in Brussels in both, "Rue Laneau - Laneaustraat", paired by
either. Its town is its municipality's name in Flanders, where OSM's houses
name one; in Wallonia the post's, the section of the municipality ("Jambes"
of Namur), as OSM's do, and in the German-speaking Community its
municipality's German name ("Sankt Vith"); in Brussels the commune's, in
both languages where they differ. A house of letter boxes alone takes the
least id of them.
"""
import csv
import io
import math
import os
import re
import zipfile
import zlib

from . import Registry, RegistryError
from .points import PointRegister

#: A postcode as the Belgian post writes it.
POSTCODE = re.compile(r'^\d{4}$')
#: What a file that cannot be read as a zip of text raises.
UNREADABLE = (OSError, EOFError, zipfile.BadZipFile, zlib.error, UnicodeDecodeError, csv.Error)
#: Belgian Lambert 2008's reach about the country, in metres: a point in
#: Lambert 72 (EPSG:31370), 500 km less in each, or in degrees, is outside it.
BOUNDS = (500_000, 500_000, 800_000, 800_000)
#: The German-speaking Community's nine municipalities, by their NIS codes --
#: Eupen, Kelmis, Lontzen, Raeren, Amel, Büllingen, Bütgenbach, Burg-Reuland,
#: Sankt Vith -- whose streets and towns OSM names in German. BeST names their
#: streets in German too (and no other's, in December 2026), and gives them
#: no section of the post.
GERMAN_SPEAKING = frozenset(('63001', '63012', '63013', '63023', '63040', '63048', '63061', '63067', '63087'))
#: "(7033)" after a Walloon section's name, where two share it, and the
#: underscore after Liège's of the city itself ("Liège_", 45,440 of them).
POSTCODE_AFTER = re.compile(r'(\s*\(\d{4}\)|_+)$')


def joined(*names):
    """Names of one thing in two languages as Brussels writes them: "Rue Laneau - Laneaustraat"; one where they agree."""
    found = []
    for name in names:
        name = ' '.join((name or '').split())
        if name and name not in found:
            found.append(name)
    return ' - '.join(found)


def _id(point):
    """A point's BeST id, as a number: ``BEST-VLG:1234567`` is 1234567."""
    local = point[0].partition(':')[2]
    return int(local) if local.isdigit() else float('inf')


class Best(PointRegister):
    """A region's file of BeST-Address, as BOSA writes it: its CSV, in its zip."""
    licence = ('Creative Commons Attribution 4.0 International (CC BY 4.0), BeST-Address\'s, of FPS BOSA')
    licence_url = 'https://creativecommons.org/licenses/by/4.0/'
    changes = ('Only the houses OpenStreetMap does not have were added, one for each house and not for each '
               'of its letter boxes, those proposed, retired or rejected left out, their street named as '
               'OpenStreetMap names it where it does; OpenStreetMap\'s addresses without a postcode were given '
               'the register\'s.')
    #: Belgian Lambert 2008, in metres
    srid = 3812
    KEY_BY_SETTLEMENT = False
    FIELDS = ('EPSG:3812_x', 'EPSG:3812_y', 'address_id', 'box_number', 'house_number', 'municipality_id',
              'municipality_name_de', 'municipality_name_fr', 'municipality_name_nl', 'postcode',
              'postname_fr', 'postname_nl', 'street_id', 'streetname_de', 'streetname_fr', 'streetname_nl',
              'status')
    #: Points read from the file at a time.
    BATCH = 500_000
    #: How many of its points with a position outside Belgian Lambert 2008
    #: check() takes for a file in another coordinate system.
    OUTSIDE = 1000

    @classmethod
    def street(cls, row):
        """Its street's name as OSM would name it, of ``row`` (a dict of FIELDS)."""
        raise NotImplementedError

    @classmethod
    def town(cls, row):
        """Its town's name as OSM's houses there name it, of ``row``."""
        raise NotImplementedError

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
        """Its header, and a reader of the rest; RegistryError where the header lacks a column read."""
        file = io.TextIOWrapper(archive.open(cls._member(archive, path)), encoding='utf-8-sig', newline='')
        reader = csv.reader(file)
        header = next(reader, [])
        missing = [name for name in cls.FIELDS if name not in header]
        if missing:
            raise RegistryError('{} has no {}'.format(path, ', '.join(missing)))
        return [header.index(name) for name in cls.FIELDS], reader

    @staticmethod
    def _placed(x, y):
        """Whether a point is where one of Belgium can be, in Belgian Lambert 2008."""
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return False
        return BOUNDS[0] <= x <= BOUNDS[2] and BOUNDS[1] <= y <= BOUNDS[3]

    @classmethod
    def check(cls, path):
        """
        A zip of one CSV whose first line names the columns read from it, as
        BOSA names them, and a point of it it can read: one in another
        coordinate system would put every point it adds outside the country.
        Past those with no position, at (0, 0) (130,462 of Wallonia's, in
        December 2026), in whatever order the file has them, until OUTSIDE
        of those with one are not in Belgian Lambert 2008: the whole file
        only where none has a position.
        """
        try:
            with zipfile.ZipFile(path) as archive:
                at, reader = cls._rows(archive, path)
                read = outside = 0
                for line in reader:
                    read += 1
                    x, y = (line[i] if i < len(line) else '' for i in at[:2])
                    if cls._placed(x, y):
                        return
                    try:
                        positioned = float(x) != 0 or float(y) != 0
                    except ValueError:
                        positioned = False
                    outside += positioned
                    if outside >= cls.OUTSIDE:
                        break
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read: {}'.format(path, exc)) from exc
        raise RegistryError('none of the first {} points of {} has a position in Belgian Lambert 2008 '
                            '(EPSG:{})'.format(read, path, cls.srid))

    @classmethod
    def check_download(cls, path):
        """
        Of a download, every file of the zip unpacked, which checks its CRC,
        and read whole as text: BOSA publishes no checksum, and makes the
        file anew each week. Seconds.
        """
        cls.check(path)
        try:
            with zipfile.ZipFile(path) as archive:
                broken = archive.testzip()
                if broken is None:
                    with io.TextIOWrapper(archive.open(cls._member(archive, path)), encoding='utf-8-sig',
                                          newline='') as text:
                        while text.read(1 << 20):
                            pass
        except UNREADABLE as exc:
            raise RegistryError('{} cannot be read whole: {}'.format(path, exc)) from exc
        if broken is not None:
            raise RegistryError('{} cannot be read whole: {} is broken'.format(path, broken))
        if cls.needs_date and os.path.exists(cls.path()):
            # one whose credit needs its date replaces a file only with one
            try:
                cls.data_date(path)
            except (RegistryError, *UNREADABLE) as exc:
                raise RegistryError('{} gives no date of its data, which its credit needs: {}'.format(
                    path, exc)) from exc

    @classmethod
    def data_date(cls, path):
        """
        The day BOSA made it, as its CSV in the zip says; where that says
        nothing, the day it was downloaded, or, of a register whose credit
        carries the date (needs_date), RegistryError: not a day that is not
        its data's.
        """
        from datetime import date

        with zipfile.ZipFile(path) as archive:
            made = cls._member(archive, path).date_time
        if made[0] <= 1980:
            # what a zip says where it was given no time
            if cls.needs_date:
                raise RegistryError('{} does not say when BOSA made it'.format(path))
            return Registry.data_date(path)
        return date(*made[:3])

    @classmethod
    def edition_date(cls, path, say=print):
        """
        As a register's, but of one whose credit carries the date, None where
        it cannot be told, said, and not the day it was downloaded: no pack
        is made of it (needs_date).
        """
        if not cls.needs_date:
            return super().edition_date(path, say=say)
        try:
            return cls.data_date(path)
        except (RegistryError, *UNREADABLE) as exc:
            say('  the date of its data cannot be told, and is not noted: {}'.format(exc))
            return None

    @classmethod
    def points(cls, path, say=print):
        """
        Its points, a list of rows at a time, as registry_points holds them:
        a house's, of its row with no letter box, or of its first box where
        it has none. One not current, with no number, street or position, or
        a box of a house, is left out, and counted.
        """
        left = {'proposed, retired or rejected': 0, 'with no number or street': 0, 'with no position': 0,
                'of a letter box, or a house again': 0}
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
        at, reader = cls._rows(archive, path)
        # the houses with a row of no box, and the first box of those with
        # none yet: a box's row is near its house's in the file, and those
        # held stay few (92,000 at most, Brussels')
        houses, boxes = set(), {}
        rows = []
        for line in reader:
            row = dict(zip(cls.FIELDS, (line[i].strip() if i < len(line) else '' for i in at)))
            if row['status'] != 'current':
                left['proposed, retired or rejected'] += 1
                continue
            number = ' '.join(row['house_number'].split())
            street = cls.street(row)
            if not number or not street:
                left['with no number or street'] += 1
                continue
            try:
                x, y = float(row['EPSG:3812_x']), float(row['EPSG:3812_y'])
            except ValueError:
                x = y = math.nan
            if not (math.isfinite(x) and math.isfinite(y)) or not cls._placed(x, y):
                left['with no position'] += 1
                continue
            key = (row['municipality_id'], row['street_id'] or street.lower(), number)
            if key in houses:
                left['of a letter box, or a house again'] += 1
                continue
            postcode = row['postcode'] if POSTCODE.match(row['postcode']) else ''
            point = ('{}:{}'.format(cls.code, row['address_id'] if row['address_id'].isdigit() else ''),
                     number, postcode, street, cls.street_name(street), key[1], cls.town(row),
                     row['municipality_id'], x, y)
            if row['box_number']:
                # of a house of boxes alone, the one of the least id, whatever
                # the order of the file, so that its id stays from one to the next
                held = boxes.get(key)
                if held is not None:
                    left['of a letter box, or a house again'] += 1
                if held is None or _id(point) < _id(held):
                    boxes[key] = point
                continue
            houses.add(key)
            if boxes.pop(key, None) is not None:
                left['of a letter box, or a house again'] += 1
            rows.append(point)
            if len(rows) >= cls.BATCH:
                yield rows
                rows = []
        # houses of boxes alone
        rows.extend(boxes.values())
        if rows:
            yield rows


class BestFlanders(Best):
    """Flanders' addresses, Digitaal Vlaanderen's, in Dutch, in their municipality."""
    code = 'BEST-VLG'
    attribution = 'BeST-Address (FPS BOSA), of Digitaal Vlaanderen'
    title = ('BeST-Address, FPS BOSA: the addresses of Flanders, of the Adressenregister of Digitaal '
             'Vlaanderen')
    credit = 'BeST-Address, FPS BOSA; Bron: Digitaal Vlaanderen'
    licence = (Best.licence + '; of Digitaal Vlaanderen\'s data, the Modellicentie Gratis Hergebruik '
               'Vlaanderen v1.0')
    url = 'https://opendata.bosa.be/download/best/openaddress-bevlg.zip'
    file_name = 'best-openaddress-bevlg.zip'

    @classmethod
    def street(cls, row):
        return ' '.join(row['streetname_nl'].split())

    @classmethod
    def town(cls, row):
        return ' '.join(row['municipality_name_nl'].split())


class BestWallonia(Best):
    """
    Wallonia's addresses, the SPW's: in French, in the post's section of
    their municipality; in the German-speaking Community's nine
    municipalities in German, street and town, as OSM's houses there are
    (Hauptstraße in Sankt Vith, not Saint-Vith).
    """
    code = 'BEST-WAL'
    attribution = 'BeST-Address (FPS BOSA), of the Service public de Wallonie (SPW)'
    title = ('BeST-Address, FPS BOSA: the addresses of Wallonia, of ICAR, the Service public de Wallonie\'s '
             'address points')
    credit = ('BeST-Address, FPS BOSA; Source : Service public de Wallonie (SPW) - ICAR - Points d\'adresses '
              '({date}) - https://geodata.wallonie.be/id/2998bccd-dae4-49fb-b6a5-867e6c37680f')
    #: SPW's words ask for the date of its data: BeST's, which is made of them
    needs_date = True
    url = 'https://opendata.bosa.be/download/best/openaddress-bewal.zip'
    file_name = 'best-openaddress-bewal.zip'

    @classmethod
    def credit_of(cls, day):
        return cls.credit.format(date=day.strftime('%d/%m/%Y') if day is not None else 'date inconnue')

    @classmethod
    def street(cls, row):
        german = row['municipality_id'] in GERMAN_SPEAKING and row['streetname_de']
        return ' '.join((german or row['streetname_fr'] or row['streetname_de']).split())

    @classmethod
    def town(cls, row):
        if row['municipality_id'] in GERMAN_SPEAKING and row['municipality_name_de']:
            return ' '.join(row['municipality_name_de'].split())
        section = POSTCODE_AFTER.sub('', ' '.join(row['postname_fr'].split()))
        return section or ' '.join(row['municipality_name_fr'].split())


class BestBrussels(Best):
    """
    Brussels' addresses, paradigm.brussels': named in French and Dutch, as
    OSM names them there, "Rue Laneau - Laneaustraat", and paired by either.
    """
    code = 'BEST-BRU'
    attribution = 'BeST-Address (FPS BOSA), of paradigm.brussels'
    title = 'BeST-Address, FPS BOSA: the addresses of the Brussels-Capital Region, of BeSt Brussels, paradigm.brussels'
    credit = 'BeST-Address, FPS BOSA; BeSt Brussels, paradigm.brussels'
    licence = Best.licence + '; of paradigm.brussels\' data, CC0 1.0'
    url = 'https://opendata.bosa.be/download/best/openaddress-bebru.zip'
    file_name = 'best-openaddress-bebru.zip'
    NAME_SEPARATOR = ' - '

    @classmethod
    def street(cls, row):
        return joined(row['streetname_fr'], row['streetname_nl'])

    @classmethod
    def town(cls, row):
        return joined(row['municipality_name_fr'], row['municipality_name_nl'])
