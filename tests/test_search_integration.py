"""
End-to-end: PostGIS -> reindex -> alias -> API.

Needs the OpenSearch container from docker-compose.test.yml, so it is opt-in:

    docker compose -f docker-compose.test.yml up -d
    pytest -m search
"""
import uuid

import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon
from django.utils.text import slugify

from django_osm_locations.models import Country, Place, Street
from django_osm_locations.search.indexer import Reindexer
from django_osm_locations.search.indexes import INDEXES

from .conftest import square

pytestmark = [pytest.mark.search, pytest.mark.django_db]

pytest.importorskip('opensearchpy', reason='needs opensearch-py')


@pytest.fixture(scope='session')
def opensearch():
    from django_osm_locations.search.client import get_client

    client = get_client()
    try:
        client.info()
    except Exception as exc:  # pragma: no cover - depends on the environment
        pytest.skip('OpenSearch is not reachable: {}'.format(exc))
    return client


@pytest.fixture
def prefix(opensearch):
    """A private index prefix per test, torn down afterwards."""
    value = 'test-{}'.format(uuid.uuid4().hex[:8])
    yield value
    opensearch.indices.delete(index='{}-*'.format(value), ignore_unavailable=True)


@pytest.fixture
def populated(db):
    # seeded by migration 0031; take it rather than creating a duplicate
    poland, _ = Country.objects.get_or_create(
        iso2='PL', iso3='POL', un=616,
        defaults={'name': 'Polska', 'slug': 'polska'},
    )
    poland.border = MultiPolygon(square(0, 0, 10))
    poland.save()
    krakow = Place.objects.create(name='Kraków', border=MultiPolygon(square(1, 1)))
    munchen = Place.objects.create(name='München', border=MultiPolygon(square(3, 3)))
    merged = Place.objects.create(name='Duplicate', border=MultiPolygon(square(5, 5)))
    merged.mark_as_merged()
    street = Street.objects.create(
        name='Floriańska',
        lines=MultiLineString(LineString((1.1, 1.1), (1.2, 1.2))),
        place=[['Kraków', 'krakow']],
    )
    return {'country': poland, 'krakow': krakow, 'munchen': munchen,
            'merged': merged, 'street': street}


def reindex(name, prefix, client):
    reindexer = Reindexer(INDEXES[name], client=client, prefix=prefix)
    reindexer.create()
    reindexer.populate()
    reindexer.promote()
    return reindexer


class TestReindex:
    def test_indexes_every_row(self, populated, prefix, opensearch):
        reindexer = reindex('places', prefix, opensearch)
        # 3 places exist, 1 is merged and therefore not indexed
        assert reindexer.database_count() == 2
        assert reindexer.indexed_count() == 2

    def test_the_index_refreshes_again_once_written(self, populated, prefix, opensearch):
        """Off while it is written, then OpenSearch's default: a promoted index takes updates."""
        reindexer = reindex('places', prefix, opensearch)
        settings = opensearch.indices.get_settings(index=reindexer.index_name)
        assert 'refresh_interval' not in settings[reindexer.index_name]['settings']['index']

    def test_merged_rows_stay_in_the_database(self, populated, prefix, opensearch):
        reindex('places', prefix, opensearch)
        assert Place.objects.count() == 3, 'reindexing must not delete anything'

    def test_alias_points_at_the_new_index(self, populated, prefix, opensearch):
        reindexer = reindex('places', prefix, opensearch)
        assert reindexer.aliased_indexes() == [reindexer.index_name]
        assert reindexer.live_count() == 2

    def test_rebuild_swaps_the_alias_and_keeps_the_old_index(self, populated, prefix, opensearch):
        first = reindex('places', prefix, opensearch)
        Place.objects.create(name='Gdańsk', border=MultiPolygon(square(7, 7)))

        second = Reindexer(INDEXES['places'], client=opensearch, prefix=prefix,
                           suffix='rebuild')
        second.create()
        second.populate()
        replaced = second.promote()

        assert second.live_count() == 3
        assert first.index_name in replaced
        assert opensearch.indices.exists(index=first.index_name), \
            'the previous index is the rollback path and must survive'

    def test_geometry_round_trips(self, populated, prefix, opensearch):
        reindexer = reindex('places', prefix, opensearch)
        hit = opensearch.search(
            index=reindexer.alias,
            body={'query': {'term': {'slug': 'krakow'}}},
        )['hits']['hits'][0]['_source']
        assert hit['geometry']['type'] == 'MultiPolygon'
        assert hit['center']['lon']


