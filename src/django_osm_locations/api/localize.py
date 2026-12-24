"""
Serving names in the language the caller asked for.

OSM carries translations as ``name:<lang>``, and coverage runs opposite to row
count: a country relation has 200-270 of them, a voivodeship about 95, while
7-10% of places and 0.5% of streets have any at all. So the rows people most
want translated are the ones that carry translations.

Ancestry is the awkward part. A hit's own name is a field lookup, but
"Wielka Brytania > Anglia > Birmingham" needs its ancestors translated too,
and those live in other documents. Storing each ancestor's translations on
every descendant would put roughly four ancestors times 250 languages on each
of 1.86 million streets -- far more than the geometry we already work to keep
down. Resolving them per response instead costs one lookup for the distinct
ancestors on a page, which for twenty hits is a couple of dozen slugs, and
they repeat heavily from page to page.
"""
from django.core.cache import cache

from ..conf import ancestor_names_cache_timeout
from ..search.indexes import INDEXES
from ..utils.romanize import LATIN, in_latin_letters


#: Languages written in a script of their own: asked for one of these, a name
#: with no translation is given as written, not in Latin letters.
NOT_LATIN = frozenset(
    'am ar as be bg bn bo dv dz el fa gu he hi hy iu ja ka kk km kn ko ky lo ml mn mr my ne '
    'or pa ps ru sa sd si sr ta te tg th ti tt ug uk ur yi zh'.split()
)


def writes_latin(language):
    """Whether ``language`` (``pl``, ``en-GB``, ``sr-Latn``) is written in Latin letters."""
    base, _, rest = language.lower().partition('-')
    return 'latn' in rest.split('-') or base not in NOT_LATIN


def latin_name(names, own=None):
    """
    The name in Latin letters a document has where its own, ``own``, is in
    another script. None where ``own`` is in Latin letters already: a region
    whose name is Latin and which carries a Japanese romanization of it,
    ``name:ja-Latn``, was given that in English.
    """
    names = names or {}
    if own and in_latin_letters(own):
        return None
    return names.get(LATIN) or next(
        (value for key, value in sorted(names.items()) if key.endswith('-Latn') and value), None)


def translated_name(names, language, own=None):
    """
    ``names`` in ``language``: its translation, or, where there is none and
    the language is written in Latin letters, the name romanized -- if its
    own name, ``own``, is not in Latin letters already.
    """
    names = names or {}
    return names.get(language) or (latin_name(names, own) if writes_latin(language) else None)


def localized_name(source, language):
    """A document's own name in ``language``, falling back to what OSM called it."""
    if not language:
        return source.get('name')
    return translated_name(source.get('names'), language, source.get('name')) or source.get('name')


def ancestor_entries(hit):
    """
    ``(entry, key)`` of each ancestor of a hit: the key it is looked up by,
    ``(index, countries, slug, above)`` -- ``countries`` the hit's, ``above``
    the slugs before the entry in the hit's ancestry.

    A slug is a name, and one name is in many places. Looked up by its slug
    alone under the alias of every country loaded, one country's namesake
    answered for another's; within one country -- the United States is 53
    packs of one -- Moscow, Idaho for Moscow, Pennsylvania. So an ancestor is
    looked up among its namesakes in the hit's countries, and of those the one
    whose own ancestry shares most of what is above it in the hit's is taken:
    Moscow under Idaho and Latah County. Most, not all: a place's ancestry
    leaves out the districts smaller than it that a street's holds, so Praha
    is not under Praha 1 itself. A country is its own: its slug is enough.
    """
    countries = hit_countries(hit)
    found, above = [], []
    for entry in hit.get('ancestry') or []:
        index = LEVEL_TO_INDEX.get(entry.get('level'))
        if index and entry.get('slug'):
            if index == 'countries':
                key = (index, (), entry['slug'], ())
            else:
                key = (index, countries, entry['slug'], tuple(above))
            found.append((entry, key))
        if entry.get('slug'):
            above.append(entry['slug'])
    return found


def hit_countries(hit):
    """
    The slugs of the countries a hit or a document is in, from its ancestry:
    its own, for a country; more than one for what crosses a border.
    """
    if hit.get('type') == 'countries':
        return (hit.get('slug'),)
    return tuple(sorted({entry.get('slug') for entry in hit.get('ancestry') or []
                         if entry.get('level') == 'country' and entry.get('slug')}))


def ancestor_keys(hits):
    """
    ``(type, countries, slug, above)`` for every ancestor mentioned on this
    page, deduplicated: see ancestor_entries.

    Ancestors repeat across hits -- twenty streets in one town share its
    place, subarea and country -- so the set is far smaller than the hits.
    """
    return {key for hit in hits for _, key in ancestor_entries(hit)}


#: `level` as stored on an ancestry entry -> the index holding that location.
LEVEL_TO_INDEX = {
    'country': 'countries',
    'countrysubarea': 'country-subareas',
    'place': 'places',
    'placesubarea': 'place-subareas',
    'street': 'streets',
}


