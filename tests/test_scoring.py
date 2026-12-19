"""
Relevance scoring for cross-type search.

Text scores alone put the three districts named Warszawa above the city of 1.8
million, and tied Kraków with the village of Krakuszowice, because nothing in a
text match knows what kind of thing it matched or how big it is.
"""
import math

import pytest

from django_osm_locations.api.queries import (
    DEFAULT_TYPE_BOOSTS,
    SIZELESS_PEOPLE,
    SIZELESS_TYPES,
    EXACT_NAME_WEIGHT,
    EXACT_RUNS_MOST,
    DIVISION_NAMED_WEIGHT,
    apply_scoring,
    build_body,
    division_named_functions,
    exact_name_functions,
    small_size,
    type_boosts,
)


class TestTypeBoosts:
    def test_a_place_outranks_a_subdivision_of_one(self):
        assert DEFAULT_TYPE_BOOSTS['places'] > DEFAULT_TYPE_BOOSTS['place-subareas']

    def test_a_division_outranks_the_places_inside_it(self):
        """
        Searching a region's name should reach the region: "ireland" offers
        Northern Ireland before Belfast.

        This is the deliberate reverse of what it was. Poland has a city of
        Gdańsk and a county of Gdańsk, and the city used to win; it no longer
        does. LOCATIONS_TYPE_BOOSTS is how a deployment puts that back.
        """
        assert DEFAULT_TYPE_BOOSTS['country-subareas'] > DEFAULT_TYPE_BOOSTS['places']

    def test_addresses_rank_lowest(self):
        """
        Below streets on purpose: 8.5 million addresses for Poland against 1.9
        million streets, so searching "Lakowa" would otherwise bury the street
        under every house on it.
        """
        assert DEFAULT_TYPE_BOOSTS['addresses'] == min(DEFAULT_TYPE_BOOSTS.values())

    def test_a_street_outranks_its_own_addresses(self):
        assert DEFAULT_TYPE_BOOSTS['streets'] > DEFAULT_TYPE_BOOSTS['addresses']

    def test_every_type_has_a_boost(self):
        from django_osm_locations.search.indexes import INDEXES
        assert set(DEFAULT_TYPE_BOOSTS) == set(INDEXES)

    def test_settings_can_override(self, settings):
        settings.LOCATIONS_TYPE_BOOSTS = {'streets': 99.0}
        assert type_boosts() == {'streets': 99.0}


class TestScoringShape:
    @pytest.fixture
    def scored(self):
        return apply_scoring({'match_all': {}})['function_score']

    def test_boosts_multiply_rather_than_add(self, scored):
        """
        An additive boost competes with the text score, so its effect depends on
        how well the text matched; a multiplier keeps the ordering stable.
        """
        assert scored['boost_mode'] == 'multiply'
        assert scored['score_mode'] == 'multiply'

    def test_the_original_query_is_preserved(self, scored):
        assert scored['query'] == {'match_all': {}}

    def test_one_weight_per_type(self, scored):
        weighted = [f for f in scored['functions'] if 'type' in f['filter'].get('term', {})]
        assert len(weighted) == len(DEFAULT_TYPE_BOOSTS)
        assert all('weight' in f for f in weighted)

    def test_size_breaks_ties_between_equal_text_matches(self, scored):
        """"krak" matches Kraków and Krakuszowice identically."""
        fields = [
            f['field_value_factor']['field']
            for f in scored['functions'] if 'field_value_factor' in f
        ]
        assert 'population' in fields
        assert 'area' in fields, 'population is sparse in OSM, so area is the fallback'

    def test_size_is_damped(self, scored):
        """Size should nudge the order, not dictate it."""
        for f in scored['functions']:
            if 'field_value_factor' in f:
                assert f['field_value_factor']['modifier'].startswith(('log', 'ln'))

    def test_missing_size_does_not_zero_the_score(self, scored):
        """log2p(0) and ln2p(0) are non-zero; log1p(0) would annihilate streets."""
        for f in scored['functions']:
            if 'field_value_factor' in f:
                assert f['field_value_factor']['modifier'] in ('log2p', 'ln2p')


