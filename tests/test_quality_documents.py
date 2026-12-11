"""
The documents of each loaded index, counted as the API counts them: not the
nested ancestry entries that _cat/indices counts with them.
"""
import json

from django_osm_locations.quality import documents


class FakeIndices:
    def __init__(self, loaded):
        self.loaded = loaded

    def exists(self, index):
        return index in self.loaded


class FakeClient:
    """An OpenSearch client that knows how many documents each alias holds."""

    def __init__(self, counts):
        self.counts = counts
        self.indices = FakeIndices(counts)
        self.asked = []

    def count(self, index):
        self.asked.append(index)
        return {'count': self.counts[index]}


class TestCount:
    def test_each_loaded_index_by_its_name(self):
        client = FakeClient({'locations-addresses': 13079, 'locations-streets': 4683,
                             'locations-places': 1871, 'locations-place-subareas': 120,
                             'locations-country-subareas': 85, 'locations-countries': 1})
        assert documents.count(client, 'locations') == {
            'addresses': 13079, 'streets': 4683, 'places': 1871, 'place-subareas': 120,
            'country-subareas': 85, 'countries': 1}

    def test_an_index_not_loaded_is_left_out(self):
        """A US state's pack has no countries index."""
        client = FakeClient({'locations-addresses': 99958})
        assert documents.count(client, 'locations') == {'addresses': 99958}
        assert client.asked == ['locations-addresses']

    def test_under_the_prefix_given(self):
        client = FakeClient({'test-addresses': 5})
        assert documents.count(client, 'test') == {'addresses': 5}


class TestWriteAndRead:
    def test_written_beside_the_results(self, tmp_path):
        client = FakeClient({'locations-addresses': 13079})
        written = documents.write(str(tmp_path), 'new', client=client, prefix='locations')
        assert written == str(tmp_path / 'documents-new.json')
        assert json.loads((tmp_path / 'documents-new.json').read_text()) == {'addresses': 13079}
        assert documents.read(str(tmp_path), 'new') == {'addresses': 13079}

    def test_not_written_is_none(self, tmp_path):
        assert documents.read(str(tmp_path), 'old') is None
