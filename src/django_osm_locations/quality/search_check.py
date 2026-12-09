"""
Search check for one loaded country: its 10 largest cities, and in each of them
districts, streets and addresses looked up the way a person would type them.

Cases come from the loaded indexes (seeded, so a rerun asks the same), plus a
short hand-written list of names everyone knows. Each query goes through the
real SearchView in-process; the rank of the expected (type, slug) is recorded,
None when it is not in the first 20.

Run by ``locations_check_pack``; it was ``search_check.py`` beside the run.
"""
import json
import random
import unicodedata

from django.test import RequestFactory

from ..api.views import SearchView
from ..search.client import get_client, get_index_prefix
from .samples import Samples, addressed_to

SEED = 20261018
CITIES, PER_CITY, PAGE = 10, 3, 20

GOLDEN = {
    'pl': [('Kraków, Kazimierz', 'Kazimierz'), ('Warszawa, Mokotów', 'Mokotów'),
           ('Gdańsk, Wrzeszcz', 'Wrzeszcz Górny'), ('Wrocław, Krzyki', 'Krzyki')],
    # Schwabing itself since v0.4.0, a place=suburb point; before, Schwabing-West
    'de': [('Berlin, Kreuzberg', 'Kreuzberg'), ('München, Schwabing', 'Schwabing'),
           ('Hamburg, Altona', 'Altona')],
    'at': [('Wien, Leopoldstadt', 'Leopoldstadt')],
    'cz': [('Praha, Žižkov', 'Žižkov')],
    'hu': [('Budapest, Erzsébetváros', 'VII. kerület')],
    'fr': [('Paris, Montmartre', 'Montmartre'), ('Lyon, Croix-Rousse', 'Croix-Rousse')],
    'it': [('Roma, Trastevere', 'Trastevere')],
    'es': [('Madrid, Salamanca', 'Salamanca'), ('Barcelona, Gràcia', 'Gràcia')],
    'gb': [('London, Camden', 'London Borough of Camden'), ('Manchester, Didsbury', 'Didsbury')],
    'nl': [('Amsterdam, Jordaan', 'Jordaan')],
    'be': [('Bruxelles, Ixelles', 'Ixelles - Elsene')],
    'se': [('Stockholm, Södermalm', 'Södermalm')],
    'dk': [('København, Nørrebro', 'Nørrebro')],
    'no': [('Oslo, Grünerløkka', 'Grünerløkka')],
    'fi': [('Helsinki, Kallio', 'Kallio')],
    'pt': [('Lisboa, Alfama', 'Alfama')],
    'ua': [('Київ, Поділ', 'Подільський район')],
}


def plain(text):
    """Without diacritics, for Latin script only: what a keyboard without them types."""
    stripped = ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c))
    stripped = stripped.replace('ł', 'l').replace('Ł', 'L').replace('ø', 'o').replace('đ', 'd')
    if stripped == text or not all(ord(c) < 0x250 for c in stripped):
        return None
    return stripped



