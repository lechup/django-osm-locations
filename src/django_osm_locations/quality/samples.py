"""
One sample for the two packs a judge compares.

The checks draw their cases from the pack loaded -- a city's districts,
streets and addresses, seeded -- so two packs of one country drew two
samples: of DE's 877 API checks on 2026-11-30 the old and the new pack shared
157, and the judge, comparing the failures of each, held the new pack on
queries never asked of the old one.

Given a path, the run that finds no file there draws its sample and writes
it; the run that finds it asks the same of its own pack. Each document drawn
is found again by its OSM ids -- as its own, or among the ids merged into
another -- or a house a register added by its id there, and comes with this
pack's name and slug; a city whose ids are
gone, by its name. One the pack no longer has keeps the other pack's, its
slug under GONE, so what is asked of it fails as the loss it is. Without a
path, each run draws its own.
"""
import json
import os

from ..utils.same_place import fold


def addressed_to(hit, city):
    """
    Whether a hit names ``city`` as its post town (``postal_names``, #42) though
    it is not in it. A sample drawn from a pack built before #29 was a street of
    the post town; built since, it is in its own place, Berkeley Township, and
    found first by "Blyth Court Toms River", which is what was asked.
    """
    return bool(city) and fold(city) in {fold(name) for name in hit.get('postal_names') or []}

GONE = 'gone:'
OSM_IDS = ('node_id', 'way_id', 'relation_id')


class Samples:
    def __init__(self, search, path=None):
        self.search = search  # search(index, body) -> hits
        self.path = path
        self.replaying = bool(self.path) and os.path.exists(self.path)
        self.drawn = []
        if self.replaying:
            with open(self.path, encoding='utf-8') as f:
                self.drawn = json.load(f)
        self.calls = 0

    def __call__(self, index, draw):
        """What ``draw()`` returns -- or, replaying, what it returned for the other pack, found in this one."""
        if not self.path:
            return draw()
        call, self.calls = self.calls, self.calls + 1
        if self.replaying:
            return [self.here(index, doc) for doc in (self.drawn[call] if call < len(self.drawn) else [])]
        docs = draw()
        self.drawn.append(docs)
        return docs

    def save(self):
        if self.path and not self.replaying:
            with open(self.path, 'w', encoding='utf-8') as f:
                json.dump(self.drawn, f, ensure_ascii=False)

    def here(self, index, doc):
        osm = doc.get('osm') or {}
        own = [{'term': {'osm.' + key: {'value': osm[key], 'boost': 2}}} for key in OSM_IDS if osm.get(key)]
        merged = [{'term': {'osm.merged_{}s'.format(key): osm[key]}} for key in OSM_IDS if osm.get(key)]
        # a building's numbers are each a document with the building's id
        filters = [{'term': {'house_number': doc['house_number']}}] if own and doc.get('house_number') else []
        if doc.get('registry_id'):
            # one house: its own, or merged into the house OSM has now
            own.append({'term': {'registry_id': {'value': doc['registry_id'], 'boost': 2}}})
            merged.append({'term': {'osm.merged_registry_ids': doc['registry_id']}})
        if not own:
            return dict(doc, slug=GONE + doc['slug'])
        hits = self.search(index, {'size': 1, '_source': list(doc), 'query': {'bool': {
            'filter': filters, 'should': own + merged, 'minimum_should_match': 1}}})
        if not hits and index == 'places' and 'population' in doc:
            hits = self.city_by_name(doc)
        return hits[0]['_source'] if hits else dict(doc, slug=GONE + doc['slug'])

    #: How far a city found again by its name may lie from where it was.
    CITY_KM = 30

    def city_by_name(self, doc):
        """
        A city drawn by population, found again by its name when its OSM ids are gone.

        Praha was a node in cz-2026-11-24 and is relation 435514 in cz-2026-12-05,
        a region made a place (#31), and the node is in neither its ids nor its
        merged ones: the city came back as gone:praha and every sample in it
        failed, 19 API checks and 11 searches. The most populous place of the
        name, near where it was when the sample says where that was, is the city.
        """
        filters = [{'term': {'name.keyword': doc['name']}}]
        if doc.get('center'):
            filters.append({'geo_distance': {'distance': '{}km'.format(self.CITY_KM),
                                             'center': doc['center']}})
        return self.search('places', {'size': 1, '_source': list(doc), 'query': {'bool': {'filter': filters}},
                                      'sort': [{'population': {'order': 'desc', 'missing': '_last'}}]})
