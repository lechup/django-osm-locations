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

    def test_an_answer_that_timed_out_is_not_judged(self, tmp_path, monkeypatch):
        # every search answered as one that ran out of the API's time
        from django_osm_locations.api import views

        real = views.format_response

        def timed_out(*args, **kwargs):
            return dict(real(*args, **kwargs), timed_out=True)

        monkeypatch.setattr(views, 'format_response', timed_out)
        out = str(tmp_path / 'api.jsonl')
        api_check.run('pl', out, samples_path=str(tmp_path / 'samples-api.json'))
        found = rows(out)
        listing = [r for r in found if r['area'] == 'listing']
        assert listing and all(r['ok'] is None for r in listing)
        assert all(len(r['timed_out']) == 1 and r['timed_out'][0].startswith('/api/{}/ '.format(r['q']))
                   for r in listing)
        # a detail is no search: judged as ever
        details = [r for r in found if r['area'] == 'country' and r['check'] == 'detail']
        assert details and all(r['ok'] is True and 'timed_out' not in r for r in details)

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
