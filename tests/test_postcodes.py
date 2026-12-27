"""
A postcode typed alone, and the streets, places and districts that carry it.

Only an address carried a postcode, and a query was looked for in names: "31-019"
typed alone found nothing, or whatever had a word like it. Now a street, a
place and a district carry the postcodes of their houses, a postcode alone is
asked for as one, and ``?postcode=`` filters by it.
"""
import json

import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point, Polygon
from django.db import connection
from rest_framework.test import APIRequestFactory

from django_osm_locations.api.queries import (
    POSTCODE_TIES, POSTCODE_WEIGHT, apply_scoring, build_body, parse_postcode, postcode_alone,
    postcode_forms,
)
from django_osm_locations.api.views import SearchView
from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
    Command as Denorm,
)
from django_osm_locations.models import Address, Country, Place, PlaceSubarea, Street
from django_osm_locations.search.indexes import INDEXES
from django_osm_locations.utils.recalc_scope import RecalcScope


class TestAPostcodeAlone:
    @pytest.mark.parametrize('q', [
        '31-019', ' 31-019 ', '31-019,', 'PL-31-019', '31019', '10115', 'D-10115', '8001', 'L-2614',
        'SW1A 1AA', 'sw1a 1aa', 'D02 X285', '1012 LG', '1012LG', '111 51',
    ])
    def test_is_read_as_one(self, q):
        assert postcode_alone(q) == [' '.join(q.replace(',', ' ').split())]

    @pytest.mark.parametrize('q', [
        None, '', 'Kraków', 'Floriańska 14', '31-019 Kraków', 'ul. 31-019', 'Floriańska, 31-019',
        '14', '120', '12345 Main Street', '3 Maja',
    ])
    def test_and_nothing_else_is(self, q):
        """Three digits are Iceland's postcodes, and a street's house numbers asked within it."""
        assert postcode_alone(q) == []

    def test_five_digits_are_polands_typed_without_the_dash(self):
        assert '31-019' in postcode_forms(['31019'])

    def test_and_swedens_still(self):
        assert '310 19' in postcode_forms(['31019'])


def clauses(body):
    """Every clause of the body, at any depth, as JSON text: for what is in it."""
    return json.dumps(body, ensure_ascii=False)


class TestTheBody:
    def test_asks_for_what_carries_it(self):
        body, _, _ = build_body({'q': '31-019'}, by_postcode=True)
        must = body['query']['function_score']['query']['bool']['must']
        should = must[0]['constant_score']['filter']['bool']['should']
        assert {'terms': {'postcode': ['31-019']}} in should
        assert {'terms': {'postcodes': ['31-019']}} in should

    def test_and_not_for_it_in_names(self):
        body, _, _ = build_body({'q': '31-019'}, by_postcode=True)
        assert 'multi_match' not in clauses(body)

    def test_and_not_as_a_house_number(self):
        """Read as a name, 31-019 was house 31-019, and every street was worth half for it."""
        functions = build_body({'q': '31-019'}, by_postcode=True)[0]['query']['function_score']['functions']
        assert 'house_number' not in clauses(functions)
        assert 'name.exact' not in clauses(functions)

    def test_what_it_is_and_how_big_rank_it(self):
        functions = build_body({'q': '31-019'}, by_postcode=True)[0]['query']['function_score']['functions']
        assert {'filter': {'term': {'type': 'places'}}, 'weight': 4.0} in functions
        assert any('field_value_factor' in function for function in functions)

    def test_the_houses_of_a_street_together_in_walking_order(self):
        body, _, _ = build_body({'q': '31-019'}, by_postcode=True)
        assert body['sort'] == ['_score'] + POSTCODE_TIES

    def test_an_order_asked_for_is_kept(self):
        body, _, _ = build_body({'q': '31-019', 'order': 'name'}, by_postcode=True)
        assert body['sort'] == [{'name.keyword': {'order': 'asc', 'unmapped_type': 'keyword'}}]

    def test_the_filters_still_apply(self):
        body, _, _ = build_body({'q': '31-019', 'within': 'krakow'}, by_postcode=True)
        assert 'krakow' in clauses(body['query']['function_score']['query']['bool']['filter'])

    def test_without_it_a_name_is_as_before(self):
        body, _, _ = build_body({'q': '31-019'})
        assert 'multi_match' in clauses(body)
        assert 'constant_score' not in clauses(body)