class TestSearchAPI:
    @pytest.fixture(autouse=True)
    def indexed(self, populated, prefix, opensearch, settings):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        # the test client talks to "testserver"; without this the subdomain
        # middleware treats it as a foreign host and 301s every request away
        settings.ROOT_URL = 'testserver'
        for name in ('countries', 'places', 'streets'):
            reindex(name, prefix, opensearch)

    def test_search_across_types(self, client):
        body = client.get('/api/search/', {'q': 'krak'}).json()
        assert body['total'] >= 1
        assert any(hit['slug'] == 'krakow' for hit in body['results'])

    def test_prefix_matching(self, client):
        """The whole point of the edge-ngram analyser."""
        for query in ('k', 'kra', 'krakow'):
            body = client.get('/api/search/', {'q': query, 'type': 'places'}).json()
            assert any(h['slug'] == 'krakow' for h in body['results']), query

    def test_umlaut_search(self, client):
        """asciifolding means München is reachable both ways."""
        for query in ('münch', 'munch'):
            body = client.get('/api/search/', {'q': query, 'type': 'places'}).json()
            assert any(h['slug'] == 'munchen' for h in body['results']), query

    def test_type_filter(self, client):
        body = client.get('/api/search/', {'type': 'streets'}).json()
        assert all(hit['type'] == 'streets' for hit in body['results'])

    def test_unknown_type_is_a_400(self, client):
        response = client.get('/api/search/', {'type': 'villages'})
        assert response.status_code == 400
        assert 'villages' in response.json()['detail']

    def test_per_type_endpoint(self, client):
        body = client.get('/api/places/').json()
        assert body['total'] == 2
        assert all(hit['type'] == 'places' for hit in body['results'])

    def test_merged_rows_are_not_searchable(self, client):
        body = client.get('/api/search/', {'q': 'Duplicate'}).json()
        assert not any(hit['slug'] == 'duplicate' for hit in body['results'])

    def test_within_filters_by_ancestor(self, client):
        body = client.get('/api/streets/', {'within': 'krakow'}).json()
        assert body['total'] == 1
        assert body['results'][0]['slug'] == 'florianska'

    def test_bbox_filter(self, client):
        inside = client.get('/api/places/', {'bbox': '0.5,0.5,2.5,2.5'}).json()
        assert [h['slug'] for h in inside['results']] == ['krakow']

    def test_geometry_excluded_from_lists_by_default(self, client):
        hit = client.get('/api/places/').json()['results'][0]
        assert 'geometry' not in hit

    def test_geometry_available_on_request(self, client):
        hit = client.get('/api/places/', {'geometry': 'true'}).json()['results'][0]
        assert hit['geometry']['type'] == 'MultiPolygon'

    def test_detail_includes_geometry(self, client):
        body = client.get('/api/places/krakow/').json()
        assert body['slug'] == 'krakow'
        assert body['geometry']['type'] == 'MultiPolygon'

    def test_detail_404(self, client):
        assert client.get('/api/places/nope/').status_code == 404

    def test_detail_unknown_type_404(self, client):
        assert client.get('/api/villages/krakow/').status_code == 404

    def test_paging(self, client):
        body = client.get('/api/places/', {'page_size': '1'}).json()
        assert len(body['results']) == 1
        assert body['total'] == 2
        assert body['page_size'] == 1

    def test_bad_paging_is_a_400(self, client):
        assert client.get('/api/places/', {'page_size': '0'}).status_code == 400


class TestCrossTypeRanking:
    """
    Scores from different indexes are only comparable when term statistics are
    gathered globally. Without that, a search for a town returns the streets
    named after it and not the town, because the streets index is much larger
    and computes a different IDF for the same term.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'

        Place.objects.create(name='Peel', border=MultiPolygon(square(1, 1)))
        # the same name recurring across many street rows is what skews IDF
        for i in range(40):
            Street.objects.create(
                name='Peel Road %d' % i,
                lines=MultiLineString(LineString((i / 100, 0), (i / 100 + 0.01, 0.01))),
            )
        for name in ('places', 'streets'):
            reindex(name, prefix, opensearch)

    def test_the_town_outranks_the_streets_named_after_it(self, client):
        results = client.get('/api/search/', {'q': 'peel'}).json()['results']
        assert results, 'no results at all'
        assert results[0]['type'] == 'places', \
            'expected the town first, got: {}'.format(
                [(h['name'], h['type']) for h in results[:3]])
        assert results[0]['name'] == 'Peel'

    def test_single_type_search_still_works(self, client):
        """Only one index, so global statistics are unnecessary there."""
        body = client.get('/api/streets/', {'q': 'peel'}).json()
        assert body['total'] == 40


class TestEveryWordCounts:
    """
    "krakow, kazimierz": the district has one word in its name and the other
    in its ancestry, and lost to everything that had just one of them.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django_osm_locations.models import CountrySubarea, PlaceSubarea

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        CountrySubarea.objects.create(name='powiat krakowski', border=MultiPolygon(square(0, 6)),
                                      area=36.0)
        Place.objects.create(name='Kraków', border=MultiPolygon(square(1, 2)), area=4.0)
        Place.objects.create(name='Kazimierz Dolny', border=MultiPolygon(square(7, 1)), area=1.0)
        PlaceSubarea.objects.create(name='Kazimierz', border=MultiPolygon(square(1.5, 0.2)),
                                    area=0.04, place=[['Kraków', 'krakow']])
        for name in ('country-subareas', 'places', 'place-subareas'):
            reindex(name, prefix, opensearch)

    def test_the_district_with_both_words_comes_first(self, client):
        results = client.get('/api/search/', {'q': 'Krakow, Kazimierz'}).json()['results']
        assert [h['name'] for h in results] == ['Kazimierz']

    def test_a_word_nothing_has_still_finds_the_rest(self, client):
        """A typo must not empty the answer: it falls back to any word."""
        results = client.get('/api/search/', {'q': 'Krakow Xqzw'}).json()['results']
        assert 'Kraków' in [h['name'] for h in results]


