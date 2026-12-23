"""
/api/reverse/ over a small piece of Poland: PostGIS -> reindex -> alias -> HTTP.

A village, Testowo, inside a town's border; a street, Długa, with two houses
on it; Kolonia, a hamlet drawn as a point; and the country around them. A
point is asked about at a house, between two, by the street, in the village
away from both, in the fields, and out of the country.

Needs the OpenSearch container from docker-compose.test.yml, so it is opt-in:

    docker compose -f docker-compose.test.yml up -d
    pytest -m search
"""
import math
import uuid

import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point
from django.db import transaction

from django_osm_locations.api.queries import SUGGEST_FIELDS
from django_osm_locations.api.reverse import EARTH_RADIUS_M
from django_osm_locations.management.commands.importers.base import BaseImporter
from django_osm_locations.models import Address, Country, CountrySubarea, Place, Street
from django_osm_locations.search.indexer import Reindexer
from django_osm_locations.search.indexes import INDEXES

from .conftest import square

pytestmark = [pytest.mark.search, pytest.mark.django_db]

pytest.importorskip('opensearchpy', reason='needs opensearch-py')

POLSKA = ['Polska', 'polska']
TESTOWO = ['Testowo', 'testowo']
IN_TESTOWO = {'country': [POLSKA], 'place': [TESTOWO]}

#: Metres in a degree of latitude, and in one of longitude at 50°N.
NORTH = math.radians(1) * EARTH_RADIUS_M
EAST = NORTH * math.cos(math.radians(50))

#: Długa runs east along 50.005, from 19.005 to 19.010; its houses stand
#: 0.0001° north of it.
DLUGA_1 = (19.0060, 50.0051)
DLUGA_3 = (19.0070, 50.0051)
KOLONIA = (19.10, 50.10)
#: A hamlet drawn as a point in Duże Miasto, 0.002° west of Testowo's border
ZAGRODA = (18.998, 50.005)
#: A hamlet drawn as a point in Testowo, by its north-west corner, 1.1 km and
#: more from every point the other tests ask in it
PRZYSIOLEK = (19.001, 50.019)
#: A county with no country document around it, as a state of the United
#: States is packed, and a hamlet in it
HRABSTWO = ['Hrabstwo', 'hrabstwo']
PUSTKOWIE = (30.6, 40.5)
#: A road on Taveuni, Fiji, east of the 180th meridian
DROGA_LON = -179.9998


@pytest.fixture(scope='module')
def opensearch():
    from django_osm_locations.search.client import get_client

    client = get_client()
    try:
        client.info()
    except Exception as exc:  # pragma: no cover - depends on the environment
        pytest.skip('OpenSearch is not reachable: {}'.format(exc))
    return client


def build():
    poland = Country.objects.get(iso2='PL')
    poland.border = MultiPolygon(square(14.0, 49.0, 10.0))
    poland.save()

    # a town whose border holds the village's: the village is the smaller
    Place.objects.create(name='Duże Miasto', slug='duze-miasto', border=MultiPolygon(square(18.95, 49.95, 0.1)),
                         area=80.0, population=20000, country=[POLSKA])
    Place.objects.create(name='Testowo', slug='testowo', border=MultiPolygon(square(19.0, 50.0, 0.02)),
                         area=3.0, population=900, names={'en': 'Testville'}, country=[POLSKA])
    Place.objects.create(name='Kolonia', slug='kolonia', center=Point(*KOLONIA), country=[POLSKA])
    Place.objects.create(name='Zagroda', slug='zagroda', center=Point(*ZAGRODA), country=[POLSKA])
    Place.objects.create(name='Przysiółek', slug='przysiolek', center=Point(*PRZYSIOLEK), country=[POLSKA])

    dluga = Street.objects.create(name='Długa', slug='dluga-testowo',
                                  lines=MultiLineString(LineString((19.005, 50.005), (19.010, 50.005))),
                                  length=358.0, **IN_TESTOWO)
    for number, (lon, lat) in [('1', DLUGA_1), ('3', DLUGA_3)]:
        Address.objects.create(
            name='Długa {}'.format(number), house_number=number,
            house_number_sort=BaseImporter._house_number_sort_key(number),
            street_name='Długa', settlement_name='Testowo', center=Point(lon, lat),
            street=[[dluga.name, dluga.slug]], **IN_TESTOWO)

    CountrySubarea.objects.create(name=HRABSTWO[0], slug=HRABSTWO[1], border=MultiPolygon(square(30.0, 40.0, 1.0)),
                                  admin_level=6, area=9400.0)
    Place.objects.create(name='Pustkowie', slug='pustkowie', center=Point(*PUSTKOWIE),
                         countrysubarea=[HRABSTWO])
    CountrySubarea.objects.create(name='Taveuni', slug='taveuni', border=MultiPolygon(square(-180.0, -17.0, 0.5)),
                                  admin_level=6, area=400.0)
    Street.objects.create(name='Droga', slug='droga-taveuni', length=222.0,
                          lines=MultiLineString(LineString((DROGA_LON, -16.801), (DROGA_LON, -16.799))))


