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

    def test_the_api_is_asked_with_the_checks_time_limit(self, tmp_path, monkeypatch, settings):
        monkeypatch.setenv('LOCATIONS_CHECK_TIMES', '1')
        # de-2026-12-25: 20 million addresses counted to 16 in the API's 2 s
        from django_osm_locations.api import queries

        settings.LOCATIONS_SEARCH_TIMEOUT = '2s'
        given = []
        real = queries.search_timeout

        def seen():
            given.append(real())
            return given[-1]

        from django.conf import settings as live

        from django_osm_locations.api import views

        clients, real_client = [], views.get_client

        def client(*args, **kwargs):
            clients.append(dict(live.LOCATIONS_OPENSEARCH_CLIENT_KWARGS))
            return real_client(*args, **kwargs)

        monkeypatch.setattr(queries, 'search_timeout', seen)
        monkeypatch.setattr(views, 'get_client', client)
        api_check.run('pl', str(tmp_path / 'api.jsonl'), samples_path=str(tmp_path / 'samples-api.json'))
        # the configured limit read once, to be raised; every search after with the raised one
        assert given[0] == '2s'
        assert given[1:] and set(given[1:]) == {api_check.CHECK_SEARCH_TIMEOUT}
        assert queries.search_timeout() == '2s'
        # a request of several 10 s searches is waited for, and not sent
        # again where times are judged
        assert clients and all(c['timeout'] == 300 and c['retry_on_timeout'] is False and c['max_retries'] == 0
                               for c in clients)

    def test_the_checks_own_queries_ask_again(self, tmp_path, monkeypatch):
        # samples and counts on 20 million addresses: a timeout is asked again
        made, real = [], api_check.get_client

        def client(**overrides):
            made.append(overrides)
            return real(**overrides)

        monkeypatch.setattr(api_check, 'get_client', client)
        api_check.run('pl', str(tmp_path / 'api.jsonl'), samples_path=str(tmp_path / 'samples-api.json'))
        assert made == [{'timeout': 120, 'retry_on_timeout': True, 'max_retries': 3}]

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