class TestNumbersTypedBare:
    """
    A number before other words is required whole, and still finds the
    ordinal its street is named with and the house with its letter.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import Address

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name='New York', border=MultiPolygon(square(1, 1)), area=1.0, population=8000000)
        city = [['New York', 'new-york']]
        street = Street.objects.create(
            name='West 34th Street', lines=MultiLineString(LineString((1.1, 1.1), (1.2, 1.2))), place=city)
        for number in ('350', '14', '14bis'):
            Address.objects.create(
                name='West 34th Street {}'.format(number), house_number=number, street_name=street.name,
                center=Point(1.15, 1.15), place=city, street=[[street.name, street.slug]])
        for name in ('places', 'streets', 'addresses'):
            reindex(name, prefix, opensearch)

    def names(self, client, q):
        return [h['name'] for h in client.get('/api/search/', {'q': q}).json()['results']]

    def test_the_ordinal_typed_bare(self, client):
        assert self.names(client, '350 W 34 St, New York')[0] == 'West 34th Street 350'

    def test_the_street_too(self, client):
        assert self.names(client, 'West 34 Street New York')[0] == 'West 34th Street'

    def test_the_house_with_bis_after_the_house(self, client):
        assert self.names(client, '14 West 34th Street, New York')[:2] == [
            'West 34th Street 14', 'West 34th Street 14bis']

    @pytest.mark.parametrize('q', [' ', ','])
    def test_a_blank_query_finds_nothing(self, client, q):
        response = client.get('/api/search/', {'q': q})
        assert response.status_code == 200


class TestLongWords:
    """
    The starts of words are indexed up to twenty letters, and a word typed
    whole and longer was found nowhere: Lindarberg 82 in Hafnarfjörður, asked
    for with its municipality, Hafnarfjarðarkaupstaður.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import Address

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name='Hafnarfjarðarkaupstaður', border=MultiPolygon(square(1, 1)), area=1.0,
                             population=30000)
        town = [['Hafnarfjarðarkaupstaður', 'hafnarfjardarkaupstadur']]
        street = Street.objects.create(
            name='Lindarberg', lines=MultiLineString(LineString((1.1, 1.1), (1.2, 1.2))), place=town)
        for number in (10, 18, 82):
            Address.objects.create(
                name='Lindarberg {}'.format(number), house_number=str(number), street_name=street.name,
                center=Point(1.15, 1.15), place=town, street=[[street.name, street.slug]])
        for name in ('places', 'streets', 'addresses'):
            reindex(name, prefix, opensearch)

    @pytest.mark.parametrize('q', ['Lindarberg 82, Hafnarfjarðarkaupstaður',
                                   'Lindarberg 82 Hafnarfjardarkaupstadur',
                                   'Hafnarfjarðarkaupstaður, Lindarberg 82'])
    def test_the_house_is_found_by_its_towns_whole_name(self, client, q):
        results = client.get('/api/search/', {'q': q}).json()['results']
        assert results[0]['name'] == 'Lindarberg 82', [h['name'] for h in results]

    def test_and_the_town(self, client):
        results = client.get('/api/search/', {'q': 'Hafnarfjarðarkaupstaður'}).json()['results']
        assert results[0]['name'] == 'Hafnarfjarðarkaupstaður'


