"""
Host parsing for PlaceSubdomainMiddleware.

These run without a database: get_subdomain_from_host is a pure function of the
Host header and settings.ROOT_URL.
"""
import pytest
from django.test import RequestFactory, override_settings

from django_osm_locations.middleware import PlaceSubdomainMiddleware

parse = PlaceSubdomainMiddleware.get_subdomain_from_host


def request_for(host):
    return RequestFactory().get('/', HTTP_HOST=host)


@override_settings(ROOT_URL='example.com')
@pytest.mark.parametrize('host,expected', [
    # a place subdomain
    ('krakow.example.com', 'krakow'),
    ('krakow.example.com:8000', 'krakow'),
    ('KRAKOW.EXAMPLE.COM', 'krakow'),
    ('bielsko-biala.example.com', 'bielsko-biala'),
    # the apex domain is not a place
    ('example.com', None),
    ('example.com:8000', None),
    # reserved subdomains are not places -- "www" used to 404 as a place slug
    ('www.example.com', None),
    ('api.example.com', None),
    # not our domain at all
    ('evil.com', False),
    ('notexample.com', False),
    ('example.com.evil.com', False),
    # deeper nesting is not a place
    ('a.b.example.com', False),
])
def test_host_parsing(host, expected):
    assert parse(request_for(host)) == expected


@override_settings(ROOT_URL='example.co.uk')
@pytest.mark.parametrize('host,expected', [
    ('example.co.uk', None),
    ('krakow.example.co.uk', 'krakow'),
    ('www.example.co.uk', None),
])
def test_multipart_tld(host, expected):
    """Dot counting read 'example.co.uk' as the subdomain 'example'."""
    assert parse(request_for(host)) == expected


@override_settings(ROOT_URL='localhost:8000')
@pytest.mark.parametrize('host,expected', [
    ('localhost:8000', None),
    ('krakow.localhost:8000', 'krakow'),
])
def test_local_development(host, expected):
    """Single-label hosts were redirected away, breaking local development."""
    assert parse(request_for(host)) == expected


@override_settings(ROOT_URL='example.com', LOCATIONS_RESERVED_SUBDOMAINS={'shop'})
@pytest.mark.parametrize('host,expected', [
    ('shop.example.com', None),
    ('www.example.com', 'www'),   # no longer reserved once overridden
])
def test_reserved_subdomains_are_configurable(host, expected):
    assert parse(request_for(host)) == expected


@override_settings(ROOT_URL='example.com')
def test_place_is_always_set_on_apex():
    """
    Regression: request.place only existed on the subdomain branch, so any view
    reading it on the apex domain raised AttributeError.
    """
    captured = {}

    def view(request):
        captured['place'] = request.place
        captured['subdomain'] = request.subdomain
        from django.http import HttpResponse
        return HttpResponse('ok')

    middleware = PlaceSubdomainMiddleware(view)
    response = middleware(request_for('example.com'))

    assert response.status_code == 200
    assert captured['place'] is None
    assert captured['subdomain'] is None


@override_settings(ROOT_URL='example.com')
def test_foreign_host_redirects_to_root():
    middleware = PlaceSubdomainMiddleware(lambda r: None)
    response = middleware(request_for('evil.com'))
    assert response.status_code == 301
    assert response['Location'] == 'http://example.com'


