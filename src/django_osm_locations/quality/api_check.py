"""
Whole-API check against one loaded pack: every endpoint and parameter asked of
real data, each answer judged against the index itself.

Requests go through the real URLconf and views in-process. Every record says
which area and check it belongs to, whether it passed (None when it only
measures something), and enough detail to see why.

Poland and seventeen rich countries get more (known.py): their
administrative counts, names everyone knows, and the ways people there type an
address -- "ul.", "Str.", a postcode, a flat number, a number before the
street.

Run by ``locations_check_pack``; it was ``api_check.py`` beside the run.
"""
import json
import math
import os
import re
import time
import unicodedata

from django.conf import settings
from django.test import RequestFactory, override_settings
from django.urls import resolve

from ..api.street_words import fold
from ..search.client import get_client, get_index_prefix
from ..utils.twins import TWIN_OF
from .known import HABITS, KNOWN
from .samples import Samples, addressed_to

SEED = 20261031
CITIES, PER_CITY = 10, 5


#: What each type is worth to the known questions when its whole name is
#: typed: the API's weights as they were settled (DEFAULT_TYPE_BOOSTS,
#: and DIVISION_NAMED_WEIGHT of 2026-12-09), kept here rather than read from
#: the API, which the questions are there to check -- weights changed there
#: would otherwise change what the questions expect with them.
NAMED_WEIGHTS = {'countries': 8.0, 'country-subareas': 5.0, 'places': 4.0, 'place-subareas': 2.0}
DIVISION_NAMED = 0.5
#: The people a place, a district or a country counts as at least (the
#: user's choice of 2026-12-19; api.queries.SIZELESS_PEOPLE), and how much a
#: size under it still counts (api.queries.SIZELESS_SLOPE).
LEAST_PEOPLE = {'countries': 30, 'places': 30, 'place-subareas': 30}
LEAST_SLOPE = 0.001


def weighed(location, typed=None):
    """
    What the API makes of ``location`` for ``typed``, before the text: its
    type's weight, a division's halved where ``typed`` is its whole name or
    a translation of it (api.queries.division_named_functions), times log2p
    of its size -- its people, else its place's, else its area, and for a
    place or a district at least LEAST_PEOPLE (api.queries.apply_scoring).
    """
    kind = location.get('type')
    weight = NAMED_WEIGHTS.get(kind, 1.0)
    if kind == 'country-subareas' and typed:
        names = [location.get('name')] + list(location.get('names_all') or [])
        if fold(' '.join(typed.split())) in {fold(n) for n in names if n}:
            weight *= DIVISION_NAMED
    people = location.get('population') or 0
    if kind == 'place-subareas' and location.get('place_population'):
        people = 0
    size = people or location.get('place_population') or location.get('area') or 0
    least = LEAST_PEOPLE.get(kind, 0)
    if size < least:
        return weight * math.log10(2 + least) * math.log(2 + LEAST_SLOPE * size) / math.log(2 + LEAST_SLOPE * least)
    return weight * math.log10(2 + size)


def plain(text):
    """Without diacritics, for Latin script only: what a keyboard without them types."""
    stripped = ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c))
    for letter, typed in (('ł', 'l'), ('ø', 'o'), ('đ', 'd'), ('ð', 'd'), ('þ', 'th'), ('æ', 'ae'),
                          ('œ', 'oe'), ('ß', 'ss')):
        stripped = stripped.replace(letter, typed).replace(letter.upper(), typed.capitalize())
    if stripped == text or not all(ord(c) < 0x250 for c in stripped):
        return None
    return stripped


def find(hits, predicate):
    """1-based rank of the first hit the predicate accepts, or None."""
    for i, hit in enumerate(hits, 1):
        if predicate(hit):
            return i
    return None


def top_path(hits):
    return ' > '.join(hits[0].get('path') or []) if hits else None


def distance_m(center, lon, lat):
    lon1, lat1, lon2, lat2 = map(math.radians, (center['lon'], center['lat'], lon, lat))
    a = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371000 * math.asin(math.sqrt(a))