class TestLettersTypedAsTwo:
    """
    Where a keyboard has no ä or ø, people type ae and oe; the index folds ä
    to a, and "Aeulestrasse 22, Vaduz" was the start of nothing. Asked again
    folded only where nothing has the words as typed: in Dutch oe is a letter
    of its own, and "Groen" folded is the start of Groningen.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import Address

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name='Vaduz', border=MultiPolygon(square(1, 1)), area=1.0, population=5000)
        town = [['Vaduz', 'vaduz']]
        street = Street.objects.create(
            name='Äulestrasse', lines=MultiLineString(LineString((1.1, 1.1), (1.2, 1.2))), place=town)
        for number in (20, 22):
            Address.objects.create(
                name='Äulestrasse {}'.format(number), house_number=str(number), street_name=street.name,
                center=Point(1.15, 1.15), place=town, street=[[street.name, street.slug]])
        Place.objects.create(name='Læsø', border=MultiPolygon(square(3, 3)), area=1.0, population=1800)
        island = [['Læsø', 'laeso']]
        street = Street.objects.create(
            name='Østerbyvej', lines=MultiLineString(LineString((3.1, 3.1), (3.2, 3.2))), place=island)
        for number in (3, 5):
            Address.objects.create(
                name='Østerbyvej {}'.format(number), house_number=str(number), street_name=street.name,
                center=Point(3.15, 3.15), place=island, street=[[street.name, street.slug]])
        # a name that "Laso", the Læsø folded too far, is the start of
        Place.objects.create(name='Lasocin', border=MultiPolygon(square(4, 4)), area=1.0, population=900)
        Place.objects.create(name='Aarhus', border=MultiPolygon(square(6, 6)), area=1.0, population=290000)
        city = [['Aarhus', 'aarhus']]
        street = Street.objects.create(
            name='Åboulevarden', lines=MultiLineString(LineString((6.1, 6.1), (6.2, 6.2))), place=city)
        Address.objects.create(
            name='Åboulevarden 5', house_number='5', street_name=street.name,
            center=Point(6.15, 6.15), place=city, street=[[street.name, street.slug]])
        Place.objects.create(name='Groenlo', border=MultiPolygon(square(5, 5)), area=1.0, population=10000)
        # a word whose oe is its own, and a name its folded typo is the start of
        Place.objects.create(name='Coeur', border=MultiPolygon(square(8, 8)), area=1.0, population=500)
        Place.objects.create(name='Courrières', border=MultiPolygon(square(9, 9)), area=1.0, population=10000)
        Place.objects.create(name='Groningen', border=MultiPolygon(square(7, 7)), area=1.0, population=230000)
        for name in ('places', 'streets', 'addresses'):
            reindex(name, prefix, opensearch)

    @pytest.mark.parametrize('q,first', [
        ('Aeulestrasse 22, Vaduz', 'Äulestrasse 22'),
        ('Aeulestrasse', 'Äulestrasse'),
        # æ is ae in the index too: only the oe is ø
        ('Laesoe', 'Læsø'),
        ('Oesterbyvej 3, Laesoe', 'Østerbyvej 3'),
        # the street's aa folded, the city's as spelt
        ('Aaboulevarden 5, Aarhus', 'Åboulevarden 5'),
    ])
    def test_found_as_the_letter_they_stand_for(self, client, q, first):
        results = client.get('/api/search/', {'q': q}).json()['results']
        assert results and results[0]['name'] == first, [h['name'] for h in results]

    def test_all_forms_asked_at_once(self, client, monkeypatch):
        """One request for the forms, not one after another: an answer after the next keystroke is no use."""
        from django_osm_locations.api import views

        real = views.get_client()
        asked = []

        class Counting:
            def __getattr__(self, name):
                asked.append(name)
                return getattr(real, name)

        monkeypatch.setattr(views, 'get_client', Counting)
        results = client.get('/api/search/', {'q': 'Oesterbyvej 3, Laesoe'}).json()['results']
        assert results[0]['name'] == 'Østerbyvej 3'
        assert asked.count('msearch') == 1

    def test_on_the_next_page_the_same_form(self, client):
        results = client.get('/api/search/', {'q': 'Aeulestrasse', 'page_size': 1, 'page': 2}).json()['results']
        assert [h['name'] for h in results] == ['Äulestrasse 20']

    def test_a_typo_is_left_to_the_typo_stage(self, client):
        """Folded, "Coeurr" is the start of Courrières, and as typed, Coeur mistyped."""
        results = client.get('/api/search/', {'q': 'Coeurr'}).json()['results']
        assert results and results[0]['name'] == 'Coeur', [h['name'] for h in results]

    def test_not_where_the_words_are_found_as_typed(self, client):
        results = client.get('/api/search/', {'q': 'Groen'}).json()['results']
        assert [h['name'] for h in results] == ['Groenlo']


class TestTypos:
    """
    "Warszwa" found nothing, and "Szczecn" the village Szczecno: a misspelt
    name is the start of no name, or of some other.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name='Warszawa', border=MultiPolygon(square(1, 2)), area=4.0,
                             population=1800000)
        Place.objects.create(name='Szczecin', border=MultiPolygon(square(4, 2)), area=4.0,
                             population=400000)
        Place.objects.create(name='Szczecno', border=MultiPolygon(square(7, 1)), area=0.1,
                             population=700)
        Street.objects.create(
            name='Marszałkowska',
            lines=MultiLineString(LineString((1.1, 2.1), (1.2, 2.2))),
            place=[['Warszawa', 'warszawa']],
        )
        for name in ('places', 'streets'):
            reindex(name, prefix, opensearch)

    def names(self, client, q, **params):
        found = client.get('/api/search/', dict(params, q=q)).json()
        return [h['name'] for h in found['results']]

    @pytest.mark.parametrize('q', ['Warszwa', 'Warzsawa', 'Warsawa', 'warszaw'])
    def test_a_misspelt_name_is_found(self, client, q):
        assert self.names(client, q)[0] == 'Warszawa'

    def test_with_another_word_as_typed(self, client):
        assert self.names(client, 'Marszałkowska Warszwa') == ['Marszałkowska']

    def test_a_typo_that_is_the_start_of_another_name_finds_both(self, client):
        assert set(self.names(client, 'Szczecn')) == {'Szczecno', 'Szczecin'}

    def test_a_name_typed_right_is_not_joined_by_its_neighbours(self, client):
        """Szczecno is a village, not Szczecin misspelt."""
        assert self.names(client, 'Szczecno') == ['Szczecno']

    def test_the_total_counts_them(self, client):
        found = client.get('/api/search/', {'q': 'Szczecn'}).json()
        assert found['total'] == 2

    def test_on_every_page(self, client):
        first = self.names(client, 'Szczecn', page_size=1)
        second = self.names(client, 'Szczecn', page_size=1, page=2)
        assert sorted(first + second) == ['Szczecin', 'Szczecno']


class TestWordsANameLeavesOut:
    """
    Osiedle, Aleja, Plac: required while something has them, and not after.
    Never required, "Plac Nowy, Kraków" was the village Nowy Kraków; always
    required, "Osiedle Zgody" missed the street mapped as Zgody.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name='Kraków', border=MultiPolygon(square(1, 2)), area=4.0,
                             population=800000)
        Place.objects.create(name='Nowy Kraków', border=MultiPolygon(square(7, 1)), area=0.1)
        for name, x in (('Plac Nowy', 1.1), ('Zgody', 1.3)):
            Street.objects.create(
                name=name,
                lines=MultiLineString(LineString((x, 2.1), (x + 0.1, 2.2))),
                place=[['Kraków', 'krakow']],
            )
        for name in ('places', 'streets'):
            reindex(name, prefix, opensearch)

    def names(self, client, q):
        return [h['name'] for h in client.get('/api/search/', {'q': q}).json()['results']]

    @pytest.mark.parametrize('q', ['Plac Nowy Kraków', 'pl. Nowy Kraków'])
    def test_what_has_the_word_comes_alone(self, client, q):
        assert self.names(client, q) == ['Plac Nowy']

    @pytest.mark.parametrize('q', ['Osiedle Zgody Kraków', 'os. Zgody Kraków'])
    def test_and_what_leaves_it_out_is_found_when_nothing_has_it(self, client, q):
        assert self.names(client, q) == ['Zgody']


class TestApostrophes:
    """
    Coeur d'Alene, 49,000 people, was not among the first twenty for its own
    name in us-id-2026-12-11. The query was required as "Coeur d 'Alene", the
    city's d'alene had no alene, and only houses outside it whose addr:city
    reads "Coeur d' Alene" -- Camp Lutherhaven in Lyndale Landing -- had every
    word. The fallback to any word, which found the city before, runs only
    when nothing has them all.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import Address

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name="Coeur d'Alene", border=MultiPolygon(square(1, 1)), area=1.0,
                             population=49122)
        Place.objects.create(name='Lyndale Landing', border=MultiPolygon(square(4, 1, 0.1)),
                             area=0.01)
        Place.objects.create(name="O'Fallon", border=MultiPolygon(square(6, 1)), area=1.0,
                             population=91000)
        lyndale = [['Lyndale Landing', 'lyndale-landing']]
        lutherhaven = Street.objects.create(
            name='West Lutherhaven Road', lines=MultiLineString(LineString((4.01, 1.01), (4.05, 1.05))),
            place=lyndale, postal_names=["Coeur d' Alene"])
        Street.objects.create(
            name='O Fallon Avenue', lines=MultiLineString(LineString((6.1, 1.1), (6.2, 1.2))),
            place=[["O'Fallon", 'ofallon']])
        for number in range(3200, 3260, 2):
            Address.objects.create(
                name='West Lutherhaven Road {}'.format(number), house_number=str(number),
                street_name=lutherhaven.name, settlement_name="Coeur d' Alene",
                center=Point(4.02, 1.02), place=lyndale,
                street=[[lutherhaven.name, lutherhaven.slug]])
        for name in ('places', 'streets', 'addresses'):
            reindex(name, prefix, opensearch)

    def first(self, client, q):
        hit = client.get('/api/search/', {'q': q}).json()['results'][0]
        return hit['type'], hit['name']

    @pytest.mark.parametrize('q', ["Coeur d'Alene", "coeur d'alene", 'Coeur d’Alene'])
    def test_the_city_comes_first(self, client, q):
        assert self.first(client, q) == ('places', "Coeur d'Alene")

    @pytest.mark.parametrize('q', ["O'Fallon", 'O’Fallon'])
    def test_and_not_a_street_named_without_it(self, client, q):
        assert self.first(client, q) == ('places', "O'Fallon")

    def test_the_houses_are_still_found_by_their_town_as_they_write_it(self, client):
        results = client.get('/api/search/', {'q': "West Lutherhaven Road 3258, Coeur d' Alene"}).json()
        assert results['results'][0]['name'] == 'West Lutherhaven Road 3258'


