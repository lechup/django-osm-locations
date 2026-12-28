"""
The slugs a location had in packs before this one.

A duplicate's slug is qualified by where it is -- a place by the nearest
larger place, ``borek-wezina-bor-zajacinski`` -- and that moves whenever the
places around it do: between pl-2026-11-29 and pl-2026-12-12 15,715 of
Poland's 105,194 places changed slug, 13,755 to one no place had before, and
fewer than half of them with any change in their own population. Slugs are
subdomains and URLs, and each rebuild broke some.

So a build is given the slugs of the pack it replaces, and every document
carries in ``former_slugs`` each slug an earlier pack gave its location that
is not its own now. resolve_old_slug follows them. The previous pack's are
carried forward, so a link is followed however many packs ago it was made.

A location is the same one from pack to pack by its OSM object: the node,
way or relation, and those merged into it -- an object merged into another
since brings its slugs along. An address is one by its object and its house
number, as one building can carry several; one a country's register added,
which has no OSM object, by its id in the register (``registry_id``).

``locations_dump_slugs`` writes a loaded pack's slugs; ``locations_reindex
--former-slugs`` reads them. The file is JSON lines, ``index``, ``osm``,
``slug``, and ``former_slugs``, ``house_number`` and ``registry_id`` where
there are any --
which a dump of ``locations_dump_pack`` also is, for the places and divisions
it holds.
"""
import gzip
import io
import json

from django.db import connection

from .client import get_client, get_index_prefix
from .indexes import INDEXES, MERGED_REGISTRY_IDS

#: The field, on every index.
FORMER_SLUGS = 'former_slugs'

#: What a document is told apart by, as the dump writes it.
OSM_FIELDS = (('n', 'node_id'), ('w', 'way_id'), ('r', 'relation_id'))
MERGED_FIELDS = (('n', 'merged_node_ids'), ('w', 'merged_way_ids'), ('r', 'merged_relation_ids'))
#: And an address a register added, by its id there.
REGISTRY_KIND = 'g'

#: The table a build reads them from: one session's, gone with it.
TABLE = 'locations_former_slugs'


def open_file(path, mode):
    return gzip.open(path, mode + 't', encoding='utf-8') if path.endswith('.gz') else \
        open(path, mode, encoding='utf-8')


def dump(out, client=None, prefix=None, page=5000, indexes=None):
    """
    Write the slugs of every document the loaded pack has; how many, by index.

    ``out``: a file open for writing text.
    """
    client = client or get_client(timeout=120)
    prefix = prefix or get_index_prefix()
    written = {}
    for name in indexes or INDEXES:
        fields = ['slug', 'osm', FORMER_SLUGS]
        if name == 'addresses':
            fields += ['house_number', 'registry_id']
        alias = INDEXES[name].alias(prefix)
        if not client.indices.exists(index=alias):
            written[name] = 0
            continue
        res = client.search(index=alias, scroll='5m',
                            body={'size': page, '_source': fields, 'sort': ['_doc']})
        n = 0
        while res['hits']['hits']:
            for hit in res['hits']['hits']:
                source = hit['_source']
                line = {'index': name, 'slug': source.get('slug'), 'osm': source.get('osm') or {}}
                if source.get(FORMER_SLUGS):
                    line[FORMER_SLUGS] = source[FORMER_SLUGS]
                if source.get('house_number'):
                    line['house_number'] = source['house_number']
                if source.get('registry_id'):
                    line['registry_id'] = source['registry_id']
                out.write(json.dumps(line, ensure_ascii=False) + '\n')
                n += 1
            res = client.scroll(scroll_id=res['_scroll_id'], scroll='5m')
        client.clear_scroll(scroll_id=res['_scroll_id'])
        written[name] = n
    return written


