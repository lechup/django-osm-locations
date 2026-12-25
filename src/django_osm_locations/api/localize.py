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

An ancestor is looked up in its hit's own pack. A slug is unique per type
within a pack, not across the packs loaded together: asked under the alias
of every country, London, Ontario was named for London, England ("Londyn"
with lang=pl), and Moscow, Pennsylvania for Moscow, Idaho -- each state of
the US is a pack of its own. Where the hit's pack has no index of that
type (the country of a US state is the ``us`` pack's), it is asked of all,
and named only where one has the slug.
"""
import time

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


#: How long the indexes behind the aliases are known for before they are
#: asked again: a pack is replaced by moving the aliases to its new indexes.
PACKS_SECONDS = 60

#: prefix -> (when asked, {concrete index: (index, pack)}).
_packs = {}


def pack_of(concrete, prefix, index):
    """
    The pack token of a concrete index: ``gb`` of locations-places-gb-
    20261219192808, ``us-pa`` of one of Pennsylvania's; '' where it has none.
    """
    head = '{}-{}-'.format(prefix, INDEXES[index].name)
    if not concrete.startswith(head):
        return None
    token, _, _ = concrete[len(head):].rpartition('-')
    return token


def pack_indexes(client, prefix):
    """
    ``{concrete index: (index, pack)}`` of every index behind this prefix's
    aliases, remembered PACKS_SECONDS. Empty where they cannot be asked: the
    ancestors are then asked of all packs, as unique slugs.
    """
    now = time.monotonic()
    known = _packs.get(prefix)
    if known and now - known[0] < PACKS_SECONDS:
        return known[1]
    aliases = {INDEXES[name].alias(prefix): name for name in INDEXES}
    try:
        found = client.indices.get_alias(index='{}-*'.format(prefix)) or {}
    except Exception:
        return {}  # not remembered: asked again next time
    concrete = {}
    for name, info in found.items():
        for alias in (info or {}).get('aliases') or {}:
            if alias in aliases:
                concrete[name] = (aliases[alias], pack_of(name, prefix, aliases[alias]))
    _packs[prefix] = (now, concrete)
    return concrete


def forget_packs(prefix):
    """The indexes behind the aliases asked again next time: one known was not there."""
    _packs.pop(prefix, None)


def packs_of(client, prefix, indexes):
    """The pack of each hit, from its concrete index (``_index``); None where not known."""
    known = pack_indexes(client, prefix)
    return [(known.get(index) or (None, None))[1] for index in indexes]


def ancestor_keys(hits, packs=None):
    """
    (type, pack, slug) for every ancestor mentioned on this page, deduplicated:
    ``packs`` holds each hit's own (packs_of), None where it is not known.

    Ancestors repeat across hits -- twenty streets in one town share its
    place, subarea and country -- so the set is far smaller than the hits.
    """
    keys = set()
    for hit, pack in zip(hits, packs or [None] * len(hits)):
        for entry in hit.get('ancestry') or []:
            index = LEVEL_TO_INDEX.get(entry.get('level'))
            if index and entry.get('slug'):
                keys.add((index, pack, entry['slug']))
    return keys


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
    ``{(index, pack, slug): translated name}`` for the ancestors on one page.

    One request: an msearch of one terms query per index of each pack, as a
    page of twenty street hits usually touches three or four indexes and a
    couple of dozen slugs. An ancestor whose pack is not known, or has no
    index of its type, is asked of every pack, with the number that have its
    slug (a terms aggregation, so that namesakes crowd nothing out), and
    named only where that is one: a namesake's name is not lent.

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
    found, groups = {}, {}
    cache_keys = {key: _cache_key(prefix, language, *key) for key in keys} if timeout else {}
    cached = cache.get_many(list(cache_keys.values())) if cache_keys else {}
    for key in keys:
        if cache_keys.get(key) in cached:
            if cached[cache_keys[key]]:
                found[key] = cached[cache_keys[key]]
            continue
        groups.setdefault(key[:2], []).append(key[2])
    if not groups:
        return found

    own = {pair: name for name, pair in pack_indexes(client, prefix).items()}
    asked, lines = [], []
    for (index, pack), slugs in sorted(groups.items(), key=lambda item: (item[0][0], item[0][1] or '')):
        slugs = sorted(slugs)
        concrete = own.get((index, pack)) if pack is not None else None
        if concrete:
            body = {'size': len(slugs), 'query': {'terms': {'slug': slugs}},
                    '_source': ['slug', 'name', 'names']}
        else:
            body = {'size': 0, 'query': {'terms': {'slug': slugs}},
                    'aggs': {'slugs': {'terms': {'field': 'slug', 'size': len(slugs)},
                                       'aggs': {'one': {'top_hits': {
                                           'size': 1, '_source': ['slug', 'name', 'names']}}}}}}
        asked.append((index, pack, slugs, concrete))
        lines.extend([{'index': concrete or INDEXES[index].alias(prefix), 'ignore_unavailable': True}, body])
    try:
        answers = client.msearch(body=lines).get('responses') or []
    except Exception:
        # a missing index must not take the whole response down; the
        # caller falls back to the untranslated names -- and asks again
        # next time, so nothing is remembered
        return found

    fresh = {}
    for (index, pack, slugs, concrete), answer in zip(asked, answers):
        if not isinstance(answer, dict) or 'error' in answer or not (answer.get('_shards') or {}).get('total'):
            # failed, or no index there: not remembered -- and where it was
            # the pack's own index, the indexes behind the aliases moved
            if concrete:
                forget_packs(prefix)
            continue
        # an ancestor with no translation, or not one alone, is remembered as that
        fresh.update({(index, pack, slug): '' for slug in slugs})
        if concrete:
            sources = [hit.get('_source', {}) for hit in (answer.get('hits') or {}).get('hits') or []]
        else:
            sources = [
                ((bucket.get('one') or {}).get('hits') or {}).get('hits', [{}])[0].get('_source', {})
                for bucket in ((answer.get('aggregations') or {}).get('slugs') or {}).get('buckets') or []
                if bucket.get('doc_count') == 1]
        for source in sources:
            translated = translated_name(source.get('names'), language, source.get('name'))
            if translated and source.get('slug') in slugs:
                fresh[(index, pack, source['slug'])] = translated
    if timeout and fresh:
        cache.set_many({cache_keys[key]: name for key, name in fresh.items() if key in cache_keys},
                       timeout)
    found.update({key: name for key, name in fresh.items() if name})
    return found


def _cache_key(prefix, language, index, pack, slug):
    """A cache key for one ancestor's name: no spaces, and short enough for memcached."""
    import hashlib

    raw = '{}|{}|{}|{}|{}'.format(prefix or '', language, index, '' if pack is None else '=' + pack, slug)
    return 'locations-ancestor-name:' + hashlib.sha1(raw.encode('utf-8')).hexdigest()


def apply_language(hits, language, ancestor_names, packs=None):
    """
    Rewrite each hit's own name and its ancestry into ``language``: each
    ancestor's name as its hit's pack has it (``packs``, as ancestor_keys).
    """
    if not language:
        return hits
    for hit, pack in zip(hits, packs or [None] * len(hits)):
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
        for entry in entries:
            index = LEVEL_TO_INDEX.get(entry.get('level'))
            translated = ancestor_names.get((index, pack, entry.get('slug')))
            if translated:
                entry['name'] = translated
        if entries:
            # kept in step with `ancestry`; slugs stay as they are, being
            # identifiers rather than labels
            hit['ancestry_names'] = [entry.get('name') for entry in entries]
    return hits


def translate(client, hits, indexes, language, prefix):
    """
    apply_language with the ancestors' names, each asked of its hit's own
    pack: ``indexes`` holds each hit's concrete index, its ``_index``.
    """
    if not language:
        return hits
    packs = packs_of(client, prefix, indexes)
    names = fetch_ancestor_names(client, ancestor_keys(hits, packs), language, prefix)
    return apply_language(hits, language, names, packs)
