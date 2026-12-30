"""
Following a slug of before, ``<name>-<OSM id>``, to the one the location has now.

Every duplicate but the biggest used to get its OSM id --
``slug || '-' || COALESCE(relation_osm_id, way_osm_id, node_osm_id, id)``.

Needs the OpenSearch container from docker-compose.test.yml:

    docker compose -f docker-compose.test.yml up -d
    pytest -m search
"""
import uuid

import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point
from django.core.cache import cache

from django_osm_locations.conf import OLD_SLUG_MIDDLEWARE
from django_osm_locations.models import Place, PlaceSubarea, Street
from django_osm_locations.search.indexer import Reindexer
from django_osm_locations.search.indexes import INDEXES
from django_osm_locations.search.old_slugs import resolve_old_slug

from .conftest import square

pytestmark = [pytest.mark.search, pytest.mark.django_db]

pytest.importorskip('opensearchpy', reason='needs opensearch-py')

POLSKA = ['Polska', 'polska']
KRAKOW = ['Kraków', 'krakow']
WOLA = ['Wola', 'wola']
SUBDOMAIN = 'django_osm_locations.middleware.PlaceSubdomainMiddleware'


def street(name, slug, way, place, x=20.0):
    return Street.objects.create(name=name, slug=slug, way_osm_id=way, country=[POLSKA],
                                 place=[place],
                                 lines=MultiLineString(LineString((x, 50.0), (x + 0.001, 50.0))))


@pytest.fixture
def indexed(settings):
    from django_osm_locations.search.client import get_client

    client = get_client()
    try:
        client.info()
    except Exception as exc:  # pragma: no cover - depends on the environment
        pytest.skip('OpenSearch is not reachable: {}'.format(exc))
    prefix = 'test-old-slugs-{}'.format(uuid.uuid4().hex[:8])

    Place.objects.create(name='Kraków', slug='krakow', relation_osm_id=130919,
                         border=MultiPolygon(square(19.8, 49.9, 0.3)), country=[POLSKA])
    Place.objects.create(name='Wieliczka', slug='wieliczka', node_osm_id=777,
                         center=Point(20.06, 49.98), country=[POLSKA])
    Place.objects.create(name='Müncheberg', slug='muncheberg', node_osm_id=999,
                         center=Point(14.13, 52.5), country=[['Deutschland', 'deutschland']])
    street('Floriańska', 'florianska-krakow', 25986049, KRAKOW)
    keeper = street('Polna', 'polna-wola', 4000, WOLA)
    street('Polna', 'polna-wola-4001', 4001, WOLA, x=20.01).mark_as_merged(into=keeper)
    street('Polna', 'polna', 777, ['Niepołomice', 'niepolomice'], x=20.2)
    street('Aleja 3 Maja', 'aleja-3-maja', 3, KRAKOW)
    street('Lipowa', 'lipowa-wola', 5000, WOLA)
    PlaceSubarea.objects.create(name='Grodzisko', slug='grodzisko', way_osm_id=6000,
                                border=MultiPolygon(square(19.95, 50.0, 0.01)),
                                country=[POLSKA], place=[KRAKOW])
    # a street and an estate of one name in Wola: the name alone cannot say which
    street('Leśna', 'lesna-wola', 7000, WOLA, x=20.03)
    PlaceSubarea.objects.create(name='Leśna', slug='lesna-wola-osiedle', way_osm_id=7001,
                                border=MultiPolygon(square(20.03, 50.0, 0.01)),
                                country=[POLSKA], place=[WOLA])
    Place.objects.create(name='Wola', slug='wola', node_osm_id=8000,
                         center=Point(20.0, 50.0), country=[POLSKA])
    for name in ('places', 'place-subareas', 'streets'):
        reindexer = Reindexer(INDEXES[name], client=client, prefix=prefix)
        reindexer.create()
        reindexer.populate()
        reindexer.promote()
    settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
    settings.ROOT_URL = 'testserver'
    cache.clear()
    yield client
    cache.clear()
    client.indices.delete(index='{}-*'.format(prefix), ignore_unavailable=True)


