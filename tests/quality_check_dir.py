"""
A check directory as the queue leaves it for the judge, small: what the
restores counted, what the checks asked and found, GeoNames and the coverage.
The rows are shaped as real ones from ba-2026-12-07 and es-2026-12-06.
"""
import json

ISO, OLD, NEW = 'ba', 'ba-2026-11-21', 'ba-2026-12-07'

COUNTS = {'addresses': 1119217, 'countries': 1, 'country-subareas': 563, 'place-subareas': 921,
          'places': 49144, 'streets': 69194}


def load_table(counts, pack_suffix='20261207032411'):
    return ''.join('locations-{}-{}-{}{}\n'.format(index, ISO, pack_suffix, ' ' * 8 + str(n))
                   for index, n in counts.items())


def api_row(area, check, q, ok=True, rank=1, detail='Bosna i Hercegovina > Sarajevo'):
    return {'iso': ISO, 'area': area, 'check': check, 'q': q, 'ok': ok, 'rank': rank, 'detail': detail,
            'ms': 12.5}


def api_rows():
    rows = [api_row('country', 'detail', 'bosna-i-hercegovina'),
            api_row('listing', 'total', 'places', detail='api 60686 index 60686'),
            api_row('data', 'city slug shared with a division', 'sarajevo', ok=None, rank=None, detail=0)]
    rows += [api_row('cities', 'name', city) for city in ('Sarajevo', 'Banja Luka', 'Tuzla', 'Zenica', 'Mostar')]
    rows += [api_row('streets', 'street city', '{} Sarajevo'.format(street))
             for street in ('Ferhadija', 'Titova', 'Zelenih beretki', 'Maršala Tita', 'Obala Kulina bana',
                            'Hamdije Kreševljakovića', 'Branilaca Sarajeva', 'Mula Mustafe Bašeskije',
                            'Alipašina', 'Kranjčevićeva')]
    rows += [api_row('addresses', 'street number, city', 'Ferhadija {}, Sarajevo'.format(n)) for n in range(1, 21)]
    return rows


def search_row(q, rank=1, kind='street', city='Sarajevo'):
    return {'iso': ISO, 'kind': kind, 'city': city, 'q': q, 'expected': q.split(' Sarajevo')[0], 'rank': rank,
            'top': {'type': 'streets', 'name': q, 'path': 'Bosna i Hercegovina > Sarajevo > ' + q}}


def search_rows(n=25):
    return [search_row('Street {} Sarajevo'.format(i)) for i in range(n)]


def geonames_result(towns=100, missing=3, swallowed=1):
    missing_list = [{'name': 'Town {}'.format(i), 'pop': 9000 - i, 'code': 'PPL', 'lat': 44.0, 'lon': 18.0,
                     'namesake_km': 12.0 if i < swallowed else None, 'namesake': 'town-{}'.format(i) if i < swallowed else None,
                     'namesake_border': False} for i in range(missing)]
    return {'towns': towns, 'border': towns - missing - 5, 'point': 5, 'missing': missing,
            'missing_list': missing_list}


def coverage(municipalities=99.97, gaps=None):
    return {
        'country': 'Bosna i Hercegovina / Босна и Херцеговина', 'iso2': 'BA', 'extract': None,
        'country_km2': 51209.1,
        'outside': [{'relation': 2528143, 'name': 'Brčko distrikt', 'km2': 493.3}],
        'tiers': {
            'regions': {'levels': [['countrysubarea', [4]]], 'none': False, 'covered_km2': 51209.1, 'gaps_km2': 0.0,
                        'water_km2': 0, 'coverage': 100.0, 'gaps': []},
            'municipalities': {'levels': [['countrysubarea', [6, 7]]], 'none': False, 'covered_km2': 51195.1,
                               'gaps_km2': 14.0, 'water_km2': 0.0, 'coverage': municipalities,
                               'gaps': gaps if gaps is not None else [
                                   {'km2': 14.0, 'water_km2': 0.0, 'lon': 17.5925, 'lat': 42.9112,
                                    'inside': 'Federacija Bosne i Hercegovine (countrysubarea 4)'}]},
        },
    }


RUN_LOG = """\
=============== creating locations_ba from locations_template 2026-12-07 04:08:10 ===============
CREATE DATABASE
=============== import bosnia-herzegovina 2026-12-07 04:08:40 ===============
import finished with status 0; peak pressure %
=============== clip bosnia-herzegovina 2026-12-07 04:12:40 ===============
=============== coverage bosnia-herzegovina 2026-12-07 04:13:00 ===============
=============== recalculate bosnia-herzegovina 2026-12-07 04:13:10 ===============
=============== opensearch up 2026-12-07 04:20:10 ===============
=============== reindex bosnia-herzegovina 2026-12-07 04:20:40 ===============
=============== snapshot ba-2026-12-07 2026-12-07 04:23:40 ===============
=============== pack ba-2026-12-07 2026-12-07 04:24:40 ===============
=============== indexes of bosnia-herzegovina removed 2026-12-07 04:25:00 ===============
=============== done, locations_ba dropped 2026-12-07 04:25:02 ===============
"""

RECALCULATE_LOG = """\
21:13:10 - areas and lengths...
  areas and lengths took 0:00:21.761479
21:13:32 - addresses inherit from their place...
  addresses inherit from their place took 1:24:32.339416
"""


def write_check_dir(path, *, counts_old=None, counts_new=None, api_old=None, api_new=None,
                    search_old=None, search_new=None, geonames=None, cov='default', logs=True,
                    documents_old=None, documents_new=None):
    """
    Write a check directory into ``path``; every part can be replaced, or left out with False.
    The documents the checks counted are written only where given, as before 0.4.17 none were.
    """
    counts_old = COUNTS if counts_old is None else counts_old
    counts_new = dict(COUNTS, **{'place-subareas': 3953, 'places': 60686}) if counts_new is None else counts_new
    parts = {
        'load-old.txt': counts_old is not False and load_table(counts_old, '20261121094232'),
        'load-new.txt': counts_new is not False and load_table(counts_new),
        'api-old.jsonl': api_old, 'api-new.jsonl': api_new,
        'search-old.jsonl': search_old, 'search-new.jsonl': search_new,
        'documents-old.json': documents_old is not None and json.dumps(documents_old or {}),
        'documents-new.json': documents_new is not None and json.dumps(documents_new or {}),
    }
    for name in ('api-old.jsonl', 'api-new.jsonl'):
        if parts[name] is None:
            parts[name] = api_rows()
    for name in ('search-old.jsonl', 'search-new.jsonl'):
        if parts[name] is None:
            parts[name] = search_rows()
    for name, value in parts.items():
        if value is False:
            continue
        with open(str(path / name), 'w', encoding='utf-8') as f:
            if isinstance(value, str):
                f.write(value)
            else:
                f.writelines(json.dumps(row, ensure_ascii=False) + '\n' for row in value)
    if geonames is not False:
        geonames = geonames or {OLD: geonames_result(missing=5, swallowed=2), NEW: geonames_result()}
        (path / 'geonames.json').write_text(json.dumps(geonames), encoding='utf-8')
    if cov == 'default':
        cov = coverage()
    if cov is not False:
        (path / 'coverage-{}.json'.format(ISO)).write_text(json.dumps(cov, ensure_ascii=False), encoding='utf-8')
    if logs:
        (path / 'run.log').write_text(RUN_LOG, encoding='utf-8')
        (path / 'recalculate-{}.log'.format(ISO)).write_text(RECALCULATE_LOG, encoding='utf-8')
    return str(path)
