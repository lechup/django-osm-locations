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
the US is a pack of its own. Where the hit's pack does not have it, it
keeps its name, but for the country of a US state, which is the ``us``
pack's.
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


def pack_of(concrete, prefix):
    """
    The pack of a concrete index, from its name: ``us-pa`` of
    p-places-us-pa-20261219192808, '' of one with no country token, None of
    an index not of this prefix's types. Read from the name alone, so the
    API asks nothing of the cluster but searches.
    """
    for index in INDEXES.values():
        head = '{}-{}-'.format(prefix, index.name)
        if concrete and concrete.startswith(head):
            token, _, _ = concrete[len(head):].rpartition('-')
            return token
    return None


def packs_of(prefix, indexes):
    """The pack of each hit, from its concrete index (``_index``); None where not known."""
    return [pack_of(index, prefix) for index in indexes]


def in_pack(prefix, index, pack):
    """
    The filters keeping a search under ``index``'s alias to one pack: its
    concrete index is ``<prefix>-<index>-<pack>-<suffix>``, and not one
    whose pack only starts so -- ``us`` is not ``us-pa``.
    """
    head = '{}-{}-{}'.format(prefix, INDEXES[index].name, pack + '-' if pack else '')
    return ([{'wildcard': {'_index': head + '*'}}], [{'wildcard': {'_index': head + '*-*'}}])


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

    One request: an msearch of one terms query per index of each pack, kept
    to the pack by its indexes' names (in_pack), as a page of twenty street
    hits usually touches three or four indexes and a couple of dozen slugs.
    An ancestor its hit's pack does not have keeps its name, but for a pack
    of a group -- a US state's country is the ``us`` pack's, asked in a
    second msearch. One whose hit's pack is not known is asked there of
    every pack, with the packs that have its slug (a terms aggregation, so
    that namesakes crowd nothing out), and named only where that is one: a
    namesake's name is not lent.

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

    fresh = {}
    # each pack's own first: (index, the hit's pack, slugs, the pack asked)
    asking = [(index, pack, slugs, pack) for (index, pack), slugs in groups.items() if pack is not None]
    again = []
    for (index, pack, slugs, asked), answer in _ask(client, prefix, asking):
        if answer is None:
            continue
        sources = {source.get('slug'): source for source in _sources(answer)}
        lacking = [slug for slug in slugs if slug not in sources]
        fresh.update({(index, pack, slug): _name(sources[slug], language) for slug in sources if slug in slugs})
        group = pack.split('-')[0]
        if lacking and group != pack:
            # a US state's country is the us pack's, and asked of it alone
            again.append((index, pack, lacking, group))
        else:
            # not in its own pack: not lent by another's namesake
            fresh.update({(index, pack, slug): '' for slug in lacking})
    # a hit's pack not known: asked of every pack, named where one has the slug
    again += [(index, None, slugs, None) for (index, pack), slugs in groups.items() if pack is None]
    for (index, pack, slugs, asked), answer in _ask(client, prefix, again):
        if answer is None:
            continue
        if asked is not None:
            sources = {source.get('slug'): source for source in _sources(answer)}
        else:
            sources = {}
            for bucket in ((answer.get('aggregations') or {}).get('slugs') or {}).get('buckets') or []:
                # packs, not documents: a pack being replaced has two indexes a moment
                packs = {pack_of(b.get('key'), prefix) for b in (bucket.get('packs') or {}).get('buckets') or []}
                one = _sources(bucket.get('one') or {})
                if len(packs) == 1 and one:
                    sources[bucket.get('key')] = one[0]
        fresh.update({(index, pack, slug): _name(sources[slug], language) if slug in sources else ''
                      for slug in slugs})
    if timeout and fresh:
        cache.set_many({cache_keys[key]: name for key, name in fresh.items() if key in cache_keys},
                       timeout)
    found.update({key: name for key, name in fresh.items() if name})
    return found


def _ask(client, prefix, searches):
    """
    ``[(search, answer)]`` of one msearch, a ``search`` being ``(index, the
    hit's pack, slugs, the pack asked)``: of that pack, one hit a slug
    (collapsed, as a pack being replaced has two indexes a moment), or of
    every pack where that is None, with the packs that have each slug. An
    answer is None where it is not whole -- failed, cut short, a shard of
    what was asked failing, no index there -- and is not remembered.
    """
    if not searches:
        return []
    searches = sorted(((index, pack, sorted(set(slugs)), asked) for index, pack, slugs, asked in searches),
                      key=lambda search: (search[0], search[1] or '', search[3] or ''))
    lines = []
    for index, pack, slugs, asked in searches:
        query = {'terms': {'slug': slugs}}
        if asked is None:
            body = {'size': 0, 'query': query,
                    'aggs': {'slugs': {'terms': {'field': 'slug', 'size': len(slugs)}, 'aggs': {
                        'packs': {'terms': {'field': '_index', 'size': 10}},
                        'one': {'top_hits': {'size': 1, '_source': SOURCE}}}}}}
        else:
            within, without = in_pack(prefix, index, asked)
            body = {'size': len(slugs), '_source': SOURCE, 'collapse': {'field': 'slug'},
                    'query': {'bool': {'filter': [query] + within, 'must_not': without}}}
        lines.extend([{'index': INDEXES[index].alias(prefix), 'ignore_unavailable': True}, body])
    try:
        answers = client.msearch(body=lines).get('responses') or []
    except Exception:
        # a missing index must not take the whole response down; the
        # caller falls back to the untranslated names -- and asks again
        # next time, so nothing is remembered
        return []
    return [(search, answer if _whole(answer, prefix, search[3]) else None)
            for search, answer in zip(searches, answers)]


#: What an ancestor's document is read for.
SOURCE = ['slug', 'name', 'names']


def _whole(answer, prefix, pack=None):
    """
    Whether an answer is all there is: not failed, not cut short, and no
    shard failing of what was asked -- of ``pack``'s indexes where one was
    asked, as another country's red index takes nothing from this one's.
    """
    if not isinstance(answer, dict) or 'error' in answer or answer.get('timed_out'):
        return False
    shards = answer.get('_shards') or {}
    if not shards.get('total'):
        return False
    if not shards.get('failed'):
        return True
    if pack is None:
        return False
    failures = shards.get('failures') or []
    # a failure not naming its index may be of this pack's
    return len(failures) >= shards['failed'] and all(
        failure.get('index') and pack_of(failure['index'], prefix) != pack for failure in failures)


def _sources(answer):
    return [hit.get('_source') or {} for hit in (answer.get('hits') or {}).get('hits') or []]


def _name(source, language):
    """An ancestor's name in ``language``, or '' where it has none."""
    return translated_name(source.get('names'), language, source.get('name')) or ''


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
    packs = packs_of(prefix, indexes)
    names = fetch_ancestor_names(client, ancestor_keys(hits, packs), language, prefix)
    return apply_language(hits, language, names, packs)