class TestAWholeNameAmongTheWordsTyped:
    def test_each_run_of_words_is_tried_whole(self):
        """Friedrichshain, before Friedrichshain-Kreuzberg, for "Berlin, Friedrichshain"."""
        (function,) = exact_name_functions('Berlin, Friedrichshain')
        matches = function['filter']['bool']['should']
        assert {'match': {'name.exact': 'Friedrichshain'}} in matches
        assert {'match': {'names_all.exact': 'Friedrichshain'}} in matches
        assert {'match': {'name.exact': 'Berlin'}} in matches

    def test_it_multiplies_as_the_type_does(self):
        """Added to the text score, no amount put the district Butel before Opština Butel."""
        functions = apply_scoring({'match_all': {}}, 'Skopje, Butel')['function_score']['functions']
        weights = [f['weight'] for f in functions if 'match' in str(f.get('filter'))]
        assert weights == [EXACT_NAME_WEIGHT, DIVISION_NAMED_WEIGHT]
        assert EXACT_NAME_WEIGHT > 1

    def test_nothing_without_a_query(self):
        assert exact_name_functions(None) == []

    def test_nor_for_the_whole_query(self):
        """Typed whole, "Vila" is as likely the start of Vila Nova de Gaia; name.exact weighs it."""
        assert exact_name_functions('Vila') == []
        (function,) = exact_name_functions('Berlin, Friedrichshain')
        runs = {m['match'].get('name.exact') for m in function['filter']['bool']['should']}
        assert 'Berlin Friedrichshain' not in runs

    def test_a_number_alone_is_not_tried(self):
        (function,) = exact_name_functions('Floriańska 14, Kraków')
        runs = {m['match'].get('name.exact') for m in function['filter']['bool']['should']}
        assert '14' not in runs and 'Floriańska 14' in runs

    def test_nor_the_whole_query_as_typed(self):
        (function,) = exact_name_functions('Porto, Aldoar, Foz do Douro e Nevogilde')
        runs = {m['match'].get('name.exact') for m in function['filter']['bool']['should']}
        assert 'Aldoar, Foz do Douro e Nevogilde' in runs
        assert not runs & {'Porto, Aldoar, Foz do Douro e Nevogilde', 'Porto Aldoar Foz do Douro e Nevogilde'}

    def test_a_long_query_tries_its_shorter_runs(self):
        """Each run is a clause for each name field, and a query has a limit of them."""
        (function,) = exact_name_functions(' '.join('w{}'.format(i) for i in range(60)))
        matches = function['filter']['bool']['should']
        runs = [m['match']['name.exact'] for m in matches if 'name.exact' in m['match']]
        assert len(runs) == EXACT_RUNS_MOST
        assert 'w0' in runs and 'w0 w1' in runs and 'w0 w1 w2 w3 w4 w5 w6 w7 w8 w9 w10 w11' not in runs


class TestWhenScoringApplies:
    def test_applied_when_there_is_a_query(self):
        body, _, _ = build_body({'q': 'krakow'})
        assert 'function_score' in body['query']

    def test_not_applied_without_a_query(self):
        """Nothing is being scored; results are sorted by size instead."""
        body, _, _ = build_body({})
        assert 'function_score' not in body['query']

    def test_not_applied_to_a_pure_filter(self):
        body, _, _ = build_body({'within': 'krakow'})
        assert 'function_score' not in body['query']


def by_modifier(functions, field, modifier):
    return [f for f in functions
            if f['field_value_factor']['field'] == field and f['field_value_factor']['modifier'] == modifier]