def run(iso, out_path, samples_path=None, strict_city=True):
    """
    Search the pack loaded under this app's index prefix and append a record
    per query to ``out_path``, as JSON lines. ``samples_path`` and
    ``strict_city`` as for api_check.run.
    """
    ISO = iso
    #: sample a city's districts, streets and addresses from the city, not from whatever shares its slug
    STRICT_CITY = strict_city
    prefix = get_index_prefix()
    client = get_client(timeout=120)
    view = SearchView.as_view()
    factory = RequestFactory()

    def search(index, body):
        if not client.indices.exists(index=prefix + '-' + index):
            return []  # the US country's pack is that country alone
        return client.search(index=prefix + '-' + index, body=body)['hits']['hits']

    samples = Samples(search, samples_path)

    def largest_cities():
        hits = lambda: search('places', {'size': CITIES, 'sort': [{'population': {'order': 'desc', 'missing': '_last'}},
                                                                  {'area': {'order': 'desc', 'missing': '_last'}}],
                                         '_source': ['name', 'slug', 'population', 'osm']})
        return samples('places', lambda: [h['_source'] for h in hits()])

    def in_city(city_slug):
        if STRICT_CITY:
            return {'nested': {'path': 'ancestry', 'query': {'bool': {'filter': [
                {'term': {'ancestry.level': 'place'}}, {'term': {'ancestry.slug': city_slug}}]}}}}
        return {'term': {'ancestry_slugs': city_slug}}

    def sample(index, city_slug, n, fields):
        body = {'size': n, '_source': fields + ['osm'], 'query': {'function_score': {
            'query': {'bool': {'filter': [in_city(city_slug)]}},
            'random_score': {'seed': SEED, 'field': '_seq_no'}, 'boost_mode': 'replace'}}}
        return samples(index, lambda: [h['_source'] for h in search(index, body)])

    def rank(q, expected_type, expected_slug=None, expected_name=None, city=None, city_name=None):
        request = factory.get('/api/search/', {'q': q, 'page_size': PAGE})
        response = view(request)
        results = response.data.get('results', []) if response.status_code == 200 else []
        for i, hit in enumerate(results, 1):
            if hit.get('type') != expected_type:
                continue
            # the same slug can be another town's: "szeroka-24" is in many; one
            # addressed to the city by its post town is the one asked for
            if city and not addressed_to(hit, city_name):
                if city not in (hit.get('ancestry_slugs') or []):
                    continue
                if STRICT_CITY and not any(e['level'] == 'place' and e['slug'] == city
                                           for e in hit.get('ancestry') or []):
                    continue
            if expected_slug and hit.get('slug') == expected_slug:
                return i, results[0]
            if expected_name and hit.get('name') == expected_name:
                return i, results[0]
        return None, (results[0] if results else None)

    out = open(out_path, 'a', encoding='utf-8')

    def record(kind, city, q, expected, found, top):
        out.write(json.dumps({
            'iso': ISO, 'kind': kind, 'city': city, 'q': q, 'expected': expected, 'rank': found,
            'top': top and {'type': top.get('type'), 'name': top.get('name'),
                            'path': ' > '.join(top.get('path') or [])},
        }, ensure_ascii=False) + '\n')

    def ask(kind, city, queries, expected_type, slug, label, city_slug, by_name=False):
        for q in queries:
            if not q:
                continue
            # a city's street is often several ways, each its own document: any of
            # them, by name and inside the city, is the street asked for
            found, top = rank(q, expected_type, expected_slug=slug, city=city_slug, city_name=city,
                              expected_name=label if by_name else None)
            record(kind, city, q, label, found, top)

    random.seed(SEED)
    for city in largest_cities():
        c, cs = city['name'], city['slug']
        for d in sample('place-subareas', cs, PER_CITY, ['name', 'slug']):
            ask('district', c, ['{}, {}'.format(c, d['name']), '{} {}'.format(d['name'], c),
                                plain('{}, {}'.format(c, d['name']))],
                'place-subareas', d['slug'], d['name'], cs)
        for s in sample('streets', cs, PER_CITY, ['name', 'slug']):
            ask('street', c, ['{} {}'.format(s['name'], c), plain('{} {}'.format(s['name'], c))],
                'streets', s['slug'], s['name'], cs, by_name=True)
        for a in sample('addresses', cs, PER_CITY, ['name', 'slug', 'street_name', 'house_number']):
            street = a.get('street_name') or a['name']
            number = a.get('house_number') or ''
            q = '{} {}, {}'.format(street, number, c).replace(' ,', ',')
            ask('address', c, [q, plain(q)], 'addresses', a['slug'], a['name'], cs)

    for q, name in GOLDEN.get(ISO, []):
        found, top = rank(q, 'place-subareas', expected_name=name)
        record('golden', None, q, name, found, top)
    out.close()
    samples.save()
