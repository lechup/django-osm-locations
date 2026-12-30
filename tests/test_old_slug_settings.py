"""The old slugs' settings, as an operator may write them: none makes a 404 a 500."""
import logging

import pytest

from django_osm_locations import conf


@pytest.fixture(autouse=True)
def said_afresh(monkeypatch):
    monkeypatch.setattr(conf, '_misread_said', set())


class TestTheirSeconds:
    @pytest.mark.parametrize('asked,seconds', [
        (5, 5.0), (2.5, 2.5), ('5s', 5.0), ('3', 3.0), (' 1.5 s ', 1.5), ('1500ms', 1.5),
        # as LOCATIONS_SEARCH_TIMEOUT has it: None is no limit there, the default here
        (None, 5.0),
    ])
    def test_a_number_or_the_search_timeouts_form(self, settings, asked, seconds):
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = asked
        assert conf.get_old_slug_timeout() == seconds

    def test_unset_five(self, settings):
        del settings.LOCATIONS_OLD_SLUG_TIMEOUT
        assert conf.get_old_slug_timeout() == 5.0

    @pytest.mark.parametrize('asked', [0, 0.3, 0.5, '500ms', '100ms', -2])
    def test_a_second_at_least(self, settings, asked):
        # half of one were no search at all: a try takes half a second at least, and the
        # client is built in them
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = asked
        assert conf.get_old_slug_timeout() == 1.0

    @pytest.mark.parametrize('asked', ['five', '5 minutes', [5], True, float('nan'), '1e3',
                                       float('inf'), 10 ** 400, '9' * 400])
    def test_what_cannot_be_read_is_the_default_said_once(self, settings, caplog, asked):
        settings.LOCATIONS_OLD_SLUG_TIMEOUT = asked
        with caplog.at_level(logging.WARNING, logger='django_osm_locations.conf'):
            assert conf.get_old_slug_timeout() == 5.0
            assert conf.get_old_slug_timeout() == 5.0
        assert caplog.text.count('LOCATIONS_OLD_SLUG_TIMEOUT') == 1


class TestTheirSegments:
    @pytest.mark.parametrize('asked,segments', [(8, 8), (2, 2), ('3', 3), (0, 0), (-1, 0), (None, 8)])
    def test_a_number(self, settings, asked, segments):
        settings.LOCATIONS_OLD_SLUG_SEGMENTS = asked
        assert conf.get_old_slug_segments() == segments

    @pytest.mark.parametrize('asked', ['eight', [8], 2.5j, float('inf'), float('nan')])
    def test_what_cannot_be_read_is_the_default(self, settings, caplog, asked):
        settings.LOCATIONS_OLD_SLUG_SEGMENTS = asked
        with caplog.at_level(logging.WARNING, logger='django_osm_locations.conf'):
            assert conf.get_old_slug_segments() == 8
        assert 'LOCATIONS_OLD_SLUG_SEGMENTS' in caplog.text


def test_a_404_is_a_404_whatever_they_say(settings, monkeypatch):
    from django.http import HttpResponseNotFound
    from django.test import RequestFactory

    from django_osm_locations.middleware import OldSlugRedirectMiddleware
    from django_osm_locations.search import old_slugs

    settings.LOCATIONS_OLD_SLUG_TIMEOUT = '5 s please'
    settings.LOCATIONS_OLD_SLUG_SEGMENTS = None
    monkeypatch.setattr(old_slugs, 'resolve_old_slug', lambda *args, **kwargs: None)
    middleware = OldSlugRedirectMiddleware(lambda request: HttpResponseNotFound())
    assert middleware(RequestFactory().get('/a1/b2/')).status_code == 404
