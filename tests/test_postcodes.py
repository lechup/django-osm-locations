"""
A postcode typed alone, and the streets, places and districts that carry it.

Only an address carried a postcode, and a query was looked for in names: "31-019"
typed alone found nothing, or whatever had a word like it. Now a street, a
place and a district carry the postcodes of their houses, a postcode alone is
asked for as one, and ``?postcode=`` filters by it.
"""
import json
import math

import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point, Polygon
from django.db import connection
from rest_framework.test import APIRequestFactory

from django_osm_locations.utils.slugify import slugify
from django_osm_locations.api.queries import (
    AS_TYPED_POSTCODE_BOOST, DEFAULT_TYPE_BOOSTS, LIST_EXCLUDES, POSTCODE_HELD_WEIGHT, POSTCODE_TIES,
    POSTCODE_WEIGHT, apply_scoring, build_body,
    parse_postcode, postcode_alone, postcode_clause, postcode_forms, postcode_or_name, typed_whole,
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
        '31-019', ' 31-019 ', '31-019,', 'PL-31-019', 'pl-31-019', '31019', '10115', 'D-10115', '8001',
        'L-2614', 'A-7052', 'CH-8001', 'SW1A 1AA', 'sw1a 1aa', 'W4 2ND', 'D02 X285', '1012 LG', '1012LG',
        '1012ne', '111 51',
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

    @pytest.mark.parametrize('q', ['BV-1468', 'XX-31-019', 'W42nd', 'w4 2nd', '1234 NE', '1234 SW'])
    def test_as_beside_an_address(self, q):
        """A road of Barcelona; an ordinal, typed so; a house in a quarter of an American town."""
        assert postcode_alone(q) == []

    @pytest.mark.parametrize('q,source,whole', [
        ('A-7052', {'name': 'A-7052'}, True), ('1905', {'name': 'Rewolucji 1905 Roku'}, True),
        ('123 45', {'name': '45th Street 123'}, True), ('1600', {'name': 'Pennsylvania Avenue 1600'}, True),
        ('1420', {'name': 'Main Street 14201', 'house_number': '14201'}, False),
        ('D-10115', {'name': 'Main Street 10115'}, False), ('L-1420', {'name': 'Łącko 1420'}, False),
        ('1420', {}, False),
    ])
    def test_a_name_has_them_whole_as_typed(self, q, source, whole):
        assert typed_whole(q, source) is whole

    @pytest.mark.parametrize('q', ['10115', '1600', 'A-7052', 'GI-6421', 'se-3410', '123 45'])
    def test_some_may_as_well_be_a_name(self, q):
        """A house number, the start of an address, a road of Andalusia, of Girona."""
        assert postcode_or_name(q)

    @pytest.mark.parametrize('q', ['31-019', 'PL-31-019', 'SW1A 1AA', 'D02 X285', '1012 LG'])
    def test_others_are_postcodes_first(self, q):
        assert not postcode_or_name(q)


class TestItsReadings:
    def test_five_digits_are_polands_typed_without_the_dash(self):
        assert '31-019' in postcode_forms(['31019'])

    def test_and_swedens_still(self):
        assert '310 19' in postcode_forms(['31019'])

    def test_unless_another_countrys_letters_say_otherwise(self):
        assert postcode_forms(['D-10115']) == ['10115', 'D-10115']

    @pytest.mark.parametrize('typed,read', [('CZ-11000', '110 00'), ('SK-81101', '811 01'),
                                            ('GR-10431', '104 31')])
    def test_or_as_their_letters_country_writes_them(self, typed, read):
        assert read in postcode_forms([typed])

    def test_and_only_so_in_poland(self):
        """PL-10115 is Olsztyn's, and not Berlin's 10115: in the filter too."""
        for forms in (postcode_forms(['PL-10115'], other_readings=False), postcode_forms(['PL-10115'])):
            assert '10-115' in forms and '10115' not in forms

    @pytest.mark.parametrize('typed,own', [('CZ-11000', '110 00'), ('S-11151', '111 51')])
    def test_and_bare_where_its_addresses_are_tagged_so_too(self, typed, own):
        """Czechia's from RÚIAN carry 11000, Sweden's 11151 beside 111 51."""
        for forms in (postcode_forms([typed], other_readings=False), postcode_forms([typed])):
            assert own in forms and own.replace(' ', '') in forms

    @pytest.mark.parametrize('typed,not_read', [('111 51', '11-151'), ('31-019', '310 19')])
    def test_typed_as_one_country_writes_them_they_are_its(self, typed, not_read):
        assert not_read not in postcode_forms([typed])

    @pytest.mark.parametrize('typed,read,not_read', [
        ('PL-31019', '31-019', '310 19'), ('pl-31019', '31-019', '310 19'), ('S-11151', '111 51', '11-151'),
    ])
    def test_its_own_countrys_letters_choose_the_reading(self, typed, read, not_read):
        forms = postcode_forms([typed])
        assert read in forms and not_read not in forms

    def test_none_but_as_typed(self):
        assert postcode_forms(['31019'], other_readings=False) == ['31019']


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

    def test_as_typed_above_another_countrys_reading(self):
        """10115 is Berlin's, before Olsztyn's 10-115 and Stockholm's 101 15."""
        body, _, _ = build_body({'q': '10115'}, by_postcode=True)
        should = body['query']['function_score']['query']['bool']['must'][0]['bool']['should']
        assert should == [
            {'constant_score': {'filter': postcode_clause(['10115'], other_readings=False),
                                'boost': AS_TYPED_POSTCODE_BOOST}},
            {'constant_score': {'filter': parse_postcode('10115')}},
        ]

    def test_whatever_its_type_and_size(self):
        """Berlin's houses before Olsztyn, Stockholm and their districts, packs together."""
        carriers = [DEFAULT_TYPE_BOOSTS[name] for name in ('places', 'place-subareas', 'streets', 'addresses')]
        sizes = math.log10(2 + 50e6) / math.log10(2)
        assert AS_TYPED_POSTCODE_BOOST + 1 > max(carriers) / min(carriers) * sizes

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


class TestAList:
    def test_leaves_a_towns_thousands_out(self):
        body, _, _ = build_body({'q': 'Kraków'})
        assert body['_source'] == {'excludes': LIST_EXCLUDES}
        assert 'postcodes' in LIST_EXCLUDES

    def test_unless_asked_for(self):
        body, _, _ = build_body({'q': 'Kraków', 'fields': 'name,postcodes'})
        assert 'postcodes' in body['_source']['includes']

    def test_with_the_geometry_too(self):
        body, _, _ = build_body({'q': 'Kraków', 'geometry': 'true'})
        assert body['_source'] == {'excludes': ['postcodes']}


class TestBesideAnAddress:
    def test_the_street_town_and_district_rank_by_it_too(self):
        """Floriańska in Kraków, not the one in Łódź, for "Floriańska, 31-019"."""
        functions = apply_scoring({'match_all': {}}, 'Floriańska, 31-019')['function_score']['functions']
        weighted = [f for f in functions if f.get('weight') in (POSTCODE_WEIGHT, POSTCODE_HELD_WEIGHT)]
        assert weighted == [{'filter': {'terms': {'postcode': ['31-019']}}, 'weight': POSTCODE_WEIGHT},
                            {'filter': {'terms': {'postcodes': ['31-019']}}, 'weight': POSTCODE_HELD_WEIGHT}]


class FakeClient:
    """Answers each search with the next of ``answers``, and records what it was asked."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def answer(self):
        hits = self.answers.pop(0) if self.answers else []
        return {'hits': {'total': {'value': len(hits)}, 'hits': hits}}

    def search(self, index, body, **kwargs):
        self.asked.append(('search', body))
        return self.answer()

    def msearch(self, body):
        bodies = body[1::2]
        self.asked.append(('msearch', bodies))
        answers = [self.answer() for _ in bodies[:2]]
        if len(bodies) > 2:
            # the first page's first name hit
            hits = answers[0]['hits']['hits'][:1]
            answers.append({'hits': {'total': {'value': len(hits)}, 'hits': hits}})
        return {'responses': answers}


def hit(name, kind):
    return {'_source': {'name': name, 'slug': name.lower(), 'type': kind, 'ancestry': [],
                        'ancestry_slugs': [], 'ancestry_names': []}, '_score': 1.0,
            '_index': 'test-{}'.format(kind)}


@pytest.fixture
def view(monkeypatch):
    def run(q, *answers, **params):
        client = FakeClient(*answers)
        monkeypatch.setattr('django_osm_locations.api.views.get_client', lambda: client)
        request = APIRequestFactory().get('/api/search/', dict(params, q=q))
        response = SearchView().get(SearchView().initialize_request(request))
        return [result['name'] for result in response.data['results']], client.asked
    return run


def by_postcode(body):
    return 'constant_score' in clauses(body)


class TestTheView:
    def test_a_postcode_alone_is_asked_for_as_one(self, view):
        found, asked = view('31-019', [hit('Kraków', 'places')])
        assert found == ['Kraków']
        assert [kind for kind, _ in asked] == ['search'] and by_postcode(asked[0][1])

    def test_where_nothing_carries_it_it_is_a_name(self, view):
        found, asked = view('SW1A 1AA', [], [hit('SW1A 1AA Café', 'addresses')])
        assert found == ['SW1A 1AA Café']
        assert by_postcode(asked[0][1]) and not by_postcode(asked[1][1])

    def test_digits_are_asked_both_ways_at_once(self, view):
        found, asked = view('10115', [], [hit('Mitte', 'place-subareas')])
        assert found == ['Mitte']
        assert [kind for kind, _ in asked] == ['msearch']
        named, coded = asked[0][1]
        assert not by_postcode(named) and by_postcode(coded)

    def test_nor_one_that_has_them_as_the_start_of_a_number(self, view):
        """House 14201 is no 1420."""
        found, _ = view('1420', [hit('Main Street 14201', 'addresses')], [hit('Luxembourg', 'places')])
        assert found == ['Luxembourg']

    def test_decided_alike_on_every_page(self, view):
        _, asked = view('A-7052', [hit('A-7052', 'streets')], [hit('Müllendorf', 'places')], page=2)
        probe = asked[0][1][2]
        assert (probe['from'], probe['size']) == (0, 1) and asked[0][1][0]['from'] > 0

    def test_but_not_a_name_that_has_them_in_pieces(self, view):
        """D-10115 is no house numbered 10115 in Dallas, by d and 10115."""
        found, _ = view('D-10115', [hit('Main Street 10115', 'addresses')], [hit('Mitte', 'place-subareas')])
        assert found == ['Mitte']

    def test_a_road_is_the_name_that_has_it_whole(self, view):
        found, _ = view('A-7052', [hit('A-7052', 'streets')], [hit('Müllendorf', 'places')])
        assert found == ['A-7052']

    def test_and_are_a_name_where_one_has_them(self, view):
        """Rewolucji 1905 Roku, and not the places of a postcode 1905."""
        found, asked = view('1905', [hit('Rewolucji 1905 Roku', 'streets')], [hit('Gland', 'places')])
        assert found == ['Rewolucji 1905 Roku']
        assert [kind for kind, _ in asked] == ['msearch']

    def test_and_as_before_where_neither_has_them(self, view):
        found, asked = view('10115', [], [], [hit('Ulica 10115', 'streets')])
        assert found == ['Ulica 10115']
        assert [kind for kind, _ in asked] == ['msearch', 'search']
        assert not by_postcode(asked[1][1])

    def test_a_name_is_not_asked_for_as_one(self, view):
        found, asked = view('Floriańska', [hit('Floriańska', 'streets')])
        assert [kind for kind, _ in asked] == ['search'] and not by_postcode(asked[0][1])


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


def houses(rows, postcode, count, merged=False, district=True, elsewhere=False):
    """``count`` houses of Polna in Gródek, or of the country's other town."""
    country = rows['country']
    street, town = ('Lipowa', 'Wola') if elsewhere else ('Polna', 'Gródek')
    Address.objects.bulk_create([Address(
        name='{} {}'.format(street, number), house_number=str(number), postcode=postcode,
        center=Point(rows['street'].center.x, 50.05), street_name=street, is_merged=merged,
        country=[[country.name, country.slug]], place=[[town, slugify(town)]],
        placesubarea=[['Rynek', 'rynek']] if district and not elsewhere else [],
        street=[[street, slugify('{}-{}'.format(street, town))]]) for number in range(count)])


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

    def test_one_house_of_more_than_a_hundred_is_a_typo(self, world):
        houses(world['westland'], '32-001', 120)
        houses(world['westland'], '23-001', 1)
        houses(world['westland'], '23-001', 150, elsewhere=True)
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == ['32-001']

    def test_and_a_few_of_a_city_with_the_town_beside_its(self, world):
        """Kraków's few with Wieliczka's 32-020 would put Kraków before Wieliczka for it."""
        houses(world['westland'], '32-001', 300)
        houses(world['westland'], '32-020', 2)
        houses(world['westland'], '32-020', 300, elsewhere=True)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    def test_unless_they_are_the_postcodes_own(self, world):
        """Luxembourg's 1420 is 230 of the city's 25,000 houses, and every house of 1420."""
        houses(world['westland'], '32-001', 6000)
        houses(world['westland'], '32-099', 55)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001', '32-099']

    def test_nor_by_a_house_of_a_small_one(self, world):
        """One house of Kraków with a village's postcode of 60 is 1.7% of it."""
        houses(world['westland'], '32-001', 300)
        houses(world['westland'], '32-500', 1)
        houses(world['westland'], '32-500', 59, elsewhere=True)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    def test_nor_by_three_where_few_carry_one(self, world):
        """Three of a city of 4,000 where 43 carry one are no thousandth of it."""
        houses(world['westland'], '', 4000)
        houses(world['westland'], '32-001', 40)
        houses(world['westland'], '32-020', 3)
        houses(world['westland'], '32-020', 300, elsewhere=True)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    def test_but_a_town_has_its_own_where_few_carry_one(self, world):
        """Fifteen of 2,000 each, of two postcodes of fifteen."""
        houses(world['westland'], '', 2000)
        houses(world['westland'], '32-001', 15)
        houses(world['westland'], '32-002', 15)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001', '32-002']

    def test_nor_by_the_houses_within_its_border_of_the_next_towns(self, world):
        """Twelve of Wieliczka's thousand within Kraków's border are no half of it."""
        houses(world['westland'], '32-001', 3000)
        houses(world['westland'], '32-020', 12)
        houses(world['westland'], '32-020', 1000, elsewhere=True)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    def test_but_not_the_code_of_a_streets_piece(self, world):
        """Amsterdam would carry 26,000 of 1012 LG's kind."""
        houses(world['westland'], '32-001', 400)
        houses(world['westland'], '1012 LG', 3)
        houses(world['westland'], 'D02 X285', 3)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    @pytest.mark.parametrize('most, code', [
        ('32-001', '31-019'), ('32-001', 'PL-31-019'), ('10115', '00950'), ('113 30', '111 51'),
        ('1210', 'L-1420'), ('1210', '1420'),
    ])
    def test_unless_it_is_of_digits_as_the_countrys_are(self, world, most, code):
        """Kraków's 31-019 is 27 houses of Floriańska and św. Tomasza, of the city's thousands."""
        houses(world['westland'], most, 6000)
        houses(world['westland'], code, 13)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == [most, code]

    def test_a_building_of_its_own(self, world):
        """Warsaw has codes of one building each."""
        houses(world['westland'], '32-001', 6000)
        houses(world['westland'], '00-950', 1)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001', '00-950']

    @pytest.mark.parametrize('typo', ['2024', '31-91', '310-19', '31019'])
    def test_but_not_a_typo_in_another_form(self, world, typo):
        """A house of Kraków tagged 2024, which no other house carries, is half of its postcode's."""
        houses(world['westland'], '32-001', 6000)
        houses(world['westland'], typo, 1)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    @pytest.mark.parametrize('most, code', [('62701', '62701-1234'), ('1000-001', '1100-148')])
    def test_nor_a_blocks_of_digits_not_read_alone(self, world, most, code):
        """America's ZIP+4 and Portugal's codes are a block's or a street piece's: Lisbon has thousands."""
        houses(world['westland'], most, 6000)
        houses(world['westland'], code, 13)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == [most]

    def test_and_a_country_of_two_forms_has_both(self, world):
        """Czech addresses carry 110 00 and 11000."""
        houses(world['westland'], '113 30', 3000)
        houses(world['westland'], '11330', 2900)
        houses(world['westland'], '110 00', 13)
        houses(world['westland'], '11000', 12)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['113 30', '11330', '110 00', '11000']

    def test_and_of_half_of_its_houses_still(self, world):
        houses(world['westland'], '32-001', 6000)
        houses(world['westland'], '32-020', 12)
        houses(world['westland'], '32-020', 13, elsewhere=True)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    def test_and_the_most_carried_so_many(self, world, monkeypatch):
        monkeypatch.setattr(Denorm, 'POSTCODES_MOST', 2)
        for code, count in (('32-001', 5), ('32-002', 4), ('32-003', 3)):
            houses(world['westland'], code, count)
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001', '32-002']

    def test_a_country_from_the_second_where_the_first_is_empty(self, world):
        """An older walk left ['',''] in element 1 of what it placed."""
        houses(world['westland'], '32-001', 2)
        country = world['westland']['country']
        Address.objects.update(country=[['', ''], [country.name, country.slug]])
        Denorm.update_postcodes()
        assert codes(world['westland']['place']) == ['32-001']

    def test_two_are_not(self, world):
        houses(world['westland'], '32-001', 120)
        houses(world['westland'], '32-020', 2)
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == ['32-001', '32-020']

    def test_one_of_a_hundred_or_fewer_is_not(self, world):
        """A street of two houses, one postcode each; in Ireland every house has its own."""
        houses(world['westland'], 'D02 X285', 2)
        houses(world['westland'], 'D02 X286', 1)
        houses(world['westland'], 'D02 X287', 1)
        Denorm.update_postcodes()
        assert codes(world['westland']['street']) == ['D02 X285', 'D02 X286', 'D02 X287']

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