@pytest.fixture(scope='module')
def prefix(opensearch, django_db_setup, django_db_blocker):
    """Indexed once for the module, the rows rolled back: the API reads only the index."""
    value = 'test-reverse-{}'.format(uuid.uuid4().hex[:8])
    with django_db_blocker.unblock():
        with transaction.atomic():
            build()
            for name in INDEXES:
                reindexer = Reindexer(INDEXES[name], client=opensearch, prefix=value)
                reindexer.create()
                reindexer.populate()
                reindexer.promote()
            transaction.set_rollback(True)
    yield value
    opensearch.indices.delete(index='{}-*'.format(value), ignore_unavailable=True)


@pytest.fixture(autouse=True)
def api(prefix, settings):
    settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
    settings.ROOT_URL = 'testserver'


def reverse(client, lon, lat, **params):
    response = client.get('/api/reverse/', dict(params, point='{},{}'.format(lon, lat)))
    assert response.status_code == 200, response.content
    return response.json()


def at(client, lon, lat, **params):
    found = reverse(client, lon, lat, **params)
    assert found['total'] == 1, found
    return found['results'][0]


class TestAHouse:
    def test_at_the_house(self, client):
        # 0.00005° north of Długa 1
        result = at(client, DLUGA_1[0], DLUGA_1[1] + 0.00005)
        assert (result['type'], result['name']) == ('addresses', 'Długa 1')
        assert result['distance_m'] == pytest.approx(0.00005 * NORTH, abs=0.1)
        assert result['accuracy_m'] == result['distance_m']

    def test_the_nearer_of_two(self, client):
        # 43 m from Długa 1, 29 m from Długa 3
        result = at(client, 19.0066, 50.0051)
        assert result['name'] == 'Długa 3'
        assert result['distance_m'] == pytest.approx(0.0004 * EAST, abs=0.1)

    def test_as_search_answers_it(self, client):
        result = at(client, *DLUGA_1)
        assert result['slug'] and result['center'] == {'lon': DLUGA_1[0], 'lat': DLUGA_1[1]}
        assert result['path'] == ['Polska', 'Testowo', 'Długa', 'Długa 1']
        assert result['house_number'] == '1'
        assert 'score' not in result and 'id' not in result
        assert result['distance_m'] == 0.0

    def test_within_a_radius_in_kilometres(self, client):
        assert at(client, DLUGA_1[0], DLUGA_1[1] + 0.00005, radius='0.01km')['name'] == 'Długa 1'


class TestAStreet:
    #: 60 m south of Długa's eastern end, 179 m and more from its houses
    POINT = (19.0095, 50.005 - 60 / NORTH)

    def test_no_house_near_the_street(self, client):
        result = at(client, *self.POINT)
        assert (result['type'], result['name']) == ('streets', 'Długa')
        assert result['distance_m'] == pytest.approx(60.0, abs=0.1)
        assert result['accuracy_m'] == 'Unknown'

    def test_without_its_line_unless_asked(self, client):
        assert 'geometry' not in at(client, *self.POINT)
        assert at(client, *self.POINT, geometry='true')['geometry']['type'] == 'MultiLineString'

    def test_a_page_at_a_time(self, client, monkeypatch):
        # a page of one: the street is on the first, and the second is asked
        # after it, by its distance, slug and id
        from django_osm_locations.api import reverse as module
        monkeypatch.setattr(module, 'STREETS_READ', 1)
        result = at(client, *self.POINT)
        assert (result['type'], result['name']) == ('streets', 'Długa')

    def test_beyond_the_radius_the_place(self, client):
        result = at(client, *self.POINT, radius='50m')
        assert (result['type'], result['name']) == ('places', 'Testowo')


