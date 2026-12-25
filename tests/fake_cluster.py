"""
A cluster of packs for the ancestors' names: each pack's indexes behind the
aliases of their types, answering get_alias and msearch as OpenSearch does.
"""
from django_osm_locations.search.indexes import INDEXES

SUFFIX = '20261219192808'


class FakeCluster:
    """
    ``docs``: ``{(type, pack): {slug: source}}``, a source holding ``names``
    and, where it has one, ``name``. Counts the msearch requests and the
    searches in them (``asked``: ``(index, slugs)``).
    """

    def __init__(self, docs, prefix='p', fail=False):
        self.docs, self.prefix, self.fail = docs, prefix, fail
        self.requests, self.asked = 0, []
        self.indices = self

    def concrete(self, index, pack):
        return '{}-{}-{}-{}'.format(self.prefix, INDEXES[index].name, pack, SUFFIX)

    def get_alias(self, index):
        if not index.startswith(self.prefix + '-'):
            return {}
        return {self.concrete(kind, pack): {'aliases': {INDEXES[kind].alias(self.prefix): {}}}
                for kind, pack in self.docs}

    def _behind(self, name):
        """The (type, pack) of the indexes a name is, or is the alias of."""
        return [(kind, pack) for kind, pack in self.docs
                if name in (self.concrete(kind, pack), INDEXES[kind].alias(self.prefix))]

    def msearch(self, body):
        self.requests += 1
        if self.fail:
            raise RuntimeError('the cluster is down')
        responses = []
        for header, query in zip(body[::2], body[1::2]):
            slugs = query['query']['terms']['slug']
            self.asked.append((header['index'], sorted(slugs)))
            behind = self._behind(header['index'])
            found = [dict(self.docs[pair][slug], slug=slug)
                     for pair in behind for slug in slugs if slug in self.docs[pair]]
            answer = {'_shards': {'total': len(behind), 'failed': 0}}
            if 'aggs' in query:
                buckets = []
                for slug in slugs:
                    sources = [source for source in found if source['slug'] == slug]
                    if sources:
                        buckets.append({'key': slug, 'doc_count': len(sources),
                                        'one': {'hits': {'hits': [{'_source': sources[0]}]}}})
                answer.update(hits={'hits': []}, aggregations={'slugs': {'buckets': buckets}})
            else:
                answer['hits'] = {'hits': [{'_source': source} for source in found[:query['size']]]}
            responses.append(answer)
        return {'responses': responses}