class TestPreferAndFields:
    """Two streets of one name, and where the person asking is."""

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        poland, _ = Country.objects.get_or_create(
            iso2='PL', iso3='POL', un=616, defaults={'name': 'Polska', 'slug': 'polska'})
        poland.border = MultiPolygon(square(0, 0, 10))
        poland.save()
        Place.objects.create(name='Kraków', border=MultiPolygon(square(1, 1)), area=4.0,
                             population=800000)
        Place.objects.create(name='Gdańsk', border=MultiPolygon(square(8, 8)), area=4.0,
                             population=480000)
        Place.objects.create(name='Gdańsk Mały', border=MultiPolygon(square(1, 3)), area=0.1,
                             population=90)
        for town, slug, at in (('Kraków', 'krakow', 1.1), ('Gdańsk', 'gdansk', 8.1)):
            Street.objects.create(
                name='Długa',
                lines=MultiLineString(LineString((at, at), (at + 0.1, at + 0.1))),
                place=[[town, slug]],
            )
        for name in ('countries', 'places', 'streets'):
            reindex(name, prefix, opensearch)

    def found(self, client, **params):
        return client.get('/api/search/', params).json()['results']

    @pytest.mark.parametrize('at,town', [('1.15,1.15', 'Kraków'), ('8.15,8.15', 'Gdańsk')])
    def test_the_nearer_of_two_streets_comes_first(self, client, at, town):
        streets = self.found(client, q='Długa', type='streets', prefer=at)
        assert [s['path'][-2] for s in streets] == [town] + [t for t in ('Kraków', 'Gdańsk') if t != town]

    def test_the_far_one_is_still_found(self, client):
        assert len(self.found(client, q='Długa', type='streets', prefer='1.15,1.15')) == 2

    def test_a_city_typed_far_from_it_is_still_the_city(self, client):
        """Asked from beside Gdańsk Mały, Gdańsk is the city of 480,000."""
        assert self.found(client, q='Gdańsk', prefer='1.2,3.2')[0]['name'] == 'Gdańsk'

    def test_a_mistake_in_it_is_a_400(self, client):
        assert client.get('/api/search/', {'q': 'Długa', 'prefer': 'here'}).status_code == 400

    def test_suggest_fields(self, client):
        street = self.found(client, q='Długa Kraków', type='streets', fields='suggest')[0]
        assert list(street) == ['type', 'slug', 'name', 'path', 'country', 'center', 'bbox', 'score']
        assert street['path'][-2:] == ['Kraków', 'Długa']
        whole = self.found(client, q='Długa Kraków', type='streets')[0]
        assert all(street[name] == whole[name] for name in ('type', 'slug', 'name', 'path', 'center'))

    def test_fields_named(self, client):
        whole = self.found(client, q='Długa Kraków', type='streets')[0]
        assert self.found(client, q='Długa Kraków', type='streets', fields='name,slug') == [
            {'name': 'Długa', 'slug': whole['slug']}]

    def test_a_typo_is_found_with_fewer_fields_as_with_all(self, client):
        assert [h['name'] for h in self.found(client, q='Gdansk Maly', fields='name')] == \
               [h['name'] for h in self.found(client, q='Gdansk Maly')]