def fetch_ancestor_names(client, keys, language, prefix=None):
    """
    ``{key: translated name}`` for the ancestors on one page, ``keys`` as
    ancestor_keys gives them.

    One request for the page: a search of each slug's namesakes in the hits'
    countries -- a slug in a country, a body of its own, so that no slug's
    namesakes crowd out another's -- ranked by how much of the hits'
    ancestries each shares. Of them each key takes the one sharing most.

    And remembered: the namesakes of a slug, not which was taken, so that
    every district of Praha asking for Praha reads it once. Only the names
    are asked for, but a document is read whole to give them, and an
    ancestor's holds its border: Poland's is megabytes, and it is an ancestor
    of every hit in the country. Asked each time, ``lang=pl`` took the median
    suggestion from 10 ms to 190 ms. A newer pack's names are seen once the
    entry expires, ``LOCATIONS_ANCESTOR_NAMES_CACHE_TIMEOUT``; namesakes read
    only in part -- more of them than NAMESAKES_READ -- sooner.
    """
    if not keys or not language:
        return {}

    timeout = ancestor_names_cache_timeout()
    groups = {}
    for key in keys:
        groups.setdefault(key[:3], []).append(key)
    cache_keys = {group: _cache_key(prefix, language, *group) for group in groups} if timeout else {}
    cached = cache.get_many(list(cache_keys.values())) if cache_keys else {}
    namesakes = {group: cached[cache_keys[group]] for group in groups if cache_keys.get(group) in cached}
    asked = [group for group in groups if group not in namesakes]

    lines = []
    for index, countries, slug in asked:
        above = sorted({one for key in groups[(index, countries, slug)] for one in key[3]} - set(countries))
        query = {'bool': {'filter': [{'term': {'slug': slug}}]}}
        if countries:
            query['bool']['filter'].append({'terms': {'ancestry_slugs': list(countries)}})
        if above:
            # ranked by how much of the hits' ancestries each shares
            query['bool']['should'] = [{'term': {'ancestry_slugs': one}} for one in above[:MOST_ABOVE]]
        lines.extend([
            {'index': INDEXES[index].alias(prefix), 'ignore_unavailable': True},
            {'size': NAMESAKES_READ, 'query': query,
             '_source': ['slug', 'name', 'names', 'ancestry_slugs', 'ancestry.level', 'ancestry.slug']},
        ])
    try:
        responses = (client.msearch(body=lines).get('responses') or []) if lines else []
    except Exception:
        # a missing index must not take the whole response down; the caller
        # falls back to the untranslated names -- and asks again next time
        responses = []

    complete, partial = {}, {}
    for group, answer in zip(asked, responses):
        if 'error' in answer:
            continue
        hits = (answer.get('hits') or {}).get('hits') or []
        total = (answer.get('hits') or {}).get('total') or {}
        total = total.get('value', len(hits)) if isinstance(total, dict) else total
        found = []
        for hit in hits:
            source = hit.get('_source') or {}
            found.append([list(hit_countries(source)), sorted(source.get('ancestry_slugs') or []),
                          translated_name(source.get('names'), language, source.get('name')) or ''])
        namesakes[group] = found
        if group in cache_keys:
            (complete if total <= len(hits) else partial)[cache_keys[group]] = found
    if complete:
        cache.set_many(complete, timeout)
    if partial:
        cache.set_many(partial, min(timeout, PARTIAL_TIMEOUT))

    result = {}
    for key in keys:
        name = _chosen(namesakes.get(key[:3]) or [], key)
        if name:
            result[key] = name
    return result


def _chosen(namesakes, key):
    """The translation of the namesake ``key`` means: in its countries, sharing most of what is above it."""
    _, countries, _, above = key
    mine = [(len(set(within).intersection(above)), translated)
            for in_countries, within, translated in namesakes
            if not countries or set(in_countries).intersection(countries)]
    if not mine:
        return ''
    best = max(shared for shared, _ in mine)
    # of namesakes sharing as much, any that is translated
    return next((translated for shared, translated in mine if shared == best and translated), '')


#: Namesakes of one slug in one country read at most: the United States has
#: some thirty Washington Counties and as many Springfields.
NAMESAKES_READ = 50
#: The slugs above the ancestors asked that rank a slug's namesakes, at most.
MOST_ABOVE = 64
#: Seconds namesakes read only in part are remembered, at most.
PARTIAL_TIMEOUT = 300


def _cache_key(prefix, language, index, countries, slug):
    """A cache key for one slug's namesakes: no spaces, and short enough for memcached."""
    import hashlib

    raw = '{}|{}|{}|{}|{}'.format(prefix or '', language, index, '/'.join(countries), slug)
    return 'locations-ancestor-names:' + hashlib.sha1(raw.encode('utf-8')).hexdigest()


def apply_language(hits, language, ancestor_names):
    """Rewrite each hit's own name and its ancestry into ``language``."""
    if not language:
        return hits
    for hit in hits:
        if hit.get('type') != 'addresses':
            # An address is named for its street and number, and the
            # translations it carries are those of whatever was mapped at
            # it: with lang=pl "Marszałkowska 81" came back as "Żabka", the
            # shop's name:pl, and "Floriańska 38" as "Hotel Floryan".
            hit['name'] = localized_name(hit, language)
        elif writes_latin(language):
            # its own name in Latin letters is still its street and number
            hit['name'] = (hit.get('names') or {}).get(LATIN) or hit.get('name')
        entries = hit.get('ancestry') or []
        for entry, key in ancestor_entries(hit):
            translated = ancestor_names.get(key)
            if translated:
                entry['name'] = translated
        if entries:
            # kept in step with `ancestry`; slugs stay as they are, being
            # identifiers rather than labels
            hit['ancestry_names'] = [entry.get('name') for entry in entries]
    return hits