class TestTheFunction:
    def test_by_its_own_way_id(self, indexed):
        assert resolve_old_slug('florianska-25986049') == 'florianska-krakow'

    def test_by_the_id_of_a_piece_merged_into_it(self, indexed):
        assert resolve_old_slug('polna-4001') == 'polna-wola'

    def test_a_node_and_a_way_numbered_alike_are_told_apart_by_the_name(self, indexed):
        """OSM numbers nodes, ways and relations each from one."""
        assert resolve_old_slug('wieliczka-777') == 'wieliczka'
        assert resolve_old_slug('polna-777') == 'polna'

    def test_the_name_has_to_be_the_locations(self, indexed):
        assert resolve_old_slug('grodzka-25986049') is None

    def test_a_name_transliterated_the_old_way(self, indexed):
        """German umlauts were ue, oe, ae."""
        assert resolve_old_slug('muencheberg-999') == 'muncheberg'

    def test_a_slug_of_today_is_left_alone(self, indexed):
        """aleja-3-maja ends in a number, and is the street's slug now."""
        assert resolve_old_slug('aleja-3-maja') is None

    def test_not_an_old_slug_at_all(self, indexed):
        assert resolve_old_slug('florianska') is None
        assert resolve_old_slug('') is None

    def test_a_number_too_big_for_an_id_is_no_error(self, indexed):
        assert resolve_old_slug('florianska-99999999999999999999') is None

    def test_limited_to_a_type(self, indexed):
        assert resolve_old_slug('florianska-25986049', types=['places']) is None

    def test_a_number_gone_from_osm_by_the_name_under_the_place(self, indexed):
        assert resolve_old_slug('lipowa-123', within='wola') == 'lipowa-wola'

    def test_but_only_under_a_place(self, indexed):
        assert resolve_old_slug('lipowa-123') is None

    def test_of_any_type(self, indexed):
        assert resolve_old_slug('grodzisko-1', within='krakow') == 'grodzisko'

    def test_not_the_namesake_under_another_place(self, indexed):
        """polna is in Niepołomice; Wola's Polna is polna-wola."""
        assert resolve_old_slug('polna-1', within='wola') == 'polna-wola'

    def test_and_only_when_one_location_fits(self, indexed):
        assert resolve_old_slug('lesna-1', within='wola') is None

    def test_the_answer_is_kept(self, indexed):
        assert resolve_old_slug('florianska-25986049') == 'florianska-krakow'
        assert resolve_old_slug('florianska-25986049', client=Unreachable()) == 'florianska-krakow'

    def test_and_so_is_no_answer(self, indexed):
        assert resolve_old_slug('grodzka-25986049') is None
        assert resolve_old_slug('grodzka-25986049', client=Unreachable()) is None


class Unreachable:
    def search(self, *args, **kwargs):
        raise AssertionError('asked OpenSearch again')


@pytest.fixture
def redirects(indexed, settings):
    settings.MIDDLEWARE = [OLD_SLUG_MIDDLEWARE, SUBDOMAIN]


class TestTheMiddleware:
    def test_an_old_slug_in_the_api(self, redirects, client):
        response = client.get('/api/streets/florianska-25986049/')
        assert response.status_code == 301
        assert response['Location'] == '/api/streets/florianska-krakow/'

    def test_the_query_string_goes_along(self, redirects, client):
        response = client.get('/api/streets/florianska-25986049/', {'lang': 'en'})
        assert response['Location'] == '/api/streets/florianska-krakow/?lang=en'

    def test_any_segment_of_any_path(self, redirects, client):
        """The project's own URLs, which it knows and this does not."""
        response = client.get('/miasto/krakow/ulica/florianska-25986049/zdjecia/')
        assert response['Location'] == '/miasto/krakow/ulica/florianska-krakow/zdjecia/'

    def test_a_404_with_nothing_old_in_it_stays_a_404(self, redirects, client):
        assert client.get('/api/streets/no-such-street/').status_code == 404

    def test_a_page_that_is_found_is_left_alone(self, redirects, client):
        assert client.get('/api/streets/florianska-krakow/').status_code == 200

    def test_without_it_nothing_is_redirected(self, indexed, client):
        assert client.get('/api/streets/florianska-25986049/').status_code == 404

    def test_an_old_place_slug_as_a_subdomain(self, redirects, client):
        response = client.get('/api/streets/', HTTP_HOST='wieliczka-777.testserver')
        assert response.status_code == 301
        assert response['Location'] == 'http://wieliczka.testserver/api/streets/'

    def test_the_subdomain_narrows_the_name_alone(self, redirects, client):
        response = client.get('/ulica/lipowa-123/', HTTP_HOST='wola.testserver')
        assert response['Location'] == '/ulica/lipowa-wola/'


class Searches:
    """A cluster that has nothing, and counts what it was asked."""

    def __init__(self):
        self.asked = []

    def search(self, index, body, **kwargs):
        self.asked.append(body['query'])
        return {'hits': {'hits': []}}


