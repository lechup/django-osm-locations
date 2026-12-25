"""
What the API check counts as a search not answered whole: a time beside it judges nothing.
"""
import pytest

from django_osm_locations.quality import api_check


@pytest.mark.parametrize('answer, counted', [
    ({'_shards': {'total': 6, 'successful': 6, 'failed': 0}, 'hits': {}}, 0),
    ({'_shards': {'total': 6, 'successful': 5, 'failed': 1}, 'hits': {}}, 1),
    # a stage cut at the time limit, which a later stage may replace
    ({'timed_out': True, '_shards': {'failed': 0}, 'hits': {}}, 1),
    # the folded forms' msearch: each of its searches
    ({'responses': [{'_shards': {'failed': 0}}, {'_shards': {'failed': 2}}, {'error': {'type': 'x'}},
                    {'timed_out': True}]}, 3),
    ({'acknowledged': True}, 0),
    (None, 0),
    ('text', 0),
])
def test_what_is_not_whole(answer, counted):
    assert api_check.not_whole(answer) == counted


def test_the_views_client_counts_them(monkeypatch):
    pytest.importorskip('opensearchpy')
    from opensearchpy import Transport

    answers = iter([{'_shards': {'failed': 1}}, {'_shards': {'failed': 0}},
                    {'responses': [{'_shards': {'failed': 1}}, {'error': {}}]}])
    monkeypatch.setattr(Transport, 'perform_request', lambda self, *a, **k: next(answers))
    seen = [0]
    transport = api_check.counting_transport(seen)(hosts=[{'host': 'localhost', 'port': 1}])
    for _ in range(3):
        transport.perform_request('GET', '/x/_search')
    assert seen == [3]


def test_a_request_that_raised_is_counted(monkeypatch):
    # fetch_ancestor_names catches it, and the answer is 200 without the names
    pytest.importorskip('opensearchpy')
    from opensearchpy import Transport
    from opensearchpy.exceptions import ConnectionTimeout

    def fails(self, *a, **k):
        raise ConnectionTimeout('TIMEOUT', 'read timed out', None)

    monkeypatch.setattr(Transport, 'perform_request', fails)
    seen = [0]
    transport = api_check.counting_transport(seen)(hosts=[{'host': 'localhost', 'port': 1}])
    with pytest.raises(ConnectionTimeout):
        transport.perform_request('GET', '/x/_search')
    assert seen == [1]


def test_the_configured_transport_is_kept():
    pytest.importorskip('opensearchpy')
    from opensearchpy import Transport

    class Signing(Transport):
        pass

    assert issubclass(api_check.counting_transport([0], Signing), Signing)
    assert issubclass(api_check.counting_transport([0]), Transport)