class TestAPlace:
    def test_the_smallest_that_holds_the_point(self, client):
        # in Testowo, and in Duże Miasto around it, 1 km from Długa
        result = at(client, 19.015, 50.015)
        assert (result['type'], result['name']) == ('places', 'Testowo')
        assert result['distance_m'] == 0.0
        assert result['accuracy_m'] == 'Unknown'

    def test_a_hamlet_within_a_kilometre_in_that_border(self, client):
        # in Duże Miasto only, 0.008° west of Zagroda
        result = at(client, ZAGRODA[0] - 0.008, ZAGRODA[1])
        assert (result['type'], result['name']) == ('places', 'Zagroda')
        assert result['distance_m'] == pytest.approx(0.008 * EAST, rel=1e-3)
        assert result['accuracy_m'] == 'Unknown'

    def test_a_hamlet_outside_that_border_does_not_count(self, client):
        # in Testowo, 214 m from Zagroda across its border
        result = at(client, 19.001, ZAGRODA[1])
        assert (result['type'], result['name'], result['distance_m']) == ('places', 'Testowo', 0.0)

    def test_a_hamlet_of_the_place_next_door_does_not_count(self, client):
        # in Duże Miasto only, 0.0006° west of Testowo and 115 m from its
        # hamlet; Zagroda is 1.5 km off
        result = at(client, 18.9994, PRZYSIOLEK[1])
        assert (result['type'], result['name'], result['distance_m']) == ('places', 'Duże Miasto', 0.0)

    def test_in_its_language(self, client):
        assert at(client, 19.015, 50.015, lang='en')['name'] == 'Testville'

    def test_no_border_holds_it_the_nearest(self, client):
        # in the fields, 0.01° west of Kolonia
        result = at(client, KOLONIA[0] - 0.01, KOLONIA[1])
        assert (result['type'], result['name']) == ('places', 'Kolonia')
        assert result['distance_m'] == pytest.approx(0.01 * NORTH * math.cos(math.radians(KOLONIA[1])), abs=0.1)
        assert result['accuracy_m'] == 'Unknown'

    def test_a_town_by_its_border_before_a_hamlet_by_its_point(self, client):
        # 0.01° east of Duże Miasto's border, 4 km from its centre and 11 km
        # from Kolonia
        result = at(client, 19.06, 50.0)
        assert (result['type'], result['name']) == ('places', 'Duże Miasto')
        assert result['distance_m'] == pytest.approx(0.01 * EAST, abs=0.1)
        assert 'geometry' not in result

    def test_on_land_of_a_county_with_no_country(self, client):
        result = at(client, 30.5, 40.5)
        assert result['name'] == 'Pustkowie'
        assert result['distance_m'] == pytest.approx(0.1 * NORTH * math.cos(math.radians(40.5)), abs=0.5)

    def test_out_of_the_country_nothing(self, client):
        assert reverse(client, 5.0, 40.0) == {'total': 0, 'results': []}


class TestThe180thMeridian:
    def test_a_road_across_it(self, client):
        # 0.0007° west of Droga, across the meridian
        result = at(client, 179.9995, -16.8)
        assert (result['type'], result['name']) == ('streets', 'Droga')
        assert result['distance_m'] == pytest.approx(0.0007 * NORTH * math.cos(math.radians(16.8)), abs=0.1)


class TestFields:
    def test_a_suggestion_and_how_far(self, client):
        result = at(client, *DLUGA_1, fields='suggest')
        # without a score: the answer is sorted by distance, not scored
        assert list(result) == [name for name in SUGGEST_FIELDS if name != 'score'] + ['distance_m', 'accuracy_m']
        assert result['path'] == ['Polska', 'Testowo', 'Długa', 'Długa 1']
        assert result['country'] == 'polska'

    def test_a_list(self, client):
        result = at(client, *DLUGA_1, fields='name,slug')
        assert list(result) == ['name', 'slug', 'distance_m', 'accuracy_m']


class TestMistakes:
    @pytest.mark.parametrize('params', [
        {}, {'point': '19.0'}, {'point': 'a,b'}, {'point': '50.0,95.0'},
        {'point': '19.006,50.005', 'radius': '2km'}, {'point': '19.006,50.005', 'radius': 'far'},
    ])
    def test_said(self, client, params):
        response = client.get('/api/reverse/', params)
        assert response.status_code == 400
        assert response.json()['detail']
