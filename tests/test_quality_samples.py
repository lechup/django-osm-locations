"""
One sample for the two packs a judge compares: drawn from the first, found
again in the second by its OSM ids.
"""
import json

from django_osm_locations.quality.samples import GONE, Samples


class FakeIndex:
    """search(index, body) over a few documents: by OSM id, merged id, or a city's name."""

    def __init__(self, docs):
        self.docs, self.asked = docs, []

    def __call__(self, index, body):
        self.asked.append((index, body))
        query = body['query']['bool']
        if 'should' in query:
            ids = [(list(t['term'])[0], list(t['term'].values())[0]) for t in query['should']]
            for d in self.docs.get(index, []):
                for field, value in ids:
                    value = value['value'] if isinstance(value, dict) else value
                    have = (d.get('osm') or {}).get(field.split('.', 1)[1]) if '.' in field else d.get(field)
                    if have == value or (isinstance(have, list) and value in have):
                        return [{'_source': d}]
            return []
        name = query['filter'][0]['term']['name.keyword']
        return [{'_source': d} for d in self.docs.get(index, []) if d['name'] == name][:1]


OLD = {'streets': [{'name': 'Ferhadija', 'slug': 'ferhadija', 'osm': {'way_id': 10}},
                   {'name': 'Titova', 'slug': 'titova', 'osm': {'way_id': 11}},
                   {'name': 'Bez imena', 'slug': 'bez-imena', 'osm': {}}]}


class TestDrawnThenAskedAgain:
    def test_the_first_pack_draws_and_writes(self, tmp_path):
        path = str(tmp_path / 'samples.json')
        samples = Samples(FakeIndex(OLD), path)
        assert not samples.replaying
        drawn = samples('streets', lambda: OLD['streets'])
        samples.save()
        assert drawn == OLD['streets']
        assert json.load(open(path)) == [OLD['streets']]

    def test_the_second_finds_each_by_its_ids(self, tmp_path):
        path = str(tmp_path / 'samples.json')
        first = Samples(FakeIndex(OLD), path)
        first('streets', lambda: OLD['streets'])
        first.save()
        new = {'streets': [{'name': 'Ferhadija', 'slug': 'ferhadija-sarajevo', 'osm': {'way_id': 10}},
                           {'name': 'Maršala Tita', 'slug': 'marsala-tita',
                            'osm': {'way_id': 12, 'merged_way_ids': [11]}}]}
        again = Samples(FakeIndex(new), path)
        assert again.replaying
        found = again('streets', lambda: [])
        assert [d['slug'] for d in found] == ['ferhadija-sarajevo', 'marsala-tita', GONE + 'bez-imena']

    def test_one_the_pack_no_longer_has_is_gone(self, tmp_path):
        path = str(tmp_path / 'samples.json')
        drawing = Samples(FakeIndex(OLD), path)
        drawing('streets', lambda: OLD['streets'][:1])
        drawing.save()
        found = Samples(FakeIndex({'streets': []}), path)('streets', lambda: [])
        assert found == [dict(OLD['streets'][0], slug=GONE + 'ferhadija')]

    def test_a_registers_house_by_its_id_there(self, tmp_path):
        """PRG's: no OSM id, its own or merged into the house OSM maps it as since."""
        path = str(tmp_path / 'samples.json')
        houses = [{'name': 'Polna 5', 'slug': 'polna-5', 'house_number': '5', 'osm': {}, 'registry_id': 'PRG:a'},
                  {'name': 'Polna 12A', 'slug': 'polna-12a', 'house_number': '12A', 'osm': {},
                   'registry_id': 'PRG:b'},
                  {'name': 'Polna 14', 'slug': 'polna-14', 'house_number': '14', 'osm': {}, 'registry_id': 'PRG:c'}]
        drawing = Samples(FakeIndex({}), path)
        drawing('addresses', lambda: houses)
        drawing.save()
        index = FakeIndex({'addresses': [
            dict(houses[0], slug='polna-5-krakow'),
            {'name': 'Polna 12a', 'slug': 'polna-12a', 'house_number': '12a',
             'osm': {'node_id': 9, 'merged_registry_ids': ['PRG:b']}, 'registry_id': None}]})
        found = Samples(index, path)('addresses', lambda: [])
        assert [d['slug'] for d in found] == ['polna-5-krakow', 'polna-12a', GONE + 'polna-14']
        # by its id alone: OSM's may write its number otherwise
        assert all(not body['query']['bool']['filter'] for _, body in index.asked)

    def test_a_city_whose_ids_are_gone_by_its_name(self, tmp_path):
        """Praha: a node in cz-2026-11-24, relation 435514 in cz-2026-12-05."""
        path = str(tmp_path / 'samples.json')
        praha = {'name': 'Praha', 'slug': 'praha', 'population': 1300000, 'osm': {'node_id': 1},
                 'center': {'lat': 50.08, 'lon': 14.43}}
        drawing = Samples(FakeIndex({}), path)
        drawing('places', lambda: [praha])
        drawing.save()
        index = FakeIndex({'places': [dict(praha, osm={'relation_id': 435514}, slug='praha-2')]})
        found = Samples(index, path)('places', lambda: [])
        assert found[0]['slug'] == 'praha-2'
        assert index.asked[-1][1]['query']['bool']['filter'][1]['geo_distance']['distance'] == '30km'

    def test_without_a_path_each_draws_its_own(self):
        samples = Samples(FakeIndex(OLD))
        assert samples('streets', lambda: ['drawn']) == ['drawn']
        samples.save()


class TestAddressedToTheCity:
    """
    "Blyth Court Toms River": since #29 the court is in Berkeley Township, and
    since #42 found first by its post town. The checks count it as the street
    asked for; the old pack's sample had it in Toms River.
    """

    def test_a_street_its_houses_address_to_the_city(self):
        from django_osm_locations.quality.samples import addressed_to

        assert addressed_to({'postal_names': ['Toms River']}, 'Toms River')

    def test_compared_as_typed(self):
        from django_osm_locations.quality.samples import addressed_to

        assert addressed_to({'postal_names': ['Bialystok']}, 'Białystok')

    def test_not_another_town(self):
        from django_osm_locations.quality.samples import addressed_to

        assert not addressed_to({'postal_names': ['Lakewood']}, 'Toms River')

    def test_nothing_named_or_no_city(self):
        from django_osm_locations.quality.samples import addressed_to

        assert not addressed_to({}, 'Toms River')
        assert not addressed_to({'postal_names': None}, 'Toms River')
        assert not addressed_to({'postal_names': ['Toms River']}, None)