def no_repeats(path):
    return all(a != b for a, b in zip(path, path[1:]))


#: The time a search is given while the check asks (LOCATIONS_SEARCH_TIMEOUT
#: is the API's, 2 s): an answer cut short at the API's limit is what was
#: found in the time, not what the pack holds -- de-2026-12-25 was held on 20
#: million addresses counted to 16 in 2022 ms of the 2 s, on the build
#: machine under load, and listed whole in 1275 ms the next morning. Ten
#: seconds is room for that and more; an answer slower still is a problem
#: of the pack's, judged as it comes. A limit set longer, or none, is kept.
CHECK_SEARCH_TIMEOUT = '10s'

#: The views' client while the check asks: a request of several searches of
#: 10 s each (the folded forms' msearch is up to eight) outlasts its 30 s, and
#: is not sent again on a timeout -- a cluster that slow ends the check.
CHECK_CLIENT_TIMEOUT = 300

#: OpenSearch's time units, in seconds.
UNITS = {'nanos': 1e-9, 'micros': 1e-6, 'ms': 1e-3, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}


def seconds(value):
    """A time value as OpenSearch reads it -- '2s', '500ms' -- in seconds; None where it is not one."""
    found = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(nanos|micros|ms|s|m|h|d)\s*', str(value or ''))
    return float(found.group(1)) * UNITS[found.group(2)] if found else None


def check_limit(configured):
    """
    The search limit the check asks with: CHECK_SEARCH_TIMEOUT, or the one
    configured where that is longer, or none (None, '') -- the check never
    cuts an answer the API would give whole. One not understood is kept.
    """
    if not configured:
        return configured
    given = seconds(configured)
    if given is None or given >= seconds(CHECK_SEARCH_TIMEOUT):
        return configured
    return CHECK_SEARCH_TIMEOUT


def not_whole(answer):
    """
    How many of an OpenSearch answer's searches came back without all of it:
    one cut short at the time limit (``timed_out``), one some shards failed
    (``_shards.failed``), each of an msearch's, and an msearch's search that
    failed whole (``error``). The views answer 200 with what was found, at
    another time than a whole answer's -- sooner, or at the limit -- and the
    stages of a search may replace one so that no payload says it.
    """
    if not isinstance(answer, dict):
        return 0
    if isinstance(answer.get('responses'), list):
        return sum('error' in one or not_whole(one) for one in answer['responses'] if isinstance(one, dict))
    return int(bool(answer.get('timed_out') or (answer.get('_shards') or {}).get('failed')))


def counting_transport(seen, base=None):
    """
    A Transport counting into ``seen[0]`` what the cluster did not answer
    whole (not_whole), and each request that raised -- a view may catch it
    and answer without (the ancestors' names of ``lang=``). For the views'
    client, as ``transport_class``, which get_client passes on; ``base``,
    the one configured, is kept under it.
    """
    from opensearchpy import Transport

    class Counting(base or Transport):
        def perform_request(self, *args, **kwargs):
            try:
                answer = super().perform_request(*args, **kwargs)
            except Exception:
                seen[0] += 1
                raise
            seen[0] += not_whole(answer)
            return answer

    return Counting


