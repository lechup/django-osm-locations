"""
The API and search checks run end to end over a small Poland: the first run
draws its sample, the second is asked the same questions of the same data.

Needs the OpenSearch container from docker-compose.test.yml, so it is opt-in:

    docker compose -f docker-compose.test.yml up -d
    pytest -m search
"""
import json
import uuid

import pytest
from django.db import transaction

from django_osm_locations.quality import api_check, search_check
from django_osm_locations.search.indexer import Reindexer
from django_osm_locations.search.indexes import INDEXES

from .test_api_poland import build_poland, opensearch  # noqa: F401 - the fixture

pytestmark = [pytest.mark.search, pytest.mark.django_db]


@pytest.fixture(scope='module')
def prefix(opensearch, django_db_setup, django_db_blocker):  # noqa: F811
    value = 'test-q-{}'.format(uuid.uuid4().hex[:8])
    with django_db_blocker.unblock():
        with transaction.atomic():
            build_poland()
            for name in INDEXES:
                reindexer = Reindexer(INDEXES[name], client=opensearch, prefix=value)
                reindexer.create()
                reindexer.populate()
                reindexer.promote()
            transaction.set_rollback(True)
    yield value
    opensearch.indices.delete(index='{}-*'.format(value), ignore_unavailable=True)


@pytest.fixture(autouse=True)
def loaded(prefix, settings):
    settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
    settings.ROOT_URL = 'testserver'


def rows(path):
    return [json.loads(line) for line in open(path, encoding='utf-8')]


def questions(found):
    """
    What was asked. The small Poland's addresses have no OSM ids, so the second
    run cannot find them again and asks of them as gone (see samples): the
    same question, of a location the pack no longer has.
    """
    from django_osm_locations.quality.samples import GONE

    return sorted({(r['area'], r['check'], (r['q'] or '').replace(GONE, ''))
                   for r in found if r['area'] != 'latency'}, key=str)