@pytest.mark.django_db
class TestWhichPlaceAnswers:
    """A place not merged answers first, as only those are searched."""

    @pytest.fixture
    def places(self):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import Place

        kept = Place.objects.create(name='Wieliczka', slug='wieliczka', center=Point(20.06, 49.98))
        twin = Place.objects.create(name='Wieliczka', slug='wieliczka', center=Point(20.061, 49.981))
        twin.mark_as_merged(kept)
        old = Place.objects.create(name='Wieliczka Stara', slug='wieliczka-stara', center=Point(20.07, 49.99))
        old.mark_as_merged(kept)
        return kept

    def answer(self, host):
        captured = {}

        def view(request):
            from django.http import HttpResponse

            captured['place'] = request.place
            return HttpResponse('ok')

        with override_settings(ROOT_URL='example.com'):
            response = PlaceSubdomainMiddleware(view)(request_for(host))
        return response, captured.get('place')

    def test_a_merged_twin_is_not_a_500(self, places):
        response, place = self.answer('wieliczka.example.com')
        assert response.status_code == 200
        assert place == places

    def test_a_merged_place_answers_itself(self, places):
        # as before: a redirect to where it went would be cached for good,
        # and a later pack may undo the merge
        response, place = self.answer('wieliczka-stara.example.com')
        assert response.status_code == 200
        assert place.slug == 'wieliczka-stara'

    def test_nothing_is_a_404(self, places):
        from django.http import Http404

        with pytest.raises(Http404):
            self.answer('nigdzie.example.com')


@pytest.mark.django_db
class TestWhatIsLeft:
    def answer(self, host):
        return TestWhichPlaceAnswers.answer(None, host)

    def place(self, name, slug, **fields):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import Place

        return Place.objects.create(name=name, slug=slug, center=Point(19.0, 50.0), **fields)

    def test_merged_into_nothing_answers_itself(self):
        # a duplicate of a division, merged with no place to go to
        kept = self.place('Milton Keynes', 'milton-keynes')
        kept.mark_as_merged()
        response, place = self.answer('milton-keynes.example.com')
        assert (response.status_code, place) == (200, kept)

    def test_merged_into_a_row_gone_answers_itself(self):
        from django_osm_locations.models import Place

        gone = self.place('Lipno', 'lipno')
        old = self.place('Lipno Stare', 'lipno-stare')
        old.mark_as_merged(gone)
        Place.objects.filter(pk=gone.pk).delete()
        response, place = self.answer('lipno-stare.example.com')
        assert response.status_code == 200
        assert place.pk == old.pk

    def test_of_namesakes_the_one_slugs_rank_first(self):
        # in a database of Canada and then Britain, London is London, England
        self.place('London', 'london', population=383000)
        england = self.place('London', 'london', population=8900000)
        response, place = self.answer('london.example.com')
        assert (response.status_code, place.pk) == (200, england.pk)

    def test_of_two_merged_the_first_answers(self):
        first = self.place('Lipno Stare', 'lipno-stare')
        first.mark_as_merged()
        self.place('Lipno Stare', 'lipno-stare').mark_as_merged()
        response, place = self.answer('lipno-stare.example.com')
        assert (response.status_code, place.pk) == (200, first.pk)

    def test_a_suffix_of_a_merged_slug_goes_to_it(self):
        # douglas merged into nothing answers at its slug; so douglas-2 goes there
        self.place('Douglas', 'douglas').mark_as_merged()
        response, _ = self.answer('douglas-2.example.com')
        assert response.status_code == 301
        assert response['Location'] == 'http://douglas.example.com/'

    def test_a_second_word_is_not_a_suffix(self):
        from django.http import Http404

        self.place('Milton', 'milton')
        with pytest.raises(Http404):
            self.answer('milton-keynes.example.com')

    def test_nor_an_old_slug_by_osm_id(self):
        from django.http import Http404

        self.place('Nowa Wieś', 'nowa-wies')
        with pytest.raises(Http404):
            self.answer('nowa-wies-25986049.example.com')

    def test_an_old_slug_of_one_word_goes_to_the_bare_one(self):
        # as it always did, where OldSlugRedirectMiddleware is not there to say
        self.place('Wieliczka', 'wieliczka')
        response, _ = self.answer('wieliczka-25986049.example.com')
        assert response.status_code == 301
        assert response['Location'] == 'http://wieliczka.example.com/'

    def test_a_number_is(self):
        self.place('Kraków', 'krakow')
        response, _ = self.answer('krakow-2.example.com')
        assert response.status_code == 301
        assert response['Location'] == 'http://krakow.example.com/'

    def test_not_after_more_words_than_one(self):
        # nowa-wies-2 is no one Nowa Wieś of hundreds, and a 301 is kept for good
        from django.http import Http404

        self.place('Bielsko-Biała', 'bielsko-biala')
        with pytest.raises(Http404):
            self.answer('bielsko-biala-2.example.com')