class TestTheFilter:
    def test_any_of_them(self):
        clause = parse_postcode('31-019, 31-006')
        should = clause['bool']['should']
        assert {'terms': {'postcode': ['31-006', '31-019']}} in should
        assert {'terms': {'postcodes': ['31-006', '31-019']}} in should
        assert clause['bool']['minimum_should_match'] == 1

    @pytest.mark.parametrize('value', [None, '', ' , '])
    def test_none_asked(self, value):
        assert parse_postcode(value) is None

    def test_with_a_name(self):
        body, _, _ = build_body({'q': 'Floriańska', 'postcode': '31-019'})
        filters = body['query']['function_score']['query']['bool']['filter']
        assert parse_postcode('31-019') in filters
        assert 'multi_match' in clauses(body)

    def test_without_a_query(self):
        body, _, _ = build_body({'postcode': '31-019'})
        assert body['query']['bool']['filter'] == [parse_postcode('31-019')]

    def test_in_the_forms_an_address_carries(self):
        assert '1012 LG' in clauses(parse_postcode('1012lg'))


class TestBesideAnAddress:
    def test_the_street_town_and_district_rank_by_it_too(self):
        """Floriańska in Kraków, not the one in Łódź, for "Floriańska, 31-019"."""
        functions = apply_scoring({'match_all': {}}, 'Floriańska, 31-019')['function_score']['functions']
        weighted = [f for f in functions if f.get('weight') == POSTCODE_WEIGHT]
        assert weighted == [{'filter': parse_postcode('31-019'), 'weight': POSTCODE_WEIGHT}]


