"""
Finland's addresses, from Ryhti, the built environment's register of the
Finnish Environment Institute (Syke): its open addresses, a file of the whole
country made each morning.

Under CC BY 4.0, credited "Lähde: Syke Ryhti". It gives a point for each
building of an address, 3.9 million of them for 1.9 million addresses in
December 2026, and a street's name in Finnish, in Swedish, or in both where
the municipality is bilingual. OSM had 853,588 addresses in Finland then, and
1,094,393 of Ryhti's houses were not among them.

A house is one address however many buildings it has: the point of them
nearest their middle stands for it (PointRegister.ONE_POINT_PER_ID), and its
id is made of the address, which stays as the buildings come and go. It is
paired by its street in either language and its number, not its town: Ryhti's
is the post office's, which is no settlement's name OSM gives an address. A
street OSM has no name for is named in both, "Kirkkotie / Kyrkvägen".
"""
import csv
import gzip
import hashlib
import os
import re
import struct
from datetime import datetime

from . import RegistryError
from .points import PointRegister

#: A postcode as Finland writes it.
POSTCODE = re.compile(r'^\d{5}$')


def registry_id(municipality, postcode, number, name):
    """
    The id of an address, the same for each of its buildings and in every
    file: by its street's first name, which stays where a second is given.
    """
    key = '|'.join((municipality, postcode, re.sub(r'\s+', '', number.lower()), ' '.join(name.lower().split())))
    return 'RYHTI:' + hashlib.md5(key.encode('utf-8')).hexdigest()


def house_number(number, letter, number2, letter2):
    """Its number as Ryhti writes it in the address: 41a, 76-78, 3b-c."""
    if not number:
        return ''
    second = number2 + letter2
    return number + letter + ('-' + second if second else '')


def town(name):
    """A post office's name as a town's is written: YLÄ-KOLKKI is Ylä-Kolkki."""
    return '-'.join(' '.join(word.capitalize() for word in part.split(' ')) for part in name.strip().split('-'))


class Ryhti(PointRegister):
    code = 'RYHTI'
    attribution = 'Syke Ryhti'
    title = 'Ryhti open addresses (open_address), Finnish Environment Institute (Syke)'
    credit = 'Lähde: Syke Ryhti'
    licence = 'Creative Commons Attribution 4.0 International (CC BY 4.0)'
    licence_url = 'https://creativecommons.org/licenses/by/4.0/'
    changes = ('Only the houses OpenStreetMap does not have were added, one point for each address where '
               'Ryhti has one for each of its buildings, their street named as OpenStreetMap names it '
               'where it does; OpenStreetMap\'s addresses without a postcode were given Ryhti\'s.')
    url = 'https://paikkatiedot.ymparisto.fi/geoserver/www/open_address.csv.gz'
    file_name = 'ryhti-open-address.csv.gz'
    #: ETRS-TM35FIN, in metres
    srid = 3067
    KEY_BY_SETTLEMENT = False
    NAME_SEPARATOR = ' / '
    ONE_POINT_PER_ID = True
    FIELDS = ('X', 'Y', 'location_srid', 'address_name_fin', 'address_name_swe', 'postal_office_fin',
              'postal_office_swe', 'number_part_of_address_number', 'subdivision_letter_of_address_number',
              'number_part_of_address_number2', 'subdivision_letter_of_address_number2', 'municipality_number',
              'postal_code')
    #: Points read from the file at a time.
    BATCH = 500_000

    @classmethod
    def check(cls, path):
        """A gzip whose first line names the columns read from it: as Syke names them."""
        try:
            with gzip.open(path, 'rt', encoding='utf-8', newline='') as file:
                header = next(csv.reader(file), [])
        except (OSError, EOFError, UnicodeDecodeError, csv.Error) as exc:
            raise RegistryError('{} cannot be read: {}'.format(path, exc)) from exc
        missing = [name for name in cls.FIELDS if name not in header]
        if missing:
            raise RegistryError('{} has no {}'.format(path, ', '.join(missing)))

    @classmethod
    def data_date(cls, path):
        """The day Syke made it, as its gzip says; the day it was downloaded where that says nothing."""
        with open(path, 'rb') as file:
            head = file.read(10)
        stamp = struct.unpack('<I', head[4:8])[0] if len(head) == 10 and head[:2] == b'\x1f\x8b' else 0
        return (datetime.fromtimestamp(stamp) if stamp else datetime.fromtimestamp(os.path.getmtime(path))).date()

    @classmethod
    def points(cls, path, say=print):
        """
        Its points, a list of rows at a time, as registry_points holds them:
        an address's buildings under the address's one id. A point with no
        position, number or street is left out, and counted.
        """
        left = {'with no position': 0, 'with no number or street': 0, 'in another coordinate system': 0}
        with gzip.open(path, 'rt', encoding='utf-8', newline='') as file:
            reader = csv.reader(file)
            header = next(reader)
            at = [header.index(name) for name in cls.FIELDS]
            rows = []
            for row in reader:
                (x, y, srid, fin, swe, office_fin, office_swe, number, letter, number2, letter2,
                 municipality, postcode) = (row[i].strip() if i < len(row) else '' for i in at)
                try:
                    x, y = float(x), float(y)
                except ValueError:
                    left['with no position'] += 1
                    continue
                if srid and srid != str(cls.srid):
                    left['in another coordinate system'] += 1
                    continue
                number = house_number(number, letter, number2, letter2)
                names = [name for name in (fin, swe) if name]
                if not number or not names:
                    left['with no number or street'] += 1
                    continue
                named = cls.NAME_SEPARATOR.join(dict.fromkeys(names))
                postcode = postcode if POSTCODE.match(postcode) else ''
                # the post office of the language it is named in
                settlement = town(office_fin if fin else office_swe or office_fin)
                rows.append((registry_id(municipality, postcode, number, names[0]), number, postcode, named, named,
                             named.lower(), settlement, '{}|{}'.format(municipality, postcode), x, y))
                if len(rows) >= cls.BATCH:
                    yield rows
                    rows = []
            if rows:
                yield rows
        for why, count in left.items():
            if count:
                say('  {} points {} left out'.format(count, why))