class TestTheSizeOfThePlaceItIsIn:
    """
    "Marszałkowska" was Warszawa's 13th, behind twelve of the name that
    scored the same, and "Nowa Huta" the district of Kraków 9th, behind
    villages: a street and a district rank by their place's people.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django_osm_locations.models import PlaceSubarea

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        towns = [('Zawiercie', 49000, 1), ('Warszawa', 1863845, 3), ('Pcim', None, 5), ('Kraków', 800000, 7)]
        for town, people, at in towns:
            place = Place.objects.create(name=town, border=MultiPolygon(square(at, at)), area=4.0,
                                         population=people)
            Street.objects.create(
                name='Marszałkowska',
                lines=MultiLineString(LineString((at + 0.1, at + 0.1), (at + 0.2, at + 0.2))),
                place=[[town, place.slug]],
            )
        Place.objects.create(name='Nowa Huta', border=MultiPolygon(square(5, 1)), area=0.5,
                             population=300)
        PlaceSubarea.objects.create(name='Nowa Huta', border=MultiPolygon(square(7.2, 7.2, 0.5)),
                                    area=0.25, place=[['Kraków', 'krakow']])
        for name in ('places', 'place-subareas', 'streets'):
            reindex(name, prefix, opensearch)

    def found(self, client, **params):
        return client.get('/api/search/', params).json()['results']

    def test_the_street_of_the_largest_town_comes_first(self, client):
        streets = self.found(client, q='Marszałkowska', type='streets')
        assert [s['path'][-2] for s in streets] == ['Warszawa', 'Kraków', 'Zawiercie', 'Pcim']

    def test_it_is_in_the_document(self, client):
        streets = self.found(client, q='Marszałkowska Warszawa', type='streets')
        assert streets[0]['place_population'] == 1863845

    def test_the_district_of_a_city_before_the_village_of_its_name(self, client):
        found = self.found(client, q='Nowa Huta')
        assert (found[0]['type'], found[0]['path'][-2:]) == ('place-subareas', ['Kraków', 'Nowa Huta'])
        assert found[1]['type'] == 'places'


class TestNamesWrittenTwoWays:
    """
    St. Pauli and Sankt Pauli, Schwarzenbach a.d.Saale and an der Saale,
    München and the Monachium only its point is tagged with: one place each,
    found however it is typed.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name='St. Pauli', border=MultiPolygon(square(1, 2)), area=1.0, population=22000)
        Place.objects.create(name='Sankt Peter-Ording', border=MultiPolygon(square(3, 2)), area=1.0,
                             population=4000)
        Place.objects.create(name='Schwarzenbach a.d.Saale', border=MultiPolygon(square(5, 2)), area=1.0,
                             population=7000, names={'und': 'Schwarzenbach an der Saale'})
        Place.objects.create(name='Schwarzenbach am Wald', border=MultiPolygon(square(7, 2)), area=1.0,
                             population=4500)
        Place.objects.create(name='München', border=MultiPolygon(square(1, 5)), area=4.0, population=1500000,
                             names={'en': 'Munich', 'pl': 'Monachium'})
        Street.objects.create(name='Sankt-Pauli-Straße', lines=MultiLineString(LineString((3.1, 2.1), (3.2, 2.2))),
                              place=[['Sankt Peter-Ording', 'sankt-peter-ording']])
        for name in ('places', 'streets'):
            reindex(name, prefix, opensearch)

    def first(self, client, q):
        found = client.get('/api/search/', {'q': q}).json()['results']
        return found[0]['name'] if found else None

    @pytest.mark.parametrize('q', ['St. Pauli', 'St Pauli', 'Sankt Pauli', 'sankt pauli'])
    def test_a_saint_abbreviated_in_the_data(self, client, q):
        assert self.first(client, q) == 'St. Pauli'

    @pytest.mark.parametrize('q', ['Sankt Peter-Ording', 'St. Peter-Ording', 'St Peter Ording'])
    def test_a_saint_written_out_in_the_data(self, client, q):
        assert self.first(client, q) == 'Sankt Peter-Ording'

    @pytest.mark.parametrize('q', [
        'Schwarzenbach a.d.Saale', 'Schwarzenbach a.d. Saale', 'Schwarzenbach an der Saale',
        'Schwarzenbach Saale', 'schwarzenbach saale',
    ])
    def test_where_a_town_lies_abbreviated_or_not(self, client, q):
        assert self.first(client, q) == 'Schwarzenbach a.d.Saale'

    def test_the_translation_only_the_point_had(self, client):
        assert self.first(client, 'Monachium') == 'München'


