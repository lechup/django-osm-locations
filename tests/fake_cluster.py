"""
A cluster of packs for the ancestors' names: each pack's indexes behind the
aliases of their types, answering msearch as OpenSearch does: an aggregation's include on _index
read as the regular expression it is.
"""
import re

from django_osm_locations.search.indexes import INDEXES

SUFFIX, LATER = '20261219192808', '20261225120000'


class FakeCluster:
    """
    ``docs``: ``{(type, pack): {slug: source}}``, a source holding ``names``
    and, where it has one, ``name``. ``twins``: the (type, pack) with a
    second index of the same documents behind the alias, as while a pack is
    replaced. ``broken``: the packs whose shards fail. ``silent``: the packs
    whose shards do not answer, counted in the total alone, as a red
    index's unassigned primary may be. Counts the msearch
    requests and the searches in them (``asked``: ``(index, slugs)``).
    """

    def __init__(self, docs, prefix='p', fail=False, broken=(), twins=(), silent=()):
        self.docs, self.prefix, self.fail = docs, prefix, fail
        self.broken, self.twins, self.silent = set(broken), set(twins), set(silent)
        self.requests, self.asked, self.includes = 0, [], []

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

    def msearch(self, body):
        self.requests += 1
        if self.fail:
            raise RuntimeError('the cluster is down')
        responses = []
        for header, search in zip(body[::2], body[1::2]):
            slugs = search['query']['terms']['slug']
            self.asked.append((header['index'], sorted(slugs)))
            behind = self._behind(header['index'])
            # a shard of a broken pack fails, whatever it holds
            failures = [{'index': name, 'shard': 0, 'reason': {'type': 'no_shard_available'}}
                        for _, pack, name in behind if pack in self.broken]
            kept = [(kind, pack, name) for kind, pack, name in behind
                    if pack not in self.broken and pack not in self.silent]
            within = search['aggs']['slugs']['aggs']['indexes']['terms']
            include = within.get('include')
            if include is not None:
                self.includes.append(include)
            buckets = []
            for slug in slugs:
                having = [(name, self.docs[(kind, pack)][slug]) for kind, pack, name in kept
                          if slug in self.docs[(kind, pack)]]
                if not having:
                    continue
                indexes = [{'key': name, 'doc_count': 1,
                            'one': {'hits': {'hits': [{'_index': name, '_source': dict(source, slug=slug)}]}}}
                           for name, source in having if include is None or re.fullmatch(include, name)]
                buckets.append({'key': slug, 'doc_count': len(having),
                                'indexes': {'buckets': indexes[:within['size']]}})
            shards = {'total': len(behind), 'successful': len(kept), 'skipped': 0, 'failed': len(failures)}
            if failures:
                shards['failures'] = failures
            responses.append({'timed_out': False, '_shards': shards, 'hits': {'hits': []},
                              'aggregations': {'slugs': {'buckets': buckets}}})
        return {'responses': responses}
