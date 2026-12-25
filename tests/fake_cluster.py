"""
A cluster of packs for the ancestors' names: each pack's indexes behind the
aliases of their types, answering msearch as OpenSearch does, the filters on
_index keeping a search to the indexes they name.
"""
import fnmatch

from django_osm_locations.search.indexes import INDEXES

SUFFIX, LATER = '20261219192808', '20261225120000'


class FakeCluster:
    """
    ``docs``: ``{(type, pack): {slug: source}}``, a source holding ``names``
    and, where it has one, ``name``. ``twins``: the (type, pack) with a
    second index of the same documents behind the alias, as while a pack is
    replaced. ``broken``: the packs whose shards fail. Counts the msearch
    requests and the searches in them (``asked``: ``(index, slugs)``).
    """

    def __init__(self, docs, prefix='p', fail=False, broken=(), twins=()):
        self.docs, self.prefix, self.fail = docs, prefix, fail
        self.broken, self.twins = set(broken), set(twins)
        self.requests, self.asked = 0, []

    def concrete(self, index, pack, suffix=SUFFIX):
        return '{}-{}-{}{}'.format(self.prefix, INDEXES[index].name, pack + '-' if pack else '', suffix)

    def _indexes(self):
        """(type, pack, concrete index) of every index there is."""
        for kind, pack in self.docs:
            yield kind, pack, self.concrete(kind, pack)
            if (kind, pack) in self.twins:
                yield kind, pack, self.concrete(kind, pack, LATER)

    def _behind(self, alias):
        return [(kind, pack, name) for kind, pack, name in self._indexes()
                if alias in (name, INDEXES[kind].alias(self.prefix))]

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
            # a shard of a broken pack fails whatever the filters keep
            failures = [{'index': name, 'shard': 0, 'reason': {'type': 'no_shard_available'}}
                        for _, pack, name in behind if pack in self.broken]
            kept = [(kind, pack, name) for kind, pack, name in behind if pack not in self.broken
                    and self._keeps(name, search['query'])]
            found = [(name, dict(self.docs[(kind, pack)][slug], slug=slug))
                     for kind, pack, name in kept for slug in slugs if slug in self.docs[(kind, pack)]]
            answer = {'timed_out': False,
                      '_shards': {'total': len(behind), 'failed': len(failures), 'failures': failures}}
            if not failures:
                del answer['_shards']['failures']
            if 'aggs' in search:
                buckets = []
                for slug in slugs:
                    of = [(name, source) for name, source in found if source['slug'] == slug]
                    if of:
                        names = sorted({name for name, _ in of})
                        buckets.append({'key': slug, 'doc_count': len(of),
                                        'packs': {'buckets': [{'key': name, 'doc_count': 1} for name in names]},
                                        'one': {'hits': {'hits': [{'_source': of[0][1]}]}}})
                answer.update(hits={'hits': []}, aggregations={'slugs': {'buckets': buckets}})
            else:
                if 'collapse' in search:
                    seen, collapsed = set(), []
                    for name, source in found:
                        if source['slug'] not in seen:
                            seen.add(source['slug'])
                            collapsed.append((name, source))
                    found = collapsed
                answer['hits'] = {'hits': [{'_index': name, '_source': source}
                                           for name, source in found[:search['size']]]}
            responses.append(answer)
        return {'responses': responses}