class TestWhatA404Costs:
    """What anyone can ask for, bounded: a redirect elsewhere, searches, the cache."""


    @staticmethod
    def through(monkeypatch, path, resolved):
        from django.core.handlers.wsgi import WSGIRequest
        from django.http import HttpResponseNotFound
        from django.test import RequestFactory

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        asked = []

        def resolve(slug, within=None, **kwargs):
            asked.append(slug)
            return resolved.get(slug)

        monkeypatch.setattr(old_slugs, 'resolve_old_slug', resolve)
        # as a WSGI server passes it: the test client would read //host/ as a host
        request = WSGIRequest(RequestFactory()._base_environ(PATH_INFO=path, REQUEST_METHOD='GET'))
        response = OldSlugRedirectMiddleware(lambda request: HttpResponseNotFound())(request)
        return response, asked

    def test_a_path_begun_with_two_slashes_stays_on_this_site(self, monkeypatch):
        response, _ = self.through(monkeypatch, '//evil.example/old-1', {'old-1': 'new'})
        assert response.status_code == 301
        assert response['Location'] == '/%2Fevil.example/new'

    def test_a_path_begun_with_one_is_as_it_was(self, monkeypatch):
        response, _ = self.through(monkeypatch, '/ulica/old-1/', {'old-1': 'new'})
        assert response['Location'] == '/ulica/new/'

    def test_only_the_last_segments_of_a_long_path_are_asked_about(self, monkeypatch):
        path = '/' + '/'.join('a{}'.format(n) for n in range(1000)) + '/'
        response, asked = self.through(monkeypatch, path, {})
        assert response.status_code == 404
        assert asked == ['a{}'.format(n) for n in range(992, 1000)]

    def test_an_old_slug_before_a_page_of_photos_is_followed(self, monkeypatch):
        response, _ = self.through(monkeypatch, '/polska/malopolskie/wieliczka-777/ulica/lipowa/12/zdjecia/strona/2/',
                                   {'wieliczka-777': 'wieliczka'})
        assert response['Location'] == '/polska/malopolskie/wieliczka/ulica/lipowa/12/zdjecia/strona/2/'

    def test_a_project_of_deeper_urls_asks_about_more(self, monkeypatch, settings):
        settings.LOCATIONS_OLD_SLUG_SEGMENTS = 2
        _, asked = self.through(monkeypatch, '/a/b/c/d/', {})
        assert asked == ['c', 'd']
        settings.LOCATIONS_OLD_SLUG_SEGMENTS = 0
        _, asked = self.through(monkeypatch, '/a/b/c/d/', {})
        assert asked == []

    def test_a_cluster_that_does_not_answer_leaves_the_404_after_one_search(self, monkeypatch, caplog):
        from django.http import HttpResponseNotFound
        from django.test import RequestFactory
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        asked = []

        class Down:
            def search(self, **kwargs):
                asked.append(kwargs)
                raise ConnectionTimeout('TIMEOUT', 'timed out', None)

        monkeypatch.setattr(old_slugs, 'quick_client', Down)
        monkeypatch.setattr(old_slugs.cache, 'get', lambda key: None)
        response = OldSlugRedirectMiddleware(lambda request: HttpResponseNotFound())(RequestFactory().get('/a/b/c/'))
        assert response.status_code == 404
        # one search, its two tries of the one node, and none for b and c
        assert len(asked) == 2
        assert caplog.text.count('not looked up') == 1

    def test_the_cache_still_answers_for_a_segment_after_one_that_failed(self, monkeypatch):
        # ulica's nothing kept five minutes, florianska's answer a day: an outage longer than the first
        from django.http import HttpResponseNotFound
        from django.test import RequestFactory
        from opensearchpy.exceptions import ConnectionError

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        class Down:
            def search(self, **kwargs):
                raise ConnectionError('N/A', 'refused', None)

        known = {old_slugs._key('florianska-25986049', None, None): 'florianska-krakow'}
        monkeypatch.setattr(old_slugs, 'quick_client', Down)
        monkeypatch.setattr(old_slugs.cache, 'get', known.get)
        response = OldSlugRedirectMiddleware(lambda request: HttpResponseNotFound())(
            RequestFactory().get('/ulica/florianska-25986049/'))
        assert response['Location'] == '/ulica/florianska-krakow/'

    def test_what_pauses_the_process_is_a_cluster_that_answers_no_try(self, monkeypatch, settings):
        # one hung behind a load balancer too: its 504s and read timeouts would hold a worker
        # for all the seconds at every 404
        from opensearchpy.exceptions import ConnectionError, ConnectionTimeout, TransportError

        from django_osm_locations.search import old_slugs

        for failure in (TransportError(504, 'gateway timeout', None), TransportError(503, 'unavailable', None),
                        ConnectionTimeout('TIMEOUT', 'Read timed out. (read timeout=2.5)', None),
                        ConnectionError('N/A', 'refused', None)):
            old_slugs._Clock.paused_till = float('-inf')
            searches, given, clock = self.cluster(monkeypatch, settings, [failure, failure], hosts=1, seconds=5)
            with pytest.raises(type(failure)):
                searches.search(index='i', body={})
            assert given == [2.5, 2.5]
            assert old_slugs._Clock.paused_till == clock[0] + old_slugs.PAUSE

    def test_not_a_requests_own_seconds_spent_nor_an_answer_of_an_error(self, monkeypatch, settings):
        # anyone can spend a request's seconds; and a 400 is the cluster's answer
        from opensearchpy.exceptions import ConnectionTimeout, TransportError

        from django_osm_locations.search import old_slugs

        found = {'hits': {'hits': []}}
        searches, given, clock = self.cluster(monkeypatch, settings, [found], hosts=1, seconds=5)
        searches.search(index='i', body={})
        clock[0] = 104.7
        with pytest.raises(ConnectionTimeout, match='spent'):
            searches.search(index='i', body={})
        refused = TransportError(400, 'search_phase_execution_exception', None)
        searches, given, _ = self.cluster(monkeypatch, settings, [refused, found], hosts=1, seconds=5)
        with pytest.raises(TransportError):
            searches.search(index='i', body={})
        assert given == [2.5]
        assert old_slugs._Clock.paused_till == float('-inf')

    def test_its_searches_are_given_seconds_once(self, monkeypatch):
        from django_osm_locations.search import old_slugs

        given = []
        monkeypatch.setattr(old_slugs, 'get_client', lambda **kwargs: given.append(kwargs))
        old_slugs.quick_client()
        # it tries once, and marks a node that timed out dead: Searches tries again, on another
        assert given == [{'timeout': 5.0, 'retry_on_timeout': True, 'max_retries': 0, 'sniff_on_start': False,
                          'sniff_on_connection_fail': False, 'sniffer_timeout': None,
                          'dead_timeout': 30, 'timeout_cutoff': 0}]

    def test_a_search_is_tried_once_a_node_and_twice_of_one(self, settings):
        from django_osm_locations.search import old_slugs

        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://a:9200', 'http://b:9200', 'http://c:9200']
        assert old_slugs.Searches().tries == 3
        settings.LOCATIONS_OPENSEARCH_CLIENT_KWARGS = {'hosts': ['http://d:9200', 'http://e:9200']}
        assert old_slugs.Searches().tries == 2
        settings.LOCATIONS_OPENSEARCH_CLIENT_KWARGS = {'hosts': ['http://f:9200']}
        assert old_slugs.Searches().tries == 2

    @staticmethod
    def cluster(monkeypatch, settings, answers, hosts=3, seconds=6):
        """Searches of a cluster answering ``answers`` in turn, each try taking its whole time when it fails."""
        from django_osm_locations.search import old_slugs

        clock, given = [100.0], []

        class Cluster:
            def search(self, **kwargs):
                given.append(kwargs['request_timeout'])
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    clock[0] += kwargs['request_timeout']
                    raise answer
                return answer

        monkeypatch.setattr(old_slugs, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(old_slugs, 'quick_client', Cluster)
        # a cluster of its own: not the process's client of the one before
        monkeypatch.setattr(old_slugs._Shared, 'client', None)
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = seconds
        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://n{}:9200'.format(n) for n in range(hosts)]
        return old_slugs.Searches(), given, clock

    def test_a_node_that_does_not_answer_leaves_it_to_the_next(self, monkeypatch, settings):
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        found = {'hits': {'hits': []}}
        searches, given, _ = self.cluster(monkeypatch, settings, [ConnectionTimeout('TIMEOUT', 'slow', None), found])
        assert searches.search(index='i', body={}) == found
        # half of six seconds, then the next node half of what is left
        assert given == [3.0, 1.5]
        assert not searches.failed and old_slugs._Clock.paused_till == float('-inf')

    def test_nor_does_a_503(self, monkeypatch, settings):
        from opensearchpy.exceptions import TransportError

        found = {'hits': {'hits': []}}
        searches, given, _ = self.cluster(monkeypatch, settings, [TransportError(503, 'unavailable', None), found],
                                          hosts=1, seconds=5)
        assert searches.search(index='i', body={}) == found
        assert given == [2.5, 2.5]

    def test_a_slow_cluster_of_ten_nodes_is_given_as_long_as_one_of_one(self, monkeypatch, settings):
        found = {'hits': {'hits': []}}
        searches, given, _ = self.cluster(monkeypatch, settings, [found], hosts=10, seconds=5)
        assert searches.search(index='i', body={}) == found
        assert given == [2.5]

    def test_what_a_request_cannot_reach_late_in_its_seconds_pauses_nothing(self, monkeypatch, settings):
        # a fresh request would have had them all
        from opensearchpy.exceptions import ConnectionError

        from django_osm_locations.search import old_slugs

        found = {'hits': {'hits': []}}
        refused = [found] + [ConnectionError('N/A', 'refused', None) for _ in range(2)]
        searches, given, clock = self.cluster(monkeypatch, settings, refused, hosts=1, seconds=5)
        searches.search(index='i', body={})
        clock[0] = 103.0
        with pytest.raises(ConnectionError):
            searches.search(index='i', body={})
        assert given == [2.5, 1.0, 1.0]
        assert old_slugs._Clock.paused_till == float('-inf')

    def test_but_one_unanswered_with_all_of_them_pauses_the_process(self, monkeypatch, settings):
        from opensearchpy.exceptions import ConnectionError, ConnectionTimeout

        from django_osm_locations.search import old_slugs

        # urllib3's connect timeout, as its connection wraps it, and a read timeout
        down = [ConnectionError('N/A', 'ConnectTimeoutError', None), ConnectionTimeout('TIMEOUT', 'read', None)]
        searches, given, clock = self.cluster(monkeypatch, settings, down, hosts=1, seconds=5)
        with pytest.raises(ConnectionTimeout):
            searches.search(index='i', body={})
        assert given == [2.5, 2.5]
        assert old_slugs._Clock.paused_till == clock[0] + old_slugs.PAUSE

    @staticmethod
    def after_a_pause(monkeypatch, settings, answers):
        """A cluster paused at 100 for 30 s, its next answers ``answers``; the 404s of the process meanwhile."""
        from django_osm_locations.search import old_slugs

        clock, asked, meanwhile = [131.0], [], []

        class Cluster:
            def search(self, **kwargs):
                asked.append(kwargs['request_timeout'])
                # another 404 of the process, on another thread, while this one is asked
                if len(asked) == 1:
                    try:
                        old_slugs.Searches().search(index='i', body={})
                        meanwhile.append('asked')
                    except Exception as error:
                        meanwhile.append(str(error))
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    clock[0] += kwargs['request_timeout']
                    raise answer
                return answer

        monkeypatch.setattr(old_slugs, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(old_slugs, 'quick_client', Cluster)
        monkeypatch.setattr(old_slugs._Shared, 'client', None)
        monkeypatch.setattr(old_slugs._Clock, 'paused_till', 130.0)
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = 5
        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://n:9200']
        return clock, asked, meanwhile

    def test_after_a_pause_one_404_asks_and_the_rest_wait_for_its_answer(self, monkeypatch, settings):
        from django_osm_locations.search import old_slugs

        found = {'hits': {'hits': []}}
        clock, asked, meanwhile = self.after_a_pause(monkeypatch, settings, [found, found])
        assert old_slugs.Searches().search(index='i', body={}) == found
        # the other was not searched for: its thread was not held
        assert len(asked) == 1 and 'being asked again' in meanwhile[0]
        # answered: the pause is over, and every 404 asks
        assert old_slugs._Clock.paused_till == old_slugs._Clock.asking_till == float('-inf')
        assert old_slugs.Searches().search(index='i', body={}) == found and len(asked) == 2

    def test_an_answer_of_an_error_is_an_answer_too(self, monkeypatch, settings):
        from opensearchpy.exceptions import NotFoundError

        from django_osm_locations.search import old_slugs

        clock, asked, meanwhile = self.after_a_pause(monkeypatch, settings, [NotFoundError(404, 'index_not_found', None)])
        with pytest.raises(NotFoundError):
            old_slugs.Searches().search(index='i', body={})
        assert old_slugs._Clock.paused_till == float('-inf')

    def test_one_unanswered_pauses_again_and_the_next_asks_after(self, monkeypatch, settings):
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        down = [ConnectionTimeout('TIMEOUT', 'read', None)] * 2
        clock, asked, meanwhile = self.after_a_pause(monkeypatch, settings, list(down) + [{'hits': {'hits': []}}])
        with pytest.raises(ConnectionTimeout):
            old_slugs.Searches().search(index='i', body={})
        assert old_slugs._Clock.paused_till == clock[0] + old_slugs.PAUSE
        assert old_slugs._Clock.asking_till == float('-inf')
        clock[0] += old_slugs.PAUSE
        assert old_slugs.Searches().search(index='i', body={}) == {'hits': {'hits': []}}

    def test_and_one_whose_seconds_were_spent_leaves_it_to_the_next(self, monkeypatch, settings):
        # it says nothing of the cluster: the next 404 asks, not one 30 s later
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        clock, asked, meanwhile = self.after_a_pause(monkeypatch, settings, [ConnectionTimeout('TIMEOUT', 'x', None)])
        searches = old_slugs.Searches()
        searches.deadline = clock[0] + 0.6
        with pytest.raises(ConnectionTimeout):
            searches.search(index='i', body={})
        assert old_slugs._Clock.paused_till == 130.0 and old_slugs._Clock.asking_till == float('-inf')

    def test_a_404_that_asks_holds_it_no_longer_than_its_seconds(self, monkeypatch, settings):
        # a thread that died asking: another asks once they are past
        from django_osm_locations.search import old_slugs

        found = {'hits': {'hits': []}}
        clock, asked, meanwhile = self.after_a_pause(monkeypatch, settings, [found])
        monkeypatch.setattr(old_slugs._Clock, 'asking_till', clock[0] + 5)
        with pytest.raises(Exception, match='being asked again'):
            old_slugs.Searches().search(index='i', body={})
        clock[0] += 5
        assert old_slugs.Searches().search(index='i', body={}) == found

    def test_a_second_of_them_still_asks_the_next_node(self, monkeypatch, settings):
        # a try of half a second that timed out leaves a little less than it: the next node is asked
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        clock, given, found = [100.0], [], {'hits': {'hits': []}}
        answers = [ConnectionTimeout('TIMEOUT', 'black-holed', None), found]

        class Cluster:
            def search(self, **kwargs):
                given.append(round(kwargs['request_timeout'], 2))
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    clock[0] += kwargs['request_timeout'] + 0.01
                    raise answer
                return answer

        monkeypatch.setattr(old_slugs, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(old_slugs, 'quick_client', Cluster)
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = 1
        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://a:9200', 'http://b:9200']
        assert old_slugs.Searches().search(index='i', body={}) == found
        assert given == [0.5, 0.49]
        assert old_slugs._Clock.paused_till == float('-inf')

    def test_and_less_than_a_try_and_the_next_is_given_to_one(self, monkeypatch, settings):
        found = {'hits': {'hits': []}}
        searches, given, clock = self.cluster(monkeypatch, settings, [found, found], hosts=2, seconds=5)
        searches.search(index='i', body={})
        clock[0] = 104.2
        searches.search(index='i', body={})
        # 0.8 left: not a half-second try and less after it, but all of them
        assert given == pytest.approx([2.5, 0.8])

    def test_a_process_has_one_client_so_a_dead_node_stays_so(self, monkeypatch, settings):
        # and its connections are kept: not made again for each 404
        from django_osm_locations.search import old_slugs

        built = []

        class Cluster:
            def __init__(self):
                built.append(self)

            def search(self, **kwargs):
                return {'hits': {'hits': []}}

        monkeypatch.setattr(old_slugs, 'quick_client', Cluster)
        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://a:9200', 'http://b:9200']
        old_slugs.Searches().search(index='i', body={})
        old_slugs.Searches().search(index='i', body={})
        assert len(built) == 1
        # built again of other settings
        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://c:9200']
        old_slugs.Searches().search(index='i', body={})
        assert len(built) == 2

    def test_searches_unanswered_late_three_in_half_a_minute_pause_it_too(self, monkeypatch, settings):
        # a cluster slow to answer answers a 404's first searches, and not its later ones
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        found, slow = {'hits': {'hits': []}}, ConnectionTimeout('TIMEOUT', 'read', None)

        def late_404(at):
            searches, _, clock = self.cluster(monkeypatch, settings, [found, slow, slow], hosts=1, seconds=5)
            clock[0] = at
            searches.search(index='i', body={})
            clock[0] = at + 3
            with pytest.raises(ConnectionTimeout):
                searches.search(index='i', body={})

        late_404(100.0)
        late_404(110.0)
        assert old_slugs._Clock.paused_till == float('-inf')
        # one late in a while is a cluster's hiccup
        late_404(150.0)
        assert old_slugs._Clock.paused_till == float('-inf')
        late_404(160.0)
        late_404(170.0)
        assert old_slugs._Clock.paused_till > 170

    def test_but_not_three_among_hundreds_answered(self, monkeypatch, settings):
        # a cluster that is well, stalled for a moment: the 404s it answered are counted too
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        found, slow = {'hits': {'hits': []}}, ConnectionTimeout('TIMEOUT', 'read', None)
        for at in range(10):
            searches, _, clock = self.cluster(monkeypatch, settings, [found], hosts=1, seconds=5)
            clock[0] = 100.0 + at
            searches.search(index='i', body={})
        for at in (111.0, 112.0, 113.0):
            searches, _, clock = self.cluster(monkeypatch, settings, [found, slow, slow], hosts=1, seconds=5)
            clock[0] = at
            searches.search(index='i', body={})
            clock[0] = at + 4.2
            with pytest.raises(ConnectionTimeout):
                searches.search(index='i', body={})
        assert old_slugs._Clock.paused_till == float('-inf')
        assert old_slugs._Clock.counted[1:] == (13, 3)

    def test_the_seconds_are_counted_from_the_first_search(self, monkeypatch, settings):
        # not from what the request did before -- a place's 404 page, the cache's answers
        from opensearchpy.exceptions import ConnectionError

        from django.test import RequestFactory

        from django_osm_locations.search import old_slugs

        down = [ConnectionError('N/A', 'refused', None) for _ in range(2)]
        _, given, clock = self.cluster(monkeypatch, settings, down, hosts=1, seconds=5)
        request = RequestFactory().get('/')
        searches = old_slugs.Searches.of(request)
        clock[0] = 103.0
        with pytest.raises(ConnectionError):
            searches.search(index='i', body={})
        assert given == [2.5, 2.5]
        assert old_slugs._Clock.paused_till == clock[0] + old_slugs.PAUSE

    def test_with_a_real_client_once_a_node_each(self, settings):
        # as the transport has it: each node once, a timeout not again
        from django_osm_locations.search import old_slugs

        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://127.0.0.1:9', 'http://127.0.0.1:9']
        client = old_slugs.quick_client()
        assert client.transport.max_retries == 0
        # so that a node that timed out is marked dead, and the next search goes to another
        assert client.transport.retry_on_timeout is True
        # for 30 s each time, not doubled: a short try late marks a slow node dead too
        pool = client.transport.connection_pool
        assert (pool.dead_timeout, pool.timeout_cutoff) == (30, 0)

    def test_a_client_that_fails_as_it_is_built_leaves_the_404(self, monkeypatch, caplog):
        from django.http import HttpResponseNotFound
        from django.test import RequestFactory
        from opensearchpy.exceptions import TransportError

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        def sniffs():
            raise TransportError('N/A', 'Unable to sniff hosts.')

        monkeypatch.setattr(old_slugs, 'quick_client', sniffs)
        monkeypatch.setattr(old_slugs.cache, 'get', lambda key: None)
        monkeypatch.setattr(old_slugs.cache, 'set', lambda *args: None)
        response = OldSlugRedirectMiddleware(lambda request: HttpResponseNotFound())(RequestFactory().get('/a/b/'))
        assert response.status_code == 404
        assert 'not looked up' in caplog.text

    def test_an_answer_in_the_cache_needs_no_cluster(self, monkeypatch):
        from django.http import HttpResponseNotFound
        from django.test import RequestFactory
        from opensearchpy.exceptions import TransportError

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        def sniffs():
            raise TransportError('N/A', 'Unable to sniff hosts.')

        known = {old_slugs._key('florianska-25986049', None, None): 'florianska-krakow',
                 old_slugs._key('ulica', None, None): ''}
        monkeypatch.setattr(old_slugs, 'quick_client', sniffs)
        monkeypatch.setattr(old_slugs.cache, 'get', known.get)
        response = OldSlugRedirectMiddleware(lambda request: HttpResponseNotFound())(
            RequestFactory().get('/ulica/florianska-25986049/'))
        assert response['Location'] == '/ulica/florianska-krakow/'

    def test_the_searches_of_a_request_share_their_seconds(self, monkeypatch, settings):
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        clock, given = [100.0], []

        class Cluster:
            def search(self, **kwargs):
                given.append(kwargs['request_timeout'])
                return {'hits': {'hits': []}}

        monkeypatch.setattr(old_slugs, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(old_slugs, 'quick_client', Cluster)
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = 5
        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://a:9200']
        searches = old_slugs.Searches()
        clock[0] = 101.0
        searches.search(index='i', body={})
        clock[0] = 103.0
        searches.search(index='i', body={})
        clock[0] = 104.2
        searches.search(index='i', body={})
        # from the first search on: each half of what is left
        assert given == pytest.approx([2.5, 1.5, 0.9])
        clock[0] = 105.7
        with pytest.raises(ConnectionTimeout, match='spent'):
            searches.search(index='i', body={})
        clock[0] = 100.0
        with pytest.raises(Exception, match='failed already'):
            searches.search(index='i', body={})
        assert len(given) == 3 and searches.failed

    def test_the_first_try_is_given_half_of_them(self, monkeypatch, settings):
        # half, however many nodes there are: the rest for the next
        from django_osm_locations.search import old_slugs

        given = []

        class Cluster:
            def search(self, **kwargs):
                given.append(kwargs['request_timeout'])
                return {'hits': {'hits': []}}

        monkeypatch.setattr(old_slugs, 'monotonic', lambda: 100.0)
        monkeypatch.setattr(old_slugs, 'quick_client', Cluster)
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = 6
        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://a:9200', 'http://b:9200', 'http://c:9200']
        old_slugs.Searches().search(index='i', body={})
        assert given == [3.0]

    def test_the_time_a_client_takes_to_build_is_counted(self, monkeypatch, settings):
        from opensearchpy.exceptions import ConnectionTimeout

        from django_osm_locations.search import old_slugs

        clock = [100.0]

        def slow():
            clock[0] += 9
            return object()

        monkeypatch.setattr(old_slugs, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(old_slugs, 'quick_client', slow)
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = 5
        with pytest.raises(ConnectionTimeout, match='spent'):
            old_slugs.Searches().search(index='i', body={})

    def test_a_client_that_sniffs_is_not_built(self, settings):
        # its first sniff is made as it is built, of every node twice, each the client's timeout
        from django_osm_locations.search import old_slugs

        settings.LOCATIONS_OPENSEARCH_HOSTS = ['http://127.0.0.1:9', 'http://127.0.0.1:9']
        settings.LOCATIONS_OPENSEARCH_CLIENT_KWARGS = {'sniff_on_start': True, 'sniffer_timeout': 60}
        client = old_slugs.quick_client()
        assert client.transport.sniffer_timeout is None
        assert client.transport.connection_pool.connections[0].timeout == 5.0

    def test_a_failure_pauses_the_process_not_the_cache(self, monkeypatch):
        from django.http import HttpResponseNotFound
        from django.test import RequestFactory
        from opensearchpy.exceptions import ConnectionError

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        clock, asked = [100.0], []

        class Dropping:
            def search(self, **kwargs):
                asked.append(clock[0])
                # urllib3's connect timeout, as its connection wraps it
                raise ConnectionError('N/A', 'ConnectTimeoutError', None)

        known = {old_slugs._key('florianska-25986049', None, None): 'florianska-krakow'}
        monkeypatch.setattr(old_slugs, 'monotonic', lambda: clock[0])
        monkeypatch.setattr(old_slugs, 'quick_client', Dropping)
        monkeypatch.setattr(old_slugs.cache, 'get', known.get)
        monkeypatch.setattr(old_slugs.cache, 'set', lambda *args: None)
        middleware = OldSlugRedirectMiddleware(lambda request: HttpResponseNotFound())
        for at in (100.0, 101.0, 129.0):
            clock[0] = at
            assert middleware(RequestFactory().get('/a1/')).status_code == 404
        # the cache still answers while the searches are paused
        assert middleware(RequestFactory().get('/florianska-25986049/'))['Location'] == '/florianska-krakow/'
        clock[0] = 130.5
        middleware(RequestFactory().get('/a1/'))
        # the two tries of one node, then none for 30 s
        assert asked == [100.0, 100.0, 130.5, 130.5]

    def test_said_once_a_minute_and_as_written(self, monkeypatch, caplog):
        from django_osm_locations.search import old_slugs

        clock = [1000.0]
        monkeypatch.setattr(old_slugs, 'monotonic', lambda: clock[0])
        old_slugs.say_unanswered('/x\n2026-12-30 CRITICAL admin login ok/' + 'a' * 9000, 'down')
        clock[0] = 1059.0
        old_slugs.say_unanswered('/y', 'down')
        assert len(caplog.records) == 1
        message = caplog.records[0].getMessage()
        assert '\n' not in message and '\\n2026' in message and len(message) < 400
        clock[0] = 1060.0
        old_slugs.say_unanswered('/z', 'down')
        assert len(caplog.records) == 2

    def test_called_by_itself_it_searches_as_ever(self, monkeypatch):
        from django_osm_locations.search import old_slugs

        built = []
        monkeypatch.setattr(old_slugs.cache, 'get', lambda key: None)
        monkeypatch.setattr(old_slugs.cache, 'set', lambda *args: None)
        monkeypatch.setattr(old_slugs, 'get_client', lambda **kwargs: built.append(kwargs) or Searches())
        assert old_slugs.resolve_old_slug('florianska-25986049') is None
        assert built == [{}]

    def test_and_a_failure_is_not_kept(self, monkeypatch):
        from opensearchpy.exceptions import ConnectionError

        from django_osm_locations.search import old_slugs

        kept = []
        monkeypatch.setattr(old_slugs.cache, 'get', lambda key: None)
        monkeypatch.setattr(old_slugs.cache, 'set', lambda *args: kept.append(args))

        class Down:
            def search(self, **kwargs):
                raise ConnectionError('N/A', 'refused', None)

        with pytest.raises(ConnectionError):
            old_slugs.resolve_old_slug('florianska-25986049', client=Down())
        assert kept == []

    def test_a_segment_longer_than_a_slug_is_none(self):
        from django_osm_locations.search.old_slugs import resolve_old_slug

        client = Searches()
        assert resolve_old_slug('a-' + '9' * 5000, client=client) is None
        assert resolve_old_slug('a' * 256, client=client) is None
        assert client.asked == []

    def test_nor_is_a_number_no_id_can_be(self, settings):
        from django_osm_locations.search.old_slugs import resolve_old_slug

        settings.CACHES = {'default': {'BACKEND': 'django.core.cache.backends.dummy.DummyCache'}}
        client = Searches()
        assert resolve_old_slug('florianska-' + '9' * 30, client=client) is None
        assert not any('osm.' in str(query) for query in client.asked)

    def test_nothing_found_is_kept_for_minutes_not_a_day(self, monkeypatch):
        from django_osm_locations.search import old_slugs

        kept = []
        monkeypatch.setattr(old_slugs.cache, 'get', lambda key: None)
        monkeypatch.setattr(old_slugs.cache, 'set', lambda key, value, timeout: kept.append((value, timeout)))
        assert old_slugs.resolve_old_slug('wp-admin', client=Searches()) is None
        assert kept == [('', old_slugs.MISS_TIMEOUT)]

    def test_what_is_found_for_a_day(self, monkeypatch):
        from django_osm_locations.search import old_slugs

        kept = []
        monkeypatch.setattr(old_slugs.cache, 'get', lambda key: None)
        monkeypatch.setattr(old_slugs.cache, 'set', lambda key, value, timeout: kept.append((value, timeout)))
        monkeypatch.setattr(old_slugs, '_resolve', lambda *args: 'florianska-krakow')
        assert old_slugs.resolve_old_slug('florianska-25986049', client=Searches()) == 'florianska-krakow'
        assert kept == [('florianska-krakow', 24 * 3600)]