def run(iso, out_path, samples_path=None, strict_city=True):
    """
    Check the pack loaded under this app's index prefix and append a record
    per check to ``out_path``, as JSON lines.

    ``samples_path``: drawn and written there when it does not exist, asked
    again of this pack when it does (see samples). ``strict_city``: a city's
    districts, streets and addresses are sampled from the city itself, not
    from whatever shares its slug.

    The API is asked with the limit check_limit gives, its client waiting
    CHECK_CLIENT_TIMEOUT and counting the searches not answered whole
    (counting_transport): an answer that holds one is an error in the
    latency rows.
    """
    from ..api.queries import search_timeout

    seen = [0]
    client = dict(getattr(settings, 'LOCATIONS_OPENSEARCH_CLIENT_KWARGS', None) or {})
    # the check's own queries -- samples, counts -- ask again as configured, as they always did
    own = {'max_retries': client.get('max_retries', 3)}
    client.update(timeout=max(client.get('timeout') or 0, CHECK_CLIENT_TIMEOUT), retry_on_timeout=False,
                  transport_class=counting_transport(seen, client.get('transport_class')))
    if os.environ.get('LOCATIONS_CHECK_TIMES'):
        # where the times are judged (the pack-check workflow): nothing sent
        # again, as a retry the transport made of a 503 or a reset connection
        # would be timed as a whole answer. The queue's checks judge no times,
        # and keep the retries that let a blip pass.
        client['max_retries'] = 0
    with override_settings(LOCATIONS_SEARCH_TIMEOUT=check_limit(search_timeout()),
                           LOCATIONS_OPENSEARCH_CLIENT_KWARGS=client):
        return _run(iso, out_path, samples_path, strict_city, seen, own)