@pytest.mark.django_db
class TestAnOldPlaceSlugWithTheClusterDown:
    """The subdomain's old slug, not looked up: a 404, not a 500."""


    def test_a_404_not_a_301_to_the_namesake(self, monkeypatch, caplog):
        # the bare slug's is another Wieliczka, maybe: a 301 to it, kept by
        # browsers and search engines for good, is not for a cluster that blinked
        from django.http import Http404
        from opensearchpy.exceptions import ConnectionError

        from django_osm_locations.search import old_slugs

        def down(slug, **kwargs):
            raise ConnectionError('N/A', 'refused', None)

        monkeypatch.setattr(old_slugs, 'resolve_old_slug', down)
        TestWhatIsLeft.place(None, 'Wieliczka', 'wieliczka')
        with override_settings(MIDDLEWARE=['django_osm_locations.middleware.OldSlugRedirectMiddleware']):
            with pytest.raises(Http404):
                TestWhatIsLeft.answer(None, 'wieliczka-25986049.example.com')
        assert 'not looked up' in caplog.text

    def test_and_the_path_is_not_asked_about_again(self, monkeypatch, caplog):
        # one search, one wait: the 404 the subdomain raises reaches the path's middleware
        from django.core.handlers.exception import convert_exception_to_response
        from opensearchpy.exceptions import ConnectionError

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        asked = []

        class Down:
            def search(self, **kwargs):
                asked.append(kwargs)
                raise ConnectionError('N/A', 'refused', None)

        def view(request):
            from django.http import HttpResponse

            return HttpResponse('ok')

        monkeypatch.setattr(old_slugs, 'quick_client', Down)
        monkeypatch.setattr(old_slugs.cache, 'get', lambda key: None)
        stack = convert_exception_to_response(OldSlugRedirectMiddleware(
            convert_exception_to_response(PlaceSubdomainMiddleware(view))))
        request = RequestFactory().get('/ulica/lipowa-1/', HTTP_HOST='nowhere-25986049.example.com')
        with override_settings(ROOT_URL='example.com',
                               MIDDLEWARE=['django_osm_locations.middleware.OldSlugRedirectMiddleware']):
            response = stack(request)
        assert response.status_code == 404
        # the subdomain's search, its two tries of the one node, and none for the path
        assert len(asked) == 2
        assert caplog.text.count('not looked up') == 1

    def test_but_the_paths_answers_in_the_cache_are_given(self, monkeypatch):
        from django.core.handlers.exception import convert_exception_to_response
        from opensearchpy.exceptions import ConnectionError

        from django_osm_locations.middleware import OldSlugRedirectMiddleware
        from django_osm_locations.search import old_slugs

        class Down:
            def search(self, **kwargs):
                raise ConnectionError('N/A', 'refused', None)

        def view(request):
            from django.http import HttpResponse

            return HttpResponse('ok')

        known = {old_slugs._key('lipowa-1', None, 'nowhere-25986049'): 'lipowa'}
        monkeypatch.setattr(old_slugs, 'quick_client', Down)
        monkeypatch.setattr(old_slugs.cache, 'get', known.get)
        stack = convert_exception_to_response(OldSlugRedirectMiddleware(
            convert_exception_to_response(PlaceSubdomainMiddleware(view))))
        request = RequestFactory().get('/ulica/lipowa-1/', HTTP_HOST='nowhere-25986049.example.com')
        with override_settings(ROOT_URL='example.com',
                               MIDDLEWARE=['django_osm_locations.middleware.OldSlugRedirectMiddleware']):
            response = stack(request)
        assert response['Location'] == '/ulica/lipowa/'