class TestADistrictInADistrictOfItsName:
    """
    "Düsseldorf, Holthausen" was Mülheim's Holthausen, a point inside
    Menden-Holthausen: its ancestry had both words, Düsseldorf in
    Regierungsbezirk Düsseldorf above both cities, and it was sized by its
    city while Düsseldorf's was sized by its own people. Düsseldorf's comes
    first.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import PlaceSubarea

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        region = [['Regierungsbezirk Düsseldorf', 'regierungsbezirk-dusseldorf']]
        Place.objects.create(name='Düsseldorf', border=MultiPolygon(square(1, 1)), area=4.0, population=620000,
                             countrysubarea=region)
        Place.objects.create(name='Mülheim an der Ruhr', border=MultiPolygon(square(5, 1)), area=4.0,
                             population=170000, countrysubarea=region)
        # with people of its own, as in OSM: fewer than Mülheim's, which the point took
        PlaceSubarea.objects.create(name='Holthausen', border=MultiPolygon(square(1.2, 1.2, 0.5)), area=0.25,
                                    population=12000, countrysubarea=region, place=[['Düsseldorf', 'dusseldorf']],
                                    placesubarea=[['Stadtbezirk 9', 'stadtbezirk-9']])
        PlaceSubarea.objects.create(name='Menden-Holthausen', border=MultiPolygon(square(5.2, 1.2, 0.5)),
                                    area=0.25, countrysubarea=region,
                                    place=[['Mülheim an der Ruhr', 'mulheim-an-der-ruhr']],
                                    placesubarea=[['Rechtsruhr-Süd', 'rechtsruhr-sud']])
        PlaceSubarea.objects.create(name='Holthausen', center=Point(5.3, 1.3), area=0, countrysubarea=region,
                                    place=[['Mülheim an der Ruhr', 'mulheim-an-der-ruhr']],
                                    placesubarea=[['Rechtsruhr-Süd', 'rechtsruhr-sud'],
                                                  ['Menden-Holthausen', 'menden-holthausen']])
        for name in ('places', 'place-subareas'):
            reindex(name, prefix, opensearch)

    def paths(self, client, q):
        return [f['path'][1:] for f in client.get('/api/search/', {'q': q}).json()['results']]

    @pytest.mark.parametrize('q', ['Düsseldorf, Holthausen', 'Holthausen Düsseldorf'])
    def test_the_citys_own_first(self, client, q):
        assert self.paths(client, q)[0] == ['Düsseldorf', 'Stadtbezirk 9', 'Holthausen']

    def test_the_other_still_found_by_its_districts(self, client):
        assert self.paths(client, 'Menden Holthausen')[0][-2:] == ['Menden-Holthausen', 'Holthausen']


class TestADistrictNamedAfterItsParts:
    """
    Portugal merged its parishes in 2013 and named each after the ones merged
    -- "Aldoar, Foz do Douro e Nevogilde" -- and Toulouse names its quarters
    after their parts. The parts are districts too, inside the whole one, and
    with the whole name typed one of them came first: its own name was a run
    of the words typed, the whole one's was not -- longer than six words, or
    written with its commas. Typed whole, the whole one comes first; a part
    typed is the part.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django.contrib.gis.geos import Point

        from django_osm_locations.models import PlaceSubarea

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        for city, x, whole, parts in [
                ('Porto', 1, 'Aldoar, Foz do Douro e Nevogilde', ['Aldoar', 'Foz do Douro', 'Nevogilde']),
                ('Coimbra', 5, 'São Martinho do Bispo e Ribeira de Frades',
                 ['São Martinho do Bispo', 'Ribeira de Frades']),
                ('Toulouse', 9, 'Rangueil / Sauzelong / Jules-Julien / Pech-David / Pouvourville',
                 ['Rangueil', 'Sauzelong', 'Jules-Julien', 'Pech-David', 'Pouvourville'])]:
            place = [[city, slugify(city)]]
            Place.objects.create(name=city, border=MultiPolygon(square(x, 1)), area=4.0, population=230000)
            PlaceSubarea.objects.create(name=whole, border=MultiPolygon(square(x + 0.2, 1.2, 0.5)), area=0.25,
                                        place=place)
            for i, part in enumerate(parts):
                PlaceSubarea.objects.create(name=part, center=Point(x + 0.25 + i * 0.05, 1.25), area=0,
                                            place=place, placesubarea=[[whole, slugify(whole)]])
        for name in ('places', 'place-subareas'):
            reindex(name, prefix, opensearch)

    def names(self, client, q):
        return [f['name'] for f in client.get('/api/search/', {'q': q}).json()['results']]

    @pytest.mark.parametrize('q, whole', [
        ('Porto, Aldoar, Foz do Douro e Nevogilde', 'Aldoar, Foz do Douro e Nevogilde'),
        ('Aldoar, Foz do Douro e Nevogilde Porto', 'Aldoar, Foz do Douro e Nevogilde'),
        ('Coimbra, São Martinho do Bispo e Ribeira de Frades', 'São Martinho do Bispo e Ribeira de Frades'),
        ('Sao Martinho do Bispo e Ribeira de Frades Coimbra', 'São Martinho do Bispo e Ribeira de Frades'),
        ('Toulouse, Rangueil / Sauzelong / Jules-Julien / Pech-David / Pouvourville',
         'Rangueil / Sauzelong / Jules-Julien / Pech-David / Pouvourville'),
    ])
    def test_the_whole_name_typed_is_the_whole_one(self, client, q, whole):
        assert self.names(client, q)[0] == whole

    @pytest.mark.parametrize('q, part', [
        ('Porto, Foz do Douro', 'Foz do Douro'),
        ('Foz do Douro Porto', 'Foz do Douro'),
        ('Coimbra, Ribeira de Frades', 'Ribeira de Frades'),
        ('Toulouse, Sauzelong', 'Sauzelong'),
    ])
    def test_a_part_typed_is_the_part(self, client, q, part):
        assert self.names(client, q)[0] == part