def _run(iso, out_path, samples_path, strict_city, seen=(0,), own=None):
    ISO = iso
    #: sample a city's districts, streets and addresses from the city, not from whatever shares its slug
    STRICT_CITY = strict_city
    prefix = get_index_prefix()
    # the check's own queries ask again on a timeout, as they always did
    client = get_client(timeout=120, retry_on_timeout=True, **(own or {}))
    factory = RequestFactory()
    out = open(out_path, 'a', encoding='utf-8')
    latencies = []

    def call(path, **params):
        """(status, payload, ms) for a GET through the real URLconf."""
        match = resolve(path)
        request = factory.get(path, {k: v for k, v in params.items() if v is not None})
        before = seen[0]
        started = time.perf_counter()
        response = match.func(request, *match.args, **match.kwargs)
        ms = (time.perf_counter() - started) * 1000
        cut = isinstance(response.data, dict) and bool(response.data.get('timed_out') or response.data.get('partial'))
        latencies.append((path.split('/')[2], ms, response.status_code >= 500 or cut or seen[0] > before))
        return response.status_code, response.data, ms

    def results(path='/api/search/', **params):
        status, data, ms = call(path, **params)
        return (data.get('results', []) if status == 200 else []), data, ms

    def raw(index, body):
        if not client.indices.exists(index=prefix + '-' + index):
            return []  # the US country's pack is that country alone
        return client.search(index=prefix + '-' + index, body=body)['hits']['hits']

    def loaded(index):
        return client.indices.exists(index=prefix + '-' + index)

    def count(index, query):
        if not loaded(index):
            return 0  # a US state's pack has no country index, nor the US one any other: the API counts 0 too
        return int(client.count(index=prefix + '-' + index, body={'query': query})['count'])

    def record(area, check, q, ok, rank=None, detail=None, ms=None):
        out.write(json.dumps({'iso': ISO, 'area': area, 'check': check, 'q': q, 'ok': ok,
                              'rank': rank, 'detail': detail, 'ms': ms and round(ms, 1)},
                             ensure_ascii=False) + '\n')

    samples = Samples(raw, samples_path)

    def sample(index, filters, n, fields, salt=0):
        body = {'size': n, '_source': fields + ['osm', 'registry_id'], 'query': {'function_score': {
            'query': {'bool': {'filter': filters}},
            'random_score': {'seed': SEED + salt, 'field': 'id'}, 'boost_mode': 'replace'}}}
        return samples(index, lambda: [h['_source'] for h in raw(index, body)])

    def search_rank(area, check, q, predicate, page_size=20, **params):
        if not q:
            return None
        hits, data, ms = results(q=q, page_size=page_size, **params)
        found = find(hits, predicate)
        record(area, check, q, found == 1, found, top_path(hits), ms)
        return found

    # -- the whole country ------------------------------------------------------

    if loaded('countries'):
        country = raw('countries', {'size': 1, '_source': ['name', 'slug', 'names']})[0]['_source']
        cs = country['slug']

        status, data, ms = call('/api/countries/{}/'.format(cs))
        record('country', 'detail', cs, status == 200 and data.get('name') == country['name']
               and (data.get('geometry') or {}).get('type') in ('Polygon', 'MultiPolygon'),
               detail='{} {}'.format(status, (data.get('geometry') or {}).get('type')), ms=ms)
        for language in ('en', 'de'):
            status, data, ms = call('/api/countries/{}/'.format(cs), lang=language)
            # a language written in Latin letters with no translation is answered
            # with the name in Latin letters (#35): names['und-Latn'], or a Latin
            # name a mapper gave, as api.localize.latin_name picks it
            names = country.get('names') or {}
            latin = names.get('und-Latn') or next(
                (value for key, value in sorted(names.items()) if key.endswith('-Latn') and value), None)
            expected = names.get(language) or latin or country['name']
            record('country', 'detail lang=' + language, cs, status == 200 and data.get('name') == expected,
                   detail=data.get('name'), ms=ms)
    else:
        # a US state's pack: the country is in another pack, its slug in every ancestry here
        top = raw('country-subareas', {'size': 1, '_source': ['ancestry']})[0]['_source']
        cs = next(e['slug'] for e in top['ancestry'] if e['level'] == 'country')

    for kind in ('countries', 'country-subareas', 'places', 'place-subareas', 'streets', 'addresses'):
        status, data, ms = call('/api/{}/'.format(kind), page_size=1)
        direct = count(kind, {'match_all': {}})
        record('listing', 'total', kind, status == 200 and data.get('total') == direct,
               detail='api {} index {}'.format(data.get('total'), direct), ms=ms)

    for params, expected in [
        ({'type': 'villages'}, 400), ({'bbox': '1,2,3'}, 400), ({'near': '1'}, 400),
        ({'page': '0'}, 400), ({'page_size': 'x'}, 400), ({'admin_level': 'x'}, 400),
        ({'page_size': '10000'}, 200),
    ]:
        status, data, ms = call('/api/search/', **params)
        record('errors', 'status', json.dumps(params), status == expected, detail=status, ms=ms)
    for path, expected in [('/api/places/no-such-slug-anywhere/', 404),
                           ('/api/villages/{}/'.format(cs), 404)]:
        status, _, ms = call(path)
        record('errors', 'status', path, status == expected, detail=status, ms=ms)

    # -- cities -------------------------------------------------------------------

    cities = samples('places', lambda: [h['_source'] for h in raw('places', {
        'size': CITIES, '_source': ['name', 'slug', 'population', 'names', 'bbox', 'center', 'osm'],
        'sort': [{'population': {'order': 'desc', 'missing': '_last'}},
                 {'area': {'order': 'desc', 'missing': '_last'}}]})])

    def the_city(city):
        return lambda h: h['type'] == 'places' and h['slug'] == city['slug']

    for city in cities:
        record('data', 'city slug shared with a division', city['slug'], None,
               detail=count('country-subareas', {'term': {'slug': city['slug']}}))

    def city_rank(check, q, city):
        """
        The city, or the county or commune of the same name above it: a city with
        county rights is three units called the same, and divisions rank above
        places on purpose. Or a place called what was typed: Reykjavíkurborg,
        the municipality, is Reykjavik in English, and "Reykjavik" is first the
        city of Reykjavík, in it.
        """
        if not q:
            return
        hits, data, ms = results(q=q)
        found = find(hits, the_city(city))
        def called_as_typed(h):
            """
            A place in the city called as typed -- or without its diacritics
            where none were typed: not Lodz for Łódź.
            """
            name, typed = h['name'].lower(), q.lower()
            return (city['slug'] in (h.get('ancestry_slugs') or [])
                    and (name == typed or (plain(q) is None and (plain(h['name']) or name).lower() == typed)))

        ok = found is not None and all(
            h['name'] == city['name'] or (h['type'] == 'places' and called_as_typed(h))
            for h in hits[:found])
        record('cities', check, q, ok, found, top_path(hits), ms)

    for city in cities:
        name, slug = city['name'], city['slug']
        city_rank('name', name, city)
        city_rank('name, no diacritics', plain(name), city)
        city_rank('name, lower case', name.lower(), city)
        if len(name) >= 6:
            hits, data, ms = results(q=name[:4], type='places')
            found = find(hits, the_city(city))
            record('cities', 'first four letters, places', name[:4], found is not None and found <= 3,
                   found, top_path(hits), ms)

        status, data, ms = call('/api/places/{}/'.format(slug))
        if status == 409:
            status, data, ms = call('/api/places/{}/'.format(slug), within=cs)
        record('cities', 'detail', slug, status == 200 and data.get('name') == name
               and (data.get('path') or [None])[-1] == name, detail=status, ms=ms)
        english = (city.get('names') or {}).get('en')
        if english:
            status, data, ms = call('/api/places/{}/'.format(slug), lang='en')
            record('cities', 'detail lang=en', slug, data.get('name') == english,
                   detail=data.get('name'), ms=ms)
            if english != name:
                city_rank('english name', english, city)

        lon0, lat0, lon1, lat1 = city['bbox']
        hits, data, ms = results('/api/place-subareas/', bbox='{},{},{},{}'.format(lon0, lat0, lon1, lat1),
                                 page_size=200)
        outside = [h['name'] for h in hits if not (lon0 <= h['center']['lon'] <= lon1
                                                   and lat0 <= h['center']['lat'] <= lat1)]
        record('filters', 'bbox: centres inside', name, not outside, detail=outside[:3] or len(hits), ms=ms)

        for kind in ('place-subareas', 'streets', 'addresses'):
            hits, data, ms = results('/api/{}/'.format(kind), within=slug, page_size=50)
            direct = count(kind, {'term': {'ancestry_slugs': slug}})
            stray = [h['name'] for h in hits if slug not in h['ancestry_slugs']]
            record('filters', 'within: {} total'.format(kind), name,
                   data.get('total') == direct and not stray,
                   detail='api {} index {} stray {}'.format(data.get('total'), direct, stray[:3]), ms=ms)

        hits, data, ms = results('/api/streets/', within=slug, order='name', page_size=100)
        names = [h['name'] for h in hits]
        record('order', 'name', name, names == sorted(names), detail=names[:3], ms=ms)
        hits, data, ms = results('/api/place-subareas/', within=slug, order='size', page_size=100)
        areas = [h.get('area') or 0 for h in hits]
        record('order', 'size', name, areas == sorted(areas, reverse=True), detail=areas[:3], ms=ms)

        pages = [results('/api/streets/', within=slug, page_size=10, page=p) for p in (1, 2)]
        one, two = [{h['slug'] for h in p[0]} for p in pages]
        record('paging', 'pages 1 and 2', name, len(one) == 10 and not one & two
               and pages[0][1].get('total') == pages[1][1].get('total'),
               detail='{} {} overlap {}'.format(len(one), len(two), len(one & two)))

        hits, data, ms = results(q=name, type='streets')
        record('filters', 'type=streets', name, all(h['type'] == 'streets' for h in hits),
               detail=len(hits), ms=ms)

    # -- districts, streets, addresses in each city --------------------------------

    for salt, city in enumerate(cities):
        c, slug = city['name'], city['slug']
        within = [{'term': {'ancestry_slugs': slug}}]
        if STRICT_CITY:
            # in the city itself: Antwerpen the city has the slug of Antwerpen the
            # province, and by slug the province's 148 districts were sampled for its 10
            within = [{'nested': {'path': 'ancestry', 'query': {'bool': {'filter': [
                {'term': {'ancestry.level': 'place'}}, {'term': {'ancestry.slug': slug}}]}}}}]

        for d in sample('place-subareas', within, PER_CITY, ['name', 'slug'], salt):
            same_district = lambda h, d=d: h['type'] == 'place-subareas' and h['slug'] == d['slug']
            # A quarter called as its town is not asked for by name: "Differdange,
            # Differdange" is the town as much as its quarter, and the town comes first.
            if d['name'] != c:
                search_rank('districts', 'city, district', '{}, {}'.format(c, d['name']), same_district)
                search_rank('districts', 'district city', '{} {}'.format(d['name'], c), same_district)
                search_rank('districts', 'no diacritics', plain('{}, {}'.format(c, d['name'])), same_district)
            status, data, ms = call('/api/place-subareas/{}/'.format(d['slug']))
            record('districts', 'detail', d['slug'], status == 200 and no_repeats(data.get('path', [])),
                   detail=status, ms=ms)

        for s in sample('streets', within, PER_CITY, ['name', 'slug'], salt):
            # a city's street is often several ways, each its own document: any of
            # them, by name and inside the city, is the street asked for
            the_street = lambda h, s=s: (h['type'] == 'streets' and h['name'] == s['name']
                                         and (addressed_to(h, c)
                                              or (any(e['level'] == 'place' and e['slug'] == slug
                                                      for e in h.get('ancestry') or [])
                                                  if STRICT_CITY else slug in h['ancestry_slugs'])))
            search_rank('streets', 'street city', '{} {}'.format(s['name'], c), the_street)
            search_rank('streets', 'no diacritics', plain('{} {}'.format(s['name'], c)), the_street)
            status, data, ms = call('/api/streets/{}/'.format(s['slug']))
            record('streets', 'detail', s['slug'], status == 200 and data.get('name') == s['name']
                   and (data.get('geometry') or {}).get('type') in ('LineString', 'MultiLineString'),
                   detail=status, ms=ms)
            # the street, not whatever has its slug: within=minikowo was also every village Minikowo
            hits, data, ms = results('/api/addresses/', within='streets:' + s['slug'], page_size=200)
            keys = [h.get('house_number_sort') for h in hits]
            numbered = [k for k in keys if k is not None]
            walking = numbered == sorted(numbered) and keys[:len(numbered)] == numbered
            record('streets', 'houses in walking order', s['slug'], walking,
                   detail=[h['house_number'] for h in hits[:8]], ms=ms)
            numbers = [h['house_number'] for h in hits]
            record('data', 'same house twice on a street', s['slug'], None,
                   detail={'houses': len(numbers), 'repeated': len(numbers) - len(set(numbers))})

        for a in sample('addresses', within, PER_CITY,
                        ['name', 'slug', 'street_name', 'house_number', 'center', 'postcode'], salt):
            street, number = a.get('street_name') or a['name'].rsplit(' ', 1)[0], a['house_number']
            the_address = lambda h, a=a: h['type'] == 'addresses' and h['slug'] == a['slug']
            q = '{} {}, {}'.format(street, number, c)
            search_rank('addresses', 'street number, city', q, the_address)
            search_rank('addresses', 'no diacritics', plain(q), the_address)
            search_rank('addresses', 'city, street number', '{}, {} {}'.format(c, street, number), the_address)
            search_rank('addresses', 'lower case', q.lower(), the_address)
            if re.search(r'[a-zA-Z]$', number):
                flipped = number[:-1] + (number[-1].upper() if number[-1].islower() else number[-1].lower())
                search_rank('addresses', 'letter in the other case', '{} {}, {}'.format(street, flipped, c),
                            the_address)
            # the way people there write it (known.HABITS): "ul.", "Str.", "1e", "2. th."
            for label, habit in HABITS.get(ISO, []):
                search_rank('habits', label, habit(street, number, a.get('postcode'), c) or None,
                            the_address)
            lon, lat = a['center']['lon'], a['center']['lat']
            hits, data, ms = results('/api/addresses/', near='{},{}'.format(lon, lat), radius='30m',
                                     page_size=200)
            far = [h['name'] for h in hits if distance_m(h['center'], lon, lat) > 31]
            record('filters', 'near 30m', a['slug'], find(hits, the_address) is not None and not far,
                   detail='{} hits, {} too far'.format(len(hits), len(far)), ms=ms)
            status, data, ms = call('/api/addresses/{}/'.format(a['slug']))
            record('addresses', 'detail', a['slug'], status == 200 and data.get('house_number') == number,
                   detail=status, ms=ms)

        # a street named after a date or a number, of which Poland has thousands
        for s in sample('streets', within + [{'regexp': {'name.keyword': '.*[0-9].*'}}], 3,
                        ['name', 'slug'], salt):
            the_street = lambda h, s=s: (h['type'] == 'streets' and h['name'] == s['name']
                                         and (addressed_to(h, c)
                                              or (any(e['level'] == 'place' and e['slug'] == slug
                                                      for e in h.get('ancestry') or [])
                                                  if STRICT_CITY else slug in h['ancestry_slugs'])))
            hits, data, ms = results(q='{} {}'.format(s['name'], c))
            found = find(hits, the_street)
            # the street, or the district called the same above it ("Osiedle 1 Maja")
            ok = found is not None and all(h['type'] != 'addresses' for h in hits[:found])
            record('number in street name', 'street city', '{} {}'.format(s['name'], c), ok, found,
                   top_path(hits), ms)
            for a in sample('addresses', [{'term': {'ancestry_slugs': s['slug']}}], 2,
                            ['slug', 'house_number'], salt):
                search_rank('number in street name', 'street number city',
                            '{} {} {}'.format(s['name'], a['house_number'], c),
                            lambda h, a=a: h['type'] == 'addresses' and h['slug'] == a['slug'])

    # -- what everyone knows (known.py) --------------------------------------------

    known = KNOWN.get(ISO)
    if known:
        def named(name, within=None, typed=None, size=200):
            """
            What is called ``name`` in the data, inside ``within`` when that is
            given: of all so called, the one the API weighs most for its whole
            name typed -- its type's weight, a division's halved
            (DIVISION_NAMED_WEIGHT), times its size as the API takes it.

            Not the most populous of all: "Dublin" was then the city council,
            a division, and the API's answer, the city, was counted a miss --
            whoever types a name a place and a division share means the place
            more often (decided 2026-12-09). Nor a place before anything
            else: a hamlet called Nederland is not what "Nederland" means, nor
            one called Tirol "Tirol".
            """
            found = []
            for index in ('countries', 'country-subareas', 'places', 'place-subareas'):
                # not a point that is the twin of a district: the API leaves
                # it out for the district (utils.twins)
                found += [h['_source'] for h in raw(index, {
                    'size': size, '_source': ['slug', 'type', 'name', 'names_all', 'population',
                                              'place_population', 'area', 'ancestry'],
                    'query': {'bool': {'filter': [{'term': {'name.keyword': name}}],
                                       'must_not': [{'exists': {'field': TWIN_OF}}]}}})]
            if within:
                found = [f for f in found if any(e.get('name') == within for e in f.get('ancestry') or [])]
            return max(found, key=lambda f: weighed(f, typed or name), default=None)

        def city_slugs(name):
            """A city by its name in the data: the most populous place so called, and every division."""
            slugs = {h['_source']['slug'] for h in raw('country-subareas', {
                'size': 50, '_source': ['slug'], 'query': {'term': {'name.keyword': name}}})}
            place = max((h['_source'] for h in raw('places', {
                'size': 200, '_source': ['slug', 'population'], 'query': {'term': {'name.keyword': name}}})),
                key=lambda p: p.get('population') or 0, default=None)
            return slugs | ({place['slug']} if place else set())

        def in_city(h, slugs):
            return bool(slugs & set(h.get('ancestry_slugs') or []))

        def ask(check, q, predicate):
            for typed in (q, plain(q)):
                search_rank('known', check, typed, predicate)

        if known.get('cities'):
            biggest = [c['name'] for c in cities]
            record('known', 'ten largest cities by population', ', '.join(biggest),
                   set(biggest) == set(known['cities']),
                   detail=sorted(set(known['cities']) ^ set(biggest)))

        for level, expected, label, source, exact in known.get('levels', []):
            total, names, ms = 0, [], 0
            for kind in ('country-subareas', 'places'):
                status, data, took = call('/api/{}/'.format(kind), admin_level=str(level), page_size=200)
                total += data.get('total') or 0
                names += [h['name'] for h in data.get('results', [])]
                ms += took
            ok = total == expected if exact else None
            detail = '{} {} ({} {})'.format(total, label, source, expected)
            if ISO == 'pl' and level == 4:
                off = [n for n in names if not n.startswith('województwo ')]
                ok = ok and not off
                detail += ' not "województwo ...": {}'.format(off)
            record('known', 'admin_level={}'.format(level), label, ok, detail=detail, ms=ms)

        for typed, name, *within in known.get('places', []):
            meant = named(name, *within, typed=typed)
            if meant is None:
                record('known', 'place', typed, False, detail='no {!r} in the data'.format(name))
                continue
            ask('place', typed, lambda h, m=meant: h['type'] == m['type'] and h['slug'] == m['slug'])

        for typed, district, city in known.get('districts', []):
            # Wrzeszcz is Wrzeszcz Górny and Wrzeszcz Dolny in the data and nothing else;
            # Bałuty's border is Łódź-Bałuty. The district under a fuller name is the district,
            # and a London borough is a place.
            ask('district', typed, lambda h, d=district, c=city_slugs(city): (
                h['type'] in ('place-subareas', 'places') and in_city(h, c)
                and (h['name'] == d or h['name'].startswith(d + ' ') or h['name'].endswith('-' + d))))

        for typed, street, city in known.get('streets', []):
            ask('street', typed, lambda h, s=street, c=city_slugs(city): (
                h['type'] == 'streets' and h['name'] == s and in_city(h, c)))

        for typed, street, number, city in known.get('addresses', []):
            slugs = city_slugs(city)
            # a city the pack does not have has none of its addresses either; a
            # term of None is a query OpenSearch will not parse
            exists = slugs and count('addresses', {'bool': {'filter': [
                {'term': {'street_name': street}}, {'term': {'house_number': number}},
                {'terms': {'ancestry_slugs': sorted(slugs)}}]}})
            if not exists:
                record('known', 'address', typed, None, detail='not in the data')
                continue
            ask('address', typed, lambda h, s=street, n=number, c=slugs: (
                h['type'] == 'addresses' and h.get('street_name') == s and h.get('house_number') == n
                and in_city(h, c)))

        q = known.get('country_q') or next((a[0] for a in known.get('addresses', [])), None)
        for language, expected in sorted(known.get('country', {}).items()) if q else ():
            hits, data, ms = results(q=q, lang=language)
            path = (hits[0].get('path') or [None]) if hits else [None]
            record('known', 'path in lang={}'.format(language), q, path[0] == expected,
                   detail=' > '.join(p or '' for p in path), ms=ms)

    # -- latency --------------------------------------------------------------------

    # errors: the answers of 500 and up, and those the cluster did not answer
    # whole (counting_transport) -- they come back at other times than whole
    # answers, and a time is judged only where there are none (pack_latency.py)
    by_kind, errors = {}, {}
    for kind, ms, failed in latencies:
        by_kind.setdefault(kind, []).append(ms)
        errors[kind] = errors.get(kind, 0) + failed
    for kind, values in sorted(by_kind.items()):
        values.sort()
        record('latency', kind, None, None, detail={
            'n': len(values), 'p50': round(values[len(values) // 2], 1),
            'p95': round(values[int(len(values) * 0.95)], 1), 'max': round(values[-1], 1),
            'errors': errors[kind]})
    out.close()
    samples.save()
