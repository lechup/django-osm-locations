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
    ``(index, country, slug, above)`` -- ``above`` the slugs before it in the
    hit's ancestry.

    A slug is a name, and one name is in many places. Looked up by its slug
    alone under the alias of every country loaded, one country's namesake
    answered for another's; within one country -- the United States is 53
    packs of one -- Moscow, Idaho for Moscow, Pennsylvania. So an ancestor is
    looked up among its namesakes in the hit's country, and of those the one
    whose own ancestry shares most of what is above it in the hit's is taken:
    Moscow under Idaho and Latah County. Most, not all: a place's ancestry
    leaves out the districts smaller than it that a street's holds, so Praha
    is not under Praha 1 itself. A country is its own: its slug is enough.
    """
    entries = hit.get('ancestry') or []
    country = hit_country(hit)
    found, above = [], []
    for entry in entries:
        index = LEVEL_TO_INDEX.get(entry.get('level'))
        if index and entry.get('slug'):
            if index == 'countries':
                key = (index, None, entry['slug'], ())
            else:
                key = (index, country, entry['slug'], tuple(above))
            found.append((entry, key))
        if entry.get('slug'):
            above.append(entry['slug'])
    return found


def hit_country(hit):
    """The slug of the country a hit or a document is in, from its ancestry: its own, for a country."""
    if hit.get('type') == 'countries':
        return hit.get('slug')
    return next((entry.get('slug') for entry in hit.get('ancestry') or []
                 if entry.get('level') == 'country'), None)


def ancestor_keys(hits):
    """
    ``(type, country, slug, above)`` for every ancestor mentioned on this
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

    One query per index rather than one per ancestor -- the slugs of each
    country, in that country, the namesakes sharing most of the hits'
    ancestries first -- as a page of twenty street hits usually touches
    three or four indexes and a couple of dozen slugs.

    And remembered, found or not. Only the names are asked for, but a
    document is read whole to give them, and an ancestor's holds its border:
    Poland's is megabytes, and it is an ancestor of every hit in the country.
    Asked each time, ``lang=pl`` took the median suggestion from 10 ms to
    190 ms. The same few ancestors come back page after page, so after the
    first they cost nothing; a newer pack's names are seen once the entry
    expires, ``LOCATIONS_ANCESTOR_NAMES_CACHE_TIMEOUT``.
    """
    if not keys or not language:
        return {}

    timeout = ancestor_names_cache_timeout()
    found, by_index = {}, {}
    cache_keys = {key: _cache_key(prefix, language, *key) for key in keys} if timeout else {}
    cached = cache.get_many(list(cache_keys.values())) if cache_keys else {}
    for key in keys:
        if cache_keys.get(key) in cached:
            if cached[cache_keys[key]]:
                found[key] = cached[cache_keys[key]]
            continue
        by_index.setdefault(key[0], []).append(key)

    fresh = {}
    for index, wanted in by_index.items():
        countries = {}
        for _, country, slug, _ in wanted:
            countries.setdefault(country, set()).add(slug)
        clauses = []
        for country, slugs in sorted(countries.items(), key=lambda item: item[0] or ''):
            if country is None:
                clauses.append({'terms': {'slug': sorted(slugs)}})
                continue
            above = sorted({slug for key in wanted if key[1] == country for slug in key[3]} - {country})
            clauses.append({'bool': {
                'filter': [{'terms': {'slug': sorted(slugs)}}, {'term': {'ancestry_slugs': country}}],
                # ranked by how much of the hits' ancestries each shares
                'should': [{'term': {'ancestry_slugs': slug}} for slug in above[:MOST_ABOVE]],
            }})
        try:
            response = client.search(
                index=INDEXES[index].alias(prefix),
                ignore_unavailable=True,
                body={
                    # namesakes in one country share a slug: the United
                    # States has dozens of Washington Counties
                    'size': min(MOST_ANCESTORS_READ, NAMESAKES_READ * len(wanted)),
                    'query': clauses[0] if len(clauses) == 1 else
                    {'bool': {'should': clauses, 'minimum_should_match': 1}},
                    '_source': ['slug', 'name', 'names', 'ancestry_slugs', 'ancestry.level', 'ancestry.slug'],
                },
            )
        except Exception:
            # a missing index must not take the whole response down; the
            # caller falls back to the untranslated name -- and asks again
            # next time, so nothing of this index is remembered
            continue
        hits = response.get('hits', {}).get('hits', [])
        total = response.get('hits', {}).get('total') or {}
        total = total.get('value', len(hits)) if isinstance(total, dict) else total
        namesakes = {}
        for hit in hits:
            source = hit.get('_source', {})
            namesakes.setdefault(source.get('slug'), []).append((
                hit_country(source),
                set(source.get('ancestry_slugs') or []),
                translated_name(source.get('names'), language, source.get('name')),
            ))
        for key in wanted:
            _, country, slug, above = key
            mine = [(len(within.intersection(above)), translated)
                    for in_country, within, translated in namesakes.get(slug, [])
                    if country is None or in_country == country]
            if mine:
                best = max(shared for shared, _ in mine)
                # of namesakes sharing as much, any that is translated
                fresh[key] = next((translated for shared, translated in mine
                                   if shared == best and translated), '')
            elif total <= len(hits):
                # not there at all; but an answer cut short may only not
                # have read it, and that is not remembered
                fresh[key] = ''
    if timeout and fresh:
        cache.set_many({cache_keys[key]: name for key, name in fresh.items() if key in cache_keys},
                       timeout)
    found.update({key: name for key, name in fresh.items() if name})
    return found


#: Documents read for each ancestor asked, namesakes in its country with it,
#: and at most this many in one query.
NAMESAKES_READ, MOST_ANCESTORS_READ = 5, 500
#: The slugs above the ancestors asked that rank their namesakes, at most.
MOST_ABOVE = 64


def _cache_key(prefix, language, index, country, slug, above):
    """A cache key for one ancestor's name: no spaces, and short enough for memcached."""
    import hashlib

    raw = '{}|{}|{}|{}|{}|{}'.format(prefix or '', language, index, country or '', slug, '/'.join(above))
    return 'locations-ancestor-name:' + hashlib.sha1(raw.encode('utf-8')).hexdigest()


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
