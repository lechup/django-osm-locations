"""
Write the United States' census-designated places, for the importer.

    python scripts/us_census_places.py [YEAR]

Reads the US Census Bureau's Gazetteer of places for YEAR (2023 by default)
and writes src/django_osm_locations/data/us_census_places.tsv.gz: each CDP
(LSAD 57), and Puerto Rico's comunidades and zonas urbanas (55, 62), as its
state, its name without " CDP" or the like, its internal point and its area
in square kilometres, land and water. The Gazetteer has no Island Areas: the
Virgin Islands' census areas are not on it, and stay out as before. The importer takes a census area
in OSM as a place only where this list has a CDP of its name inside it (see
importers.united_states). The Gazetteer is a work of the US government, in
the public domain. The list changes with each decennial census and a little
in between: write it again then.
"""
import csv
import gzip
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

URL = 'https://www2.census.gov/geo/docs/maps-data/data/gazetteer/{year}_Gazetteer/{year}_Gaz_place_national.zip'
OUT = Path(__file__).resolve().parents[1] / 'src' / 'django_osm_locations' / 'data' / 'us_census_places.tsv.gz'
#: LSAD codes: a CDP, a comunidad, a zona urbana
DESIGNATED = {'57': ' CDP', '55': ' comunidad', '62': ' zona urbana'}


def main(year='2023'):
    url = URL.format(year=year)
    request = urllib.request.Request(url, headers={'User-Agent': 'osm-extract-check/1.0'})
    with urllib.request.urlopen(request, timeout=120) as answer:
        archive = zipfile.ZipFile(io.BytesIO(answer.read()))
    with archive.open(archive.namelist()[0]) as raw:
        rows = csv.reader(io.TextIOWrapper(raw, encoding='utf-8'), delimiter='\t')
        head = {name.strip(): n for n, name in enumerate(next(rows))}
        places = []
        for row in rows:
            suffix = DESIGNATED.get(row[head['LSAD']])
            if suffix is None:
                continue
            name = row[head['NAME']].strip()
            name = name[:-len(suffix)] if name.endswith(suffix) else name
            km2 = (int(row[head['ALAND']]) + int(row[head['AWATER']])) / 1e6
            places.append((row[head['USPS']], name, row[head['INTPTLAT']].strip(),
                           row[head['INTPTLONG']].strip(), '{:.3f}'.format(km2)))
    places.sort()
    with gzip.open(OUT, 'wt', encoding='utf-8', compresslevel=9) as out:
        out.write('# {}\n# US Census Bureau Gazetteer, census-designated places (LSAD 57, 55, 62); '
                  'public domain\n'.format(url))
        out.write('state\tname\tlat\tlon\tkm2\n')
        for place in places:
            out.write('\t'.join(place) + '\n')
    print('{} places -> {}'.format(len(places), OUT))


if __name__ == '__main__':
    main(*sys.argv[1:])
