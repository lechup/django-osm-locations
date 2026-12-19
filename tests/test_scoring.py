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
    EXACT_NAME_WEIGHT,
    EXACT_RUNS_MOST,
    DIVISION_NAMED_WEIGHT,
    apply_scoring,
    build_body,
    division_named_functions,
    exact_name_functions,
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
                assert f['field_value_factor']['modifier'].startswith('log')

    def test_missing_size_does_not_zero_the_score(self, scored):
        """log2p(0) is non-zero; log1p(0) would annihilate streets."""
        for f in scored['functions']:
            if 'field_value_factor' in f:
                assert f['field_value_factor']['modifier'] == 'log2p'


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


def floor_function():
    (function,) = [f for f in apply_scoring({'match_all': {}})['function_score']['functions']
                   if f.get('weight') == math.log10(2 + SIZELESS_PEOPLE)]
    return function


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
        by_field = {f['field_value_factor']['field']: f['filter'] for f in size_functions}
        has_population = {'range': {'population': {'gt': 0}}}
        in_a_place = {'range': {'place_population': {'gt': 0}}}
        district = {'bool': {'filter': [{'term': {'type': 'place-subareas'}}, in_a_place]}}
        by_its_people = {'bool': {'filter': [has_population], 'must_not': [district]}}
        floored = floor_function()['filter']
        assert by_field['population'] == {'bool': {'filter': [by_its_people], 'must_not': [floored]}}
        assert by_field['place_population'] == {'bool': {
            'filter': [{'bool': {'filter': [in_a_place], 'must_not': [by_its_people]}}], 'must_not': [floored]}}
        assert by_field['area'] == {'bool': {
            'filter': [{'bool': {'must_not': [has_population, in_a_place]}}], 'must_not': [floored]}}

    def test_a_district_is_as_big_as_its_place(self, size_functions):
        """
        Sized by its own 12,000 people, Düsseldorf's Holthausen came after
        Mülheim's, a point with none, sized by the 167,000 of its city.
        """
        by_field = {f['field_value_factor']['field']: f['filter'] for f in size_functions}
        district = by_field['population']['bool']['filter'][0]['bool']['must_not'][0]
        assert district['bool']['filter'][0] == {'term': {'type': 'place-subareas'}}

    def test_a_place_counts_some_people_at_least(self):
        """
        Sized by nothing a point weighed 0.3, under every street named for it;
        and a known 150 is worth no less than nothing known.
        """
        function = floor_function()
        assert function['weight'] == math.log10(2 + SIZELESS_PEOPLE)
        floored = function['filter']['bool']
        assert floored['filter'] == [{'terms': {'type': ['places', 'place-subareas']}}]
        bigger = [clause['bool']['filter'][1]['range'] for clause in floored['must_not']]
        assert bigger == [{'population': {'gte': SIZELESS_PEOPLE}},
                          {'place_population': {'gte': SIZELESS_PEOPLE}},
                          {'area': {'gte': SIZELESS_PEOPLE}}]
        assert 1 < math.log10(2 + SIZELESS_PEOPLE) < 3

    def test_a_street_and_a_district_rank_by_the_place_they_are_in(self, size_functions):
        """
        A street has no size and few districts have people of their own: every
        Marszałkowska scored alike and Warszawa's came 13th, and Nowa Huta in
        Kraków after eight villages of the name.
        """
        by_field = {f['field_value_factor']['field']: f for f in size_functions}
        assert by_field['place_population']['field_value_factor']['modifier'] == 'log2p'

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
