"""
A cluster of packs for the ancestors' names: each pack's indexes behind the
aliases of their types, answering msearch as OpenSearch does, the filters on
_index keeping a search to the indexes they name.
"""
import fnmatch

from django_osm_locations.search.indexes import INDEXES

SUFFIX = '20261219192808'


class FakeCluster:
    """
    ``docs``: ``{(type, pack): {slug: source}}``, a source holding ``names``
    and, where it has one, ``name``. Counts the msearch requests and the
    searches in them (``asked``: ``(index, slugs)``). ``broken``: the packs
    whose shards fail.
    """

    def __init__(self, docs, prefix='p', fail=False, broken=()):
        self.docs, self.prefix, self.fail, self.broken = docs, prefix, fail, set(broken)
        self.requests, self.asked = 0, []

    def concrete(self, index, pack):
        return '{}-{}-{}{}'.format(self.prefix, INDEXES[index].name, pack + '-' if pack else '', SUFFIX)

    def _behind(self, alias):
        """The (type, pack) of the indexes behind an alias, or of the index of that name."""
        return [(kind, pack) for kind, pack in self.docs
                if alias in (self.concrete(kind, pack), INDEXES[kind].alias(self.prefix))]

    @staticmethod
    def _keeps(concrete, query):
        """Whether the search's filters on _index keep a concrete index."""
        if 'bool' not in query:
            return True
        within = [f['wildcard']['_index'] for f in query['bool'].get('filter', []) if 'wildcard' in f]
        without = [f['wildcard']['_index'] for f in query['bool'].get('must_not', []) if 'wildcard' in f]
        return (all(fnmatch.fnmatchcase(concrete, w) for w in within)
                and not any(fnmatch.fnmatchcase(concrete, w) for w in without))

    @staticmethod
    def _slugs(query):
        if 'terms' in query:
            return query['terms']['slug']
        return next(f['terms']['slug'] for f in query['bool']['filter'] if 'terms' in f)

    def msearch(self, body):
        self.requests += 1
        if self.fail:
            raise RuntimeError('the cluster is down')
        responses = []
        for header, search in zip(body[::2], body[1::2]):
            slugs = self._slugs(search['query'])
            self.asked.append((header['index'], sorted(slugs)))
            behind = self._behind(header['index'])
            failed = sum(pack in self.broken for _, pack in behind)
            kept = [pair for pair in behind if pair[1] not in self.broken
                    and self._keeps(self.concrete(*pair), search['query'])]
            found = [dict(self.docs[pair][slug], slug=slug)
                     for pair in kept for slug in slugs if slug in self.docs[pair]]
            answer = {'timed_out': False, '_shards': {'total': len(behind), 'failed': failed}}
            if 'aggs' in search:
                buckets = []
                for slug in slugs:
                    sources = [source for source in found if source['slug'] == slug]
                    if sources:
                        buckets.append({'key': slug, 'doc_count': len(sources),
                                        'one': {'hits': {'hits': [{'_source': sources[0]}]}}})
                answer.update(hits={'hits': []}, aggregations={'slugs': {'buckets': buckets}})
            else:
                answer['hits'] = {'hits': [{'_source': source} for source in found[:search['size']]]}
            responses.append(answer)
        return {'responses': responses}