def keys(index, osm, house_number=None, registry_id=None):
    """
    ``(index, kind, id, house number)`` for a location's own OSM object and
    for those merged into it, and for its register's id where a register
    added it. The id as text; the house number only for an address, '' else.
    """
    number = (house_number or '') if index == 'addresses' else ''
    osm = osm or {}
    for kind, field in OSM_FIELDS:
        if osm.get(field) is not None:
            yield index, kind, str(int(osm[field])), number
    for kind, field in MERGED_FIELDS:
        for value in osm.get(field) or ():
            yield index, kind, str(int(value)), number
    if index == 'addresses':
        # one house, by no number: OSM's that it went into may write it 12a for 12A
        for value in ([registry_id] if registry_id else []) + list(osm.get(MERGED_REGISTRY_IDS) or ()):
            yield index, REGISTRY_KIND, str(value), ''


def rows(paths):
    """Every (index, kind, osm id, house number, slug) the files at ``paths`` hold."""
    for path in paths:
        with open_file(path, 'r') as lines:
            for text in lines:
                line = json.loads(text)
                index = line.get('index')
                if index not in INDEXES:
                    continue
                slugs = [line.get('slug')] + list(line.get(FORMER_SLUGS) or ())
                slugs = [slug for slug in slugs if slug]
                for key in keys(index, line.get('osm'), line.get('house_number'), line.get('registry_id')):
                    for slug in slugs:
                        yield key + (slug,)


class FormerSlugs:
    """
    The slugs of earlier packs, looked up a batch of documents at a time.

    Loaded into a temporary table of the build's own connection: Germany's
    pack has 21 million documents, too many to hold in a dict beside the
    build, and a batch is then one indexed query, as merged_osm_ids is.
    """

    def __init__(self, paths):
        self.paths = list(paths)
        self.loaded = 0

    def load(self):
        """Read the files into the table; how many slugs."""
        with connection.cursor() as cursor:
            cursor.execute('DROP TABLE IF EXISTS {}'.format(TABLE))
            cursor.execute(
                'CREATE TEMPORARY TABLE {} (index text, kind char(1), osm_id text, '
                'house_number text, slug text)'.format(TABLE))
            self.loaded = self._copy(cursor, rows(self.paths))
            cursor.execute('CREATE INDEX ON {} (index, kind, osm_id)'.format(TABLE))
            cursor.execute('ANALYZE {}'.format(TABLE))
        return self.loaded

    @staticmethod
    def _copy(cursor, values, chunk=100000):
        """COPY ``values`` in chunks; how many."""
        n = 0
        while True:
            buffer = io.StringIO()
            count = 0
            for row in values:
                buffer.write('\t'.join(_copy_text(value) for value in row) + '\n')
                count += 1
                if count >= chunk:
                    break
            if not count:
                return n
            buffer.seek(0)
            # Django's wrapper around psycopg2's, which has copy_expert
            cursor.cursor.copy_expert('COPY {} FROM STDIN'.format(TABLE), buffer)
            n += count
            if count < chunk:
                return n

    def for_batch(self, index, documents):
        """
        ``{document id: [slug, ...]}``: what earlier packs called each of
        ``documents``, ``(id, osm, house number, slug[, registry id])``, less
        its slug now.
        """
        wanted = {}
        for pk, osm, house_number, _slug, *registry_id in documents:
            for key in keys(index, osm, house_number, *registry_id[:1]):
                wanted.setdefault(key, []).append(pk)
        if not wanted:
            return {}
        by_kind = {}
        for _index, kind, osm_id, _number in wanted:
            by_kind.setdefault(kind, set()).add(osm_id)
        found = {}
        with connection.cursor() as cursor:
            for kind, ids in by_kind.items():
                cursor.execute(
                    'SELECT osm_id, house_number, slug FROM {} '
                    'WHERE index = %s AND kind = %s AND osm_id = ANY(%s)'.format(TABLE),
                    [index, kind, sorted(ids)])
                for osm_id, number, slug in cursor.fetchall():
                    for pk in wanted.get((index, kind, osm_id, number), ()):
                        found.setdefault(pk, set()).add(slug)
        own = {pk: slug for pk, _osm, _number, slug, *_registry_id in documents}
        return {pk: sorted(slugs - {own[pk]}) for pk, slugs in found.items() if slugs - {own[pk]}}


def _copy_text(value):
    """A value as COPY's text format reads it."""
    if value is None:
        return '\\N'
    return str(value).replace('\\', '\\\\').replace('\t', '\\t').replace('\n', '\\n').replace('\r', '\\r')