class TestThePostTownItsHousesName:
    """
    Lehigh Avenue is in Lackawanna and its houses say Buffalo, as America
    addresses by post office: found by either, shown where it is, and after
    the streets of its name that are in Buffalo.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        Place.objects.create(name='Buffalo', border=MultiPolygon(square(1, 1, 2)), area=100.0,
                             population=278000)
        Place.objects.create(name='Lackawanna', border=MultiPolygon(square(1, 4)), area=17.0,
                             population=19900)
        Place.objects.create(name='Cheektowaga', border=MultiPolygon(square(4, 1)), area=76.0,
                             population=89000)
        for name, place, at, postal in (
                ('Lehigh Avenue', 'Lackawanna', (1.1, 4.1), ['Buffalo']),
                ('Elm Street', 'Buffalo', (1.5, 1.5), ['Buffalo']),
                ('Elm Street', 'Cheektowaga', (4.1, 1.1), ['Buffalo']),
                ('Union Road', 'Cheektowaga', (4.5, 1.5), ['Cheektowaga'])):
            x, y = at
            Street.objects.create(name=name, lines=MultiLineString(LineString((x, y), (x + 0.1, y + 0.1))),
                                  place=[[place, slugify(place)]], postal_names=postal)
        for name in ('places', 'streets'):
            reindex(name, prefix, opensearch)

    def streets(self, client, q):
        found = client.get('/api/search/', {'q': q, 'type': 'streets'}).json()['results']
        return [(f['name'], f['path'][-2]) for f in found]

    def test_found_by_the_town_its_houses_name(self, client):
        assert self.streets(client, 'Lehigh Avenue Buffalo') == [('Lehigh Avenue', 'Lackawanna')]

    def test_and_by_the_place_it_is_in(self, client):
        assert self.streets(client, 'Lehigh Avenue Lackawanna') == [('Lehigh Avenue', 'Lackawanna')]

    def test_the_street_in_the_town_comes_first(self, client):
        assert self.streets(client, 'Elm Street Buffalo') == [('Elm Street', 'Buffalo'),
                                                              ('Elm Street', 'Cheektowaga')]

    def test_misspelt_as_well(self, client):
        assert self.streets(client, 'Lehigh Avenue Bufalo')[:1] == [('Lehigh Avenue', 'Lackawanna')]


class TestAPlaceTypedWholeWinsATie:
    """
    Divisions rank above places so that a region's name reaches the region.
    Where the whole name of both was typed, the place is what is searched for:
    "Santa Fe" was Santa Fe County, which two of its translations call Santa
    Fe, before the city of 90,000.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        from django_osm_locations.models import CountrySubarea

        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        CountrySubarea.objects.create(name='Santa Fe County', border=MultiPolygon(square(1, 1, 3)),
                                      area=4942.0, population=154823,
                                      names={'hak': 'Santa Fe', 'cdo': 'Santa Fe'})
        Place.objects.create(name='Santa Fe', border=MultiPolygon(square(2, 2)), area=134.5,
                             population=90551)
        CountrySubarea.objects.create(name='Kent', border=MultiPolygon(square(5, 1, 3)), area=3736.0,
                                      population=1576000)
        Place.objects.create(name='Kent', border=MultiPolygon(square(6, 2, 0.1)), area=0.5, population=200)
        CountrySubarea.objects.create(name='Northern Ireland', border=MultiPolygon(square(1, 5, 3)),
                                      area=14130.0, population=1903000)
        Place.objects.create(name='Belfast', border=MultiPolygon(square(2, 6)), area=115.0,
                             population=345000, countrysubarea=[['Northern Ireland', 'northern-ireland']])
        for name in ('country-subareas', 'places'):
            reindex(name, prefix, opensearch)

    def first(self, client, q):
        found = client.get('/api/search/', {'q': q}).json()['results']
        return (found[0]['type'], found[0]['name']) if found else None

    def test_the_city_before_the_county_named_so_in_translation(self, client):
        assert self.first(client, 'Santa Fe') == ('places', 'Santa Fe')

    def test_the_county_still_when_its_name_is_typed(self, client):
        assert self.first(client, 'Santa Fe County') == ('country-subareas', 'Santa Fe County')

    def test_a_region_before_a_hamlet_of_its_name(self, client):
        assert self.first(client, 'Kent') == ('country-subareas', 'Kent')

    def test_a_region_before_a_town_in_it(self, client):
        assert self.first(client, 'Ireland') == ('country-subareas', 'Northern Ireland')


class TestTheWordForAStreet:
    """
    Zadar has an Ulica Stjepana Radića and Sukošan next to it a Stjepana
    Radića. "ulica" was skipped from the query, so Sukošan's was the whole
    name typed, and Zadar's, named with the word, was not.
    """

    @pytest.fixture(autouse=True)
    def indexed(self, prefix, opensearch, settings, db):
        settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
        settings.ROOT_URL = 'testserver'
        county = [['Zadarska županija', 'zadarska-zupanija']]
        for town, people, street, at in [('Zadar', 67309, 'Ulica Stjepana Radića', 1),
                                         ('Sukošan', 2808, 'Stjepana Radića', 3)]:
            place = Place.objects.create(name=town, border=MultiPolygon(square(at, at)), area=4.0,
                                         population=people, countrysubarea=county)
            Street.objects.create(
                name=street,
                lines=MultiLineString(LineString((at + 0.1, at + 0.1), (at + 0.2, at + 0.2))),
                place=[[town, place.slug]], countrysubarea=county,
            )
        for name in ('places', 'streets'):
            reindex(name, prefix, opensearch)

    def found(self, client, q, **headers):
        response = client.get('/api/search/', {'q': q, 'type': 'streets', **headers.pop('params', {})},
                              **headers)
        return [hit['path'][-2] for hit in response.json()['results']]

    def test_the_street_of_the_town_typed(self, client):
        assert self.found(client, 'Ulica Stjepana Radića, Zadar')[0] == 'Zadar'

    def test_asked_in_croatian(self, client):
        found = self.found(client, 'Ulica Stjepana Radića, Zadar', HTTP_ACCEPT_LANGUAGE='hr-HR,hr;q=0.9')
        assert found == ['Zadar', 'Sukošan']

    def test_asked_in_a_language_without_the_word(self, client):
        """Not skipped, the word is required, and only Zadar's has it."""
        found = self.found(client, 'Ulica Stjepana Radića, Zadar', HTTP_ACCEPT_LANGUAGE='en-GB,en;q=0.9')
        assert found == ['Zadar']

    def test_lang_before_the_header(self, client):
        found = self.found(client, 'Ulica Stjepana Radića, Zadar', params={'lang': 'en'},
                           HTTP_ACCEPT_LANGUAGE='hr')
        assert found == ['Zadar']

    def test_written_short_it_is_skipped_in_any_language(self, client):
        found = self.found(client, 'ul. Stjepana Radića', HTTP_ACCEPT_LANGUAGE='en')
        assert sorted(found) == ['Sukošan', 'Zadar']

    def test_the_answer_varies_by_the_header(self, client):
        response = client.get('/api/search/', {'q': 'Stjepana Radića'})
        assert 'Accept-Language' in response['Vary']
