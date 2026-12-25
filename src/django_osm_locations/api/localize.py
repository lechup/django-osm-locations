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

    One request: an msearch of a search a type over its alias, as a page of
    twenty street hits usually touches three or four types and a couple of
    dozen slugs, however many packs they are of. Each slug comes back with
    the indexes that have it, read from their names to their packs, and a
    document of each (an aggregation, so namesakes crowd nothing out). An
    ancestor its hit's pack does not have keeps its name -- a namesake's is
    not lent -- but for a pack of a group: a US state's country is the
    ``us`` pack's. One whose hit's pack is not known is named where one
    pack alone has its slug.

    A shard that did not answer -- a red index's unassigned primary is
    counted, not named -- leaves an ancestor its own pack's document if
    found, as nothing failing elsewhere changes that, and otherwise as it
    is, not remembered: what the pack lacks, or which pack alone has a
    slug, is not known then.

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

    by_index = {}
    for (index, pack), slugs in groups.items():
        by_index.setdefault(index, {}).setdefault(pack, set()).update(slugs)
    fresh = {}
    for (index, packs), answer in _ask(client, prefix, by_index):
        got = _found(answer, prefix)
        if got is None:
            continue  # failed, or cut short: nothing remembered
        docs, failed = got

        def may_lack(pack):
            """Whether a shard of the pack's may not have answered: what it lacks is not known."""
            return failed is True or pack in failed

        for pack, slugs in packs.items():
            for slug in slugs:
                key = (index, pack, slug)
                if pack is None:
                    # its pack not known: named where one pack alone has the slug
                    if not failed:
                        alone = docs.get((slug, None))
                        fresh[key] = _name(alone, language) if alone else ''
                    continue
                own = docs.get((slug, pack))
                if own:
                    # its own pack's document, whatever else failed
                    fresh[key] = _name(own, language)
                    continue
                if may_lack(pack):
                    continue  # asked again next time
                group = pack.split('-')[0]
                if docs.get((slug, group)) and group != pack:
                    # a US state's country is the us pack's
                    fresh[key] = _name(docs[(slug, group)], language)
                elif group == pack or not may_lack(group):
                    # not in its pack: no namesake's name lent
                    fresh[key] = ''
    if timeout and fresh:
        cache.set_many({cache_keys[key]: name for key, name in fresh.items() if key in cache_keys},
                       timeout)
    found.update({key: name for key, name in fresh.items() if name})
    return found


def _lucene(text):
    """``text`` as a literal in a Lucene regular expression, as an aggregation's include reads it."""
    return ''.join('\\' + c if c in '.?+*|{}[]()"\\#@&<>~' else c for c in text)


#: The longest regular expression an aggregation's include is given:
#: OpenSearch refuses one over index.max_regex_length, 1000 by default.
MAX_INCLUDE = 900


def _include(head, packs):
    """The regular expression naming the indexes of ``packs`` whose names begin ``head``."""
    parts = []
    if '' in packs:
        parts.append(head + '[^-]+')
    named = sorted(pack for pack in packs if pack)
    if named:
        parts.append(head + '(' + '|'.join(_lucene(pack) for pack in named) + ')-[^-]+')
    return '|'.join(parts)


def _chunks(head, packs):
    """``packs`` (a hit's pack: slugs) in parts whose include, groups and all, is short enough."""
    chunks, chunk = [], {}
    for pack in sorted(packs):
        wanted = dict(chunk, **{pack: packs[pack]})
        if chunk and len(_include(head, _with_groups(wanted))) > MAX_INCLUDE:
            chunks.append(chunk)
            wanted = {pack: packs[pack]}
        chunk = wanted
    return chunks + [chunk] if chunk else chunks


def _with_groups(packs):
    return set(packs) | {pack.split('-')[0] for pack in packs}


def _ask(client, prefix, by_index):
    """
    ``[((index, {pack: slugs}), answer)]`` of one msearch, one search a type
    over its alias: its slugs, each with the indexes that have it and one
    document of each. Where a hit's pack is known, the indexes are only
    those of its pack and its group's (an aggregation's include), so a slug
    every pack has costs no more than one -- and a page of more packs than
    one include names, a search for each part. Where not known, every index
    with the slug, in a search of its own, to count the packs.
    """
    searches, lines = [], []
    for index in sorted(by_index):
        packs = by_index[index]
        head = _lucene('{}-{}-'.format(prefix, INDEXES[index].name))
        parts = _chunks(head, {pack: slugs for pack, slugs in packs.items() if pack is not None})
        if packs.get(None):
            parts.append({None: packs[None]})
        for part in parts:
            within = {'field': '_index', 'size': 10}
            if None not in part:
                asked = _with_groups(part)
                within = {'field': '_index', 'size': 2 * len(asked) + 2, 'include': _include(head, asked)}
            slugs = sorted(set().union(*part.values()))
            body = {'size': 0, 'query': {'terms': {'slug': slugs}},
                    'aggs': {'slugs': {'terms': {'field': 'slug', 'size': len(slugs)}, 'aggs': {
                        'indexes': {'terms': within, 'aggs': {
                            'one': {'top_hits': {'size': 1, '_source': SOURCE}}}}}}}}
            searches.append((index, part))
            lines.extend([{'index': INDEXES[index].alias(prefix), 'ignore_unavailable': True}, body])
    if not searches:
        return []
    try:
        answers = client.msearch(body=lines).get('responses') or []
    except Exception:
        # a missing index must not take the whole response down; the
        # caller falls back to the untranslated names -- and asks again
        # next time, so nothing is remembered
        return []
    return list(zip(searches, answers))


#: What an ancestor's document is read for.
SOURCE = ['slug', 'name', 'names']


def _found(answer, prefix):
    """
    ``({(slug, pack): source}, failed)`` of an answer, None where it is not
    whole: failed, cut short, no index there. ``(slug, None)`` holds the
    document of a slug one pack alone has (a pack being replaced has two
    indexes a moment, and is one pack). ``failed``: the packs a shard of did
    not answer, or True where one cannot be told: a failure not naming its
    index, or a shard missing from the answer with no failure listed.
    """
    if not isinstance(answer, dict) or 'error' in answer or answer.get('timed_out'):
        return None
    shards = answer.get('_shards') or {}
    if not shards.get('total'):
        return None
    # a shard that did not answer, failed or never asked (a red index's
    # unassigned primary): skipped shards are among the successful
    unanswered = max(shards.get('failed') or 0, shards['total'] - shards.get('successful', shards['total']))
    failed = set()
    if unanswered:
        failures = shards.get('failures') or []
        named = [failure.get('index') for failure in failures]
        # one not named, or not listed at all, may be of any pack
        failed = True if len(failures) < unanswered or not all(named) else {
            pack_of(index, prefix) for index in named}
    docs = {}
    for bucket in ((answer.get('aggregations') or {}).get('slugs') or {}).get('buckets') or []:
        slug, packs = bucket.get('key'), {}
        for each in (bucket.get('indexes') or {}).get('buckets') or []:
            one = _sources(each.get('one') or {})
            if one:
                packs.setdefault(pack_of(each.get('key'), prefix), one[0])
        for pack, source in packs.items():
            docs[(slug, pack)] = source
        if len(packs) == 1:
            docs[(slug, None)] = next(iter(packs.values()))
    return docs, failed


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