class TestSizeFallback:
    """
    Population where there is one, area otherwise -- never both.

    Appending the two unfiltered made them compound, so a hit with both signals
    beat one with a single larger signal. Against the real index Belfast (a
    node, 333,000 people, no polygon) scored 8.3 while Fermanagh and Omagh
    District (13,757 people, 3,021 km²) scored 72.0, purely because the
    district had an area to multiply by. Most places are nodes -- 97.9% of the
    imported UK ones have no border -- so this decided the common case.
    """

    @pytest.fixture
    def size_functions(self):
        functions = apply_scoring({'match_all': {}})['function_score']['functions']
        return [f for f in functions if 'field_value_factor' in f]

    def test_population_its_places_and_area_are_all_offered(self, size_functions):
        assert {f['field_value_factor']['field'] for f in size_functions} == {
            'population', 'place_population', 'area'}

    def test_each_size_function_is_filtered(self, size_functions):
        """An unfiltered one would apply to every hit and compound with the other."""
        for function in size_functions:
            assert 'filter' in function, function['field_value_factor']['field']

    def test_the_filters_are_complementary(self, size_functions):
        """Anything else and the two compound, which is the old bug."""
        has_population = {'range': {'population': {'gt': 0}}}
        in_a_place = {'range': {'place_population': {'gt': 0}}}
        district = {'bool': {'filter': [{'term': {'type': 'place-subareas'}}, in_a_place]}}
        by_its_people = {'bool': {'filter': [has_population], 'must_not': [district]}}
        kinds = {'population': by_its_people,
                 'place_population': {'bool': {'filter': [in_a_place], 'must_not': [by_its_people]}},
                 'area': {'bool': {'must_not': [has_population, in_a_place]}}}
        for field, kind in kinds.items():
            small = {'bool': {'filter': [kind, {'terms': {'type': SIZELESS_TYPES}}],
                              'must_not': [{'range': {field: {'gte': SIZELESS_PEOPLE}}}]}}
            (big_function,) = by_modifier(size_functions, field, 'log2p')
            (small_function,) = by_modifier(size_functions, field, 'ln2p')
            assert big_function['filter'] == {'bool': {'filter': [kind], 'must_not': [small]}}
            assert small_function['filter'] == small

    def test_a_district_is_as_big_as_its_place(self, size_functions):
        """
        Sized by its own 12,000 people, Düsseldorf's Holthausen came after
        Mülheim's, a point with none, sized by the 167,000 of its city.
        """
        (function,) = by_modifier(size_functions, 'population', 'log2p')
        district = function['filter']['bool']['filter'][0]['bool']['must_not'][0]
        assert district['bool']['filter'][0] == {'term': {'type': 'place-subareas'}}

    def test_a_place_counts_some_people_at_least(self):
        """
        Sized by nothing a point weighed 0.3, under every street named for it;
        and a known 15 is worth no less than nothing known.
        """
        floor = math.log10(2 + SIZELESS_PEOPLE)
        assert 1 < floor < 2
        assert 0.97 * floor < small_size(0) < small_size(15) < small_size(SIZELESS_PEOPLE)
        assert small_size(SIZELESS_PEOPLE) == pytest.approx(floor)
        assert small_size(0) > math.log10(2 + 15)

    def test_under_it_the_size_still_orders(self, size_functions):
        """A village of 25 km2 before a point of its name, as before the floor; and the function is that."""
        (function,) = by_modifier(size_functions, 'area', 'ln2p')
        factor = function['field_value_factor']['factor']
        for size in (0, 7, 25):
            assert function['weight'] * math.log(2 + factor * size) == pytest.approx(small_size(size))

    def test_a_country_too(self):
        """Vatican City, 0.49 km2 and no population in OSM, weighed 8 x 0.40 against a point's 4 x 1.5."""
        assert 'countries' in SIZELESS_TYPES
        assert DEFAULT_TYPE_BOOSTS['countries'] * small_size(0.49) > DEFAULT_TYPE_BOOSTS['places'] * small_size(0)

    def test_a_street_and_a_district_rank_by_the_place_they_are_in(self, size_functions):
        """
        A street has no size and few districts have people of their own: every
        Marszałkowska scored alike and Warszawa's came 13th, and Nowa Huta in
        Kraków after eight villages of the name.
        """
        (function,) = by_modifier(size_functions, 'place_population', 'log2p')
        assert function['field_value_factor']['factor'] == 1.0

    def test_sizes_still_multiply_with_the_type_boost(self):
        assert apply_scoring({'match_all': {}})['function_score']['score_mode'] == 'multiply'


class TestADivisionTypedWhole:
    """
    "Santa Fe" was Santa Fe County, which two of its translations call Santa
    Fe, before the city: divisions rank above places. A tie on the whole
    name is the place's.
    """

    def test_the_divisions_whose_name_or_translation_is_the_query(self):
        (function,) = division_named_functions('Santa  Fe')
        query = function['filter']['bool']
        assert query['filter'] == [{'term': {'type': 'country-subareas'}}]
        assert {'match': {'name.exact': 'Santa Fe'}} in query['should']
        assert {'match': {'names_all.exact': 'Santa Fe'}} in query['should']
        assert query['minimum_should_match'] == 1

    def test_below_a_place_and_above_a_district(self):
        boosts = DEFAULT_TYPE_BOOSTS
        assert boosts['place-subareas'] < boosts['country-subareas'] * DIVISION_NAMED_WEIGHT < boosts['places']

    def test_nothing_without_a_query(self):
        assert division_named_functions(None) == []
        assert division_named_functions('  ') == []

    def test_it_is_scored_with(self):
        functions = apply_scoring({'match_all': {}}, 'Santa Fe')['function_score']['functions']
        assert division_named_functions('Santa Fe')[0] in functions