class TestTheAPICheck:
    def test_every_area_is_asked(self, tmp_path):
        out = str(tmp_path / 'api-old.jsonl')
        api_check.run('pl', out, samples_path=str(tmp_path / 'samples-api.json'))
        found = rows(out)
        areas = {r['area'] for r in found}
        assert {'country', 'listing', 'errors', 'cities', 'filters', 'order', 'paging', 'streets',
                'addresses', 'known', 'habits', 'latency'} <= areas
        assert all(set(r) == {'iso', 'area', 'check', 'q', 'ok', 'rank', 'detail', 'ms'} for r in found)
        country = [r for r in found if (r['area'], r['check']) == ('country', 'detail')]
        assert country[0]['ok'] is True

    def test_the_api_is_asked_with_no_time_limit(self, tmp_path, monkeypatch, settings):
        # de-2026-12-25: 20 million addresses counted to 16 in the 2 s allowed
        from django_osm_locations.api import queries

        settings.LOCATIONS_SEARCH_TIMEOUT = '2s'
        given = []
        real = queries.search_timeout

        def seen():
            given.append(real())
            return given[-1]

        monkeypatch.setattr(queries, 'search_timeout', seen)
        api_check.run('pl', str(tmp_path / 'api.jsonl'), samples_path=str(tmp_path / 'samples-api.json'))
        assert given and set(given) == {None}
        assert queries.search_timeout() == '2s'

    def test_a_question_the_cluster_fails_is_a_failed_row(self, tmp_path, monkeypatch):
        # a cold 20 million addresses past the client's own timeout: one row, not the end
        from django.conf import settings as live
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.api import views

        real, given, slow_left = views.get_client, [], [2]

        def slow(*args, **kwargs):
            given.append(dict(live.LOCATIONS_OPENSEARCH_CLIENT_KWARGS))
            client = real(*args, **kwargs)
            search = client.search

            def timed_out(index=None, **params):
                # the first two questions of the addresses alone (a search of
                # every type asks the others too): fewer than end the check
                if index == live.LOCATIONS_OPENSEARCH_INDEX_PREFIX + '-addresses' and slow_left[0]:
                    slow_left[0] -= 1
                    raise ConnectionTimeout('TIMEOUT', 'Read timed out', None)
                return search(index=index, **params)

            client.search = timed_out
            return client

        monkeypatch.setattr(views, 'get_client', slow)
        out = str(tmp_path / 'api.jsonl')
        api_check.run('pl', out, samples_path=str(tmp_path / 'samples-api.json'))
        found = {(r['area'], r['check'], r['q']): r for r in rows(out)}
        assert found['listing', 'total', 'addresses']['ok'] is False
        assert found['listing', 'total', 'addresses']['detail'].startswith('no answer: /api/addresses/ ')
        assert found['listing', 'total', 'places']['ok'] is True
        # an empty answer passes no check, whichever the second was
        unanswered = [r for r in rows(out) if str(r['detail']).startswith('no answer: ')]
        assert len(unanswered) == 2 and all(r['ok'] is False for r in unanswered)
        assert ('latency', 'addresses', None) in found
        assert given and all(kw['timeout'] == 300 and kw['retry_on_timeout'] is False for kw in given)

    def test_a_pack_too_slow_ends_the_check(self, tmp_path, monkeypatch):
        # its health answered, but question after question given up on
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.api import views

        real, asked = views.get_client, []

        def slow(*args, **kwargs):
            client = real(*args, **kwargs)

            def never(**params):
                asked.append(params.get('index'))
                raise ConnectionTimeout('TIMEOUT', 'Read timed out', None)

            client.search = never
            return client

        monkeypatch.setattr(views, 'get_client', slow)
        with pytest.raises(ConnectionTimeout):
            api_check.run('pl', str(tmp_path / 'api.jsonl'), samples_path=str(tmp_path / 'samples-api.json'))
        assert len(asked) == api_check.GIVEN_UP_AT_MOST

    def test_a_cluster_that_answers_nothing_ends_the_check(self, tmp_path, monkeypatch):
        # paused or swapping: its health is not answered either, so no hours of failed rows
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.api import views
        from django_osm_locations.search import client as clients

        def timeout(*args, **kwargs):
            raise ConnectionTimeout('TIMEOUT', 'Read timed out', None)

        real_views, real_check, asked = views.get_client, api_check.get_client, []

        def hung(*args, **kwargs):
            client = real_views(*args, **kwargs)

            def never(**params):
                asked.append(params.get('index'))
                timeout()

            client.search = never
            return client

        def no_health(*args, **kwargs):
            client = real_check(*args, **kwargs)
            client.cluster.health = timeout
            return client

        assert real_check is clients.get_client
        monkeypatch.setattr(views, 'get_client', hung)
        monkeypatch.setattr(api_check, 'get_client', no_health)
        with pytest.raises(ConnectionTimeout):
            api_check.run('pl', str(tmp_path / 'api.jsonl'), samples_path=str(tmp_path / 'samples-api.json'))
        assert len(asked) == 1

    def test_another_error_of_the_cluster_ends_the_check(self, tmp_path, monkeypatch):
        # a body the cluster refuses is a bug of the API, not one row of a pack
        from opensearchpy.exceptions import RequestError

        from django_osm_locations.api import views

        real = views.get_client

        def refusing(*args, **kwargs):
            client = real(*args, **kwargs)

            def refused(**params):
                raise RequestError(400, 'parsing_exception', None)

            client.search = refused
            return client

        monkeypatch.setattr(views, 'get_client', refusing)
        with pytest.raises(RequestError):
            api_check.run('pl', str(tmp_path / 'api.jsonl'), samples_path=str(tmp_path / 'samples-api.json'))

    def test_what_everyone_knows_is_asked(self, tmp_path):
        out = str(tmp_path / 'api.jsonl')
        api_check.run('pl', out, samples_path=str(tmp_path / 'samples-api.json'))
        known = {(r['check'], r['q']): r for r in rows(out) if r['area'] == 'known'}
        assert known['district', 'Kraków, Kazimierz']['ok'] is True
        assert known['district', 'Krakow, Kazimierz']['ok'] is True
        assert known['street', 'Floriańska Kraków']['ok'] is True
        # the small Poland has no Wiejska 4, nor any Wrocław
        assert known['address', 'Wiejska 4, Warszawa']['ok'] is None
        assert known['address', 'Wiejska 4, Warszawa']['detail'] == 'not in the data'
        assert known['place', 'Breslau']['ok'] is False
        assert known['admin_level=4', 'voivodeships']['detail'].startswith('2 voivodeships (GUS 2026 16)')
        habits = {r['check'] for r in rows(out) if r['area'] == 'habits'}
        assert {'ul. street number, city', 'street number, postcode city'} <= habits

    def test_the_second_pack_is_asked_the_same(self, tmp_path):
        samples = str(tmp_path / 'samples-api.json')
        api_check.run('pl', str(tmp_path / 'api-old.jsonl'), samples_path=samples)
        assert json.load(open(samples))
        api_check.run('pl', str(tmp_path / 'api-new.jsonl'), samples_path=samples)
        assert questions(rows(str(tmp_path / 'api-old.jsonl'))) == questions(rows(str(tmp_path / 'api-new.jsonl')))


class TestTheSearchCheck:
    def test_drawn_then_asked_again(self, tmp_path):
        samples = str(tmp_path / 'samples-search.json')
        search_check.run('pl', str(tmp_path / 'search-old.jsonl'), samples_path=samples)
        search_check.run('pl', str(tmp_path / 'search-new.jsonl'), samples_path=samples)
        old, new = rows(str(tmp_path / 'search-old.jsonl')), rows(str(tmp_path / 'search-new.jsonl'))
        assert old and [r['q'] for r in old] == [r['q'] for r in new]
        assert {r['kind'] for r in old} >= {'street', 'golden'}
        assert all(set(r) == {'iso', 'kind', 'city', 'q', 'expected', 'rank', 'top'} for r in old)