class FakeClient:
    """Answers each search with the next of ``answers``, and records the bodies asked."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.bodies = []

    def search(self, index, body, **kwargs):
        self.bodies.append(body)
        hits = self.answers.pop(0) if self.answers else []
        return {'hits': {'total': {'value': len(hits)}, 'hits': hits}}

    def msearch(self, body):
        return {'responses': []}


def hit(name, kind):
    return {'_source': {'name': name, 'slug': name.lower(), 'type': kind, 'ancestry': [],
                        'ancestry_slugs': [], 'ancestry_names': []}, '_score': 1.0,
            '_index': 'test-{}'.format(kind)}


@pytest.fixture
def view(monkeypatch):
    def run(q, *answers):
        client = FakeClient(*answers)
        monkeypatch.setattr('django_osm_locations.api.views.get_client', lambda: client)
        request = APIRequestFactory().get('/api/search/', {'q': q})
        response = SearchView().get(SearchView().initialize_request(request))
        return response, client
    return run


class TestTheView:
    def test_a_postcode_alone_is_asked_for_as_one(self, view):
        response, client = view('31-019', [hit('Kraków', 'places')])
        assert response.status_code == 200
        assert [result['name'] for result in response.data['results']] == ['Kraków']
        assert len(client.bodies) == 1
        assert 'constant_score' in clauses(client.bodies[0])

    def test_where_nothing_carries_it_it_is_a_name(self, view):
        response, client = view('1905', [], [hit('Rewolucji 1905', 'streets')])
        assert [result['name'] for result in response.data['results']] == ['Rewolucji 1905']
        assert 'constant_score' in clauses(client.bodies[0])
        assert 'multi_match' in clauses(client.bodies[1])

    def test_a_name_is_not_asked_for_as_one(self, view):
        response, client = view('Floriańska', [hit('Floriańska', 'streets')])
        assert len(client.bodies) == 1
        assert 'constant_score' not in clauses(client.bodies[0])


class TestTheDocument:
    def street(self, codes):
        return Street(id=1, name='Floriańska', slug='florianska-krakow',
                      lines=MultiLineString(LineString((0, 0), (0.1, 0.1))), center=Point(0.05, 0.05),
                      place=[['Kraków', 'krakow']], postcodes=codes, bbox=[])

    def test_a_street_has_its_houses(self):
        assert INDEXES['streets'].document(self.street(['31-019', '31-006']))['postcodes'] == [
            '31-019', '31-006']

    def test_none(self):
        assert INDEXES['streets'].document(self.street([]))['postcodes'] is None

    def test_kept_as_typed(self):
        for index in ('places', 'place-subareas', 'streets'):
            assert INDEXES[index].properties['postcodes'] == {'type': 'keyword'}

    def test_no_country_or_division_has_them(self):
        for index in ('countries', 'country-subareas', 'addresses'):
            assert 'postcodes' not in INDEXES[index].properties


def box(x0, y0, size=1.0):
    return MultiPolygon(Polygon(((x0, y0), (x0 + size, y0), (x0 + size, y0 + size),
                                 (x0, y0 + size), (x0, y0))))


@pytest.fixture
def world(db):
    """Two countries, each with a town, a district and a street of the same slugs."""
    west = Country.objects.create(name='Westland', slug='westland', iso2='W1', iso3='WS1',
                                  un=931, border=box(19.0, 50.0))
    east = Country.objects.create(name='Eastland', slug='eastland', iso2='E1', iso3='ES1',
                                  un=932, border=box(20.0, 50.0))
    rows = {}
    for country, x in ((west, 19.0), (east, 20.0)):
        ancestry = {'country': [[country.name, country.slug]]}
        rows[country.slug] = {
            'place': Place.objects.create(name='Gródek', slug='grodek', border=box(x, 50.0, 0.5),
                                          **ancestry),
            'district': PlaceSubarea.objects.create(name='Rynek', slug='rynek',
                                                    border=box(x, 50.0, 0.1),
                                                    place=[['Gródek', 'grodek']], **ancestry),
            'street': Street.objects.create(name='Polna', slug='polna-grodek',
                                            lines=MultiLineString(LineString((x, 50.05), (x + 0.01, 50.05))),
                                            place=[['Gródek', 'grodek']], **ancestry),
            'country': country,
        }
    return rows


def houses(rows, postcode, count, merged=False, district=True):
    country = rows['country']
    for number in range(count):
        Address.objects.create(
            name='Polna {}'.format(number), house_number=str(number), postcode=postcode,
            center=Point(rows['street'].center.x, 50.05), street_name='Polna', is_merged=merged,
            country=[[country.name, country.slug]], place=[['Gródek', 'grodek']],
            placesubarea=[['Rynek', 'rynek']] if district else [],
            street=[['Polna', 'polna-grodek']])


def codes(row):
    row.refresh_from_db()
    return row.postcodes


@pytest.mark.django_db
class TestTheRecalculation:
    def test_the_most_carried_first(self, world):
        houses(world['westland'], '32-020', 2)
        houses(world['westland'], '32-001', 5)
        Denorm.update_postcodes()
        for kind in ('street', 'place', 'district'):
            assert codes(world['westland'][kind]) == ['32-001', '32-020']

    def test_a_district_only_by_the_houses_in_it(self, world):
        houses(world['westland'], '32-001', 3)
        houses(world['westland'], '32-020', 3, district=False)
        Denorm.update_postcodes()
        assert codes(world['westland']['district']) == ['32-001']
        assert codes(world['westland']['place']) == ['32-001', '32-020']

    def test_one_house_may_be_a_typo(self, world):
        houses(world['westland'], '32-001', 5)
        houses(world['westland'], '23-001', 1)
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == ['32-001']

    def test_unless_no_postcode_has_two(self, world):
        """A street of two houses, one postcode each."""
        houses(world['westland'], '32-001', 1)
        houses(world['westland'], '32-020', 1)
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == ['32-001', '32-020']

    def test_a_merged_house_counts_for_nothing(self, world):
        houses(world['westland'], '32-001', 3, merged=True)
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == []

    def test_a_house_without_one_counts_for_nothing(self, world):
        houses(world['westland'], '', 3)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == []

    def test_each_country_its_own_of_the_same_slug(self, world):
        houses(world['westland'], '32-001', 2)
        houses(world['eastland'], '99-999', 2)
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == ['32-001']
        assert codes(world['eastland']['street']) == ['99-999']

    def test_a_postcode_no_house_carries_any_more_is_gone(self, world):
        houses(world['westland'], '32-001', 2)
        Denorm.update_postcodes()
        Address.objects.update(postcode='32-020')
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == ['32-020']
        Address.objects.update(postcode='')
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == []

    def test_written_only_where_it_changes(self, world, capsys):
        houses(world['westland'], '32-001', 2)
        Denorm.update_postcodes()
        assert '1 rows changed' in capsys.readouterr().out
        Denorm.update_postcodes()
        assert capsys.readouterr().out.count('0 rows changed') == 3

    def test_a_scoped_run_leaves_the_other_country(self, world):
        houses(world['westland'], '32-001', 2)
        houses(world['eastland'], '99-999', 2)
        RecalcScope.build(world['eastland']['country'], [Address, Street, Place, PlaceSubarea])
        try:
            Denorm.update_postcodes()
        finally:
            RecalcScope.country = None
            with connection.cursor() as cursor:
                cursor.execute('DROP TABLE IF EXISTS "locations_recalc_scope"')
        assert codes(world['eastland']['street']) == ['99-999']
        assert codes(world['westland']['street']) == []
