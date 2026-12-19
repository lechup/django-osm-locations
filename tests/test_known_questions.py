"""
The questions written out by hand (quality/known.py): every country of the
user's plan has them, each in its shape, and the habits make what people there
type of an address.
"""
import pytest

from django_osm_locations.quality.api_check import plain, weighed
from django_osm_locations.quality.known import HABITS, KNOWN

#: Poland and the seventeen rich countries of the user's plan of 2026-12-18
PLAN = {'pl', 'li', 'lu', 'ie', 'ch', 'no', 'is', 'dk', 'nl', 'sm', 'se', 'at', 'de', 'be', 'mc',
        'im', 'gb', 'fi'}


def habit(iso, label):
    return dict(HABITS[iso])[label]


class TestEveryCountryOfThePlan:
    def test_has_its_questions_and_habits(self):
        assert set(KNOWN) == PLAN
        assert set(HABITS) == PLAN

    @pytest.mark.parametrize('iso', sorted(PLAN))
    def test_each_question_in_its_shape(self, iso):
        known = KNOWN[iso]
        asked = sum(len(known.get(key, [])) for key in ('places', 'districts', 'streets', 'addresses'))
        assert asked >= 15
        assert all(len(q) in (2, 3) and all(q) for q in known['places'])
        assert all(len(q) == 3 and all(q) for q in known.get('districts', []))
        assert all(len(q) == 3 and all(q) for q in known.get('streets', []))
        assert all(len(q) == 4 and all(q) for q in known.get('addresses', []))
        assert all(len(level) == 5 for level in known.get('levels', []))
        assert known['country']

    @pytest.mark.parametrize('iso', sorted(PLAN))
    def test_no_question_twice(self, iso):
        known = KNOWN[iso]
        for key in ('places', 'districts', 'streets', 'addresses'):
            typed = [q[0] for q in known.get(key, [])]
            assert len(typed) == len(set(typed)), key


class TestHabits:
    def test_german_str_and_umlauts(self):
        assert habit('de', 'Str. for Straße')('Hauptstraße', '5', None, 'Berlin') == 'Hauptstr. 5, Berlin'
        assert habit('de', 'Str. for Straße')('Hohe Straße', '5', None, 'Köln') == 'Hohe Str. 5, Köln'
        assert not habit('de', 'Str. for Straße')('Zeil', '5', None, 'Frankfurt am Main')
        assert habit('de', 'ae oe ue ss for ä ö ü ß')('Königstraße', '1', None, 'München') == \
            'Koenigstrasse 1, Muenchen'
        assert not habit('de', 'ae oe ue ss for ä ö ü ß')('Zeil', '1', None, 'Frankfurt am Main')

    def test_swiss_streets_typed_with_an_eszett(self):
        assert habit('ch', 'ß for ss')('Bahnhofstrasse', '45', None, 'Zürich') == 'Bahnhofstraße 45, Zürich'

    def test_a_postcode_only_where_there_is_one(self):
        postcode = habit('at', 'street number, postcode city')
        assert postcode('Ballhausplatz', '2', '1010', 'Wien') == 'Ballhausplatz 2, 1010 Wien'
        assert not postcode('Ballhausplatz', '2', None, 'Wien')

    def test_dutch_ordinals_postcodes_and_letters(self):
        assert habit('nl', '1e for Eerste')('Eerste Constantijn Huygensstraat', '12', None, 'Amsterdam') == \
            '1e Constantijn Huygensstraat 12, Amsterdam'
        assert not habit('nl', '1e for Eerste')('Damrak', '1', None, 'Amsterdam')
        assert habit('nl', 'postcode without its space')('Damrak', '1', '1012 LG', 'Amsterdam') == \
            'Damrak 1, 1012LG Amsterdam'
        assert habit('nl', 'letter apart: 12 A')('Damrak', '12A', None, 'Amsterdam') == 'Damrak 12 A, Amsterdam'
        assert not habit('nl', 'letter apart: 12 A')('Damrak', '12', None, 'Amsterdam')

    def test_brussels_typed_in_one_language(self):
        both = ('Rue Neuve - Nieuwstraat', '12', '1000', 'Bruxelles - Brussel')
        assert habit('be', 'the first of two names')(*both) == 'Rue Neuve 12, Bruxelles'
        assert habit('be', 'the second of two names')(*both) == 'Nieuwstraat 12, Brussel'
        assert not habit('be', 'the first of two names')('Meir', '1', None, 'Antwerpen')

    def test_the_number_first_in_britain(self):
        assert habit('gb', 'number street, city')('Abbey Road', '3', None, 'London') == '3 Abbey Road, London'
        assert habit('gb', 'Rd St Ave')('Abbey Road', '3', None, 'London') == '3 Abbey Rd, London'
        assert habit('gb', 'number street, city postcode')('Downing Street', '10', 'SW1A 2AA', 'London') == \
            '10 Downing Street, London SW1A 2AA'

    def test_nordic_letters_and_streets(self):
        assert habit('dk', 'oe aa ae for ø å æ')('Nørrebrogade', '12', None, 'København') == \
            'Noerrebrogade 12, Koebenhavn'
        assert habit('dk', 'floor and side: 2. th.')('Vesterbrogade', '3', None, 'København') == \
            'Vesterbrogade 3, 2. th., København'
        assert habit('no', 'gt. for gate, vn. for veien')('Karl Johans gate', '22', None, 'Oslo') == \
            'Karl Johans gt. 22, Oslo'
        assert habit('no', 'gt. for gate, vn. for veien')('Bogstadveien', '1', None, 'Oslo') == 'Bogstadvn. 1, Oslo'
        assert habit('se', 'flat: lgh 1101')('Drottninggatan', '5', None, 'Stockholm') == \
            'Drottninggatan 5 lgh 1101, Stockholm'
        assert habit('fi', 'stairway and flat: A 5')('Mannerheimintie', '30', None, 'Helsinki') == \
            'Mannerheimintie 30 A 5, Helsinki'

    def test_polish_ones_as_before(self):
        assert habit('pl', 'ul. street number, city')('Floriańska', '1', None, 'Kraków') == 'ul. Floriańska 1, Kraków'
        assert habit('pl', 'flat number: street number/3, city')('Floriańska', '1', None, 'Kraków') == \
            'Floriańska 1/3, Kraków'
        assert not habit('pl', 'flat number: street number/3, city')('Floriańska', '50/52', None, 'Kraków')


class TestWithoutDiacritics:
    @pytest.mark.parametrize('text, typed', [
        ('Kraków', 'Krakow'), ('Łódź', 'Lodz'), ('Nørrebro', 'Norrebro'), ('Garðabær', 'Gardabaer'),
        ('Þingvellir', 'Thingvellir'), ('Friedrichstraße', 'Friedrichstrasse'), ('Ærø', 'Aero'),
    ])
    def test_as_a_keyboard_without_them_types(self, text, typed):
        assert plain(text) == typed

    def test_nothing_to_strip(self):
        assert plain('Berlin') is None

    def test_another_script_is_left_alone(self):
        assert plain('Київ') is None


class TestWhatANameMeans:
    """
    The known questions expect, of all things so called, the one the API
    weighs most for the name typed: not the most populous, nor a place first.
    """

    def most(self, typed, *found):
        return max(found, key=lambda f: weighed(f, typed))['slug']

    def test_the_city_before_its_council(self):
        """Dublin City Council, a division, has the city's people; its whole name typed halves it."""
        assert self.most('Dublin', {'slug': 'council', 'type': 'country-subareas', 'name': 'Dublin',
                                    'population': 592713},
                         {'slug': 'city', 'type': 'places', 'name': 'Dublin', 'population': 592713}) == 'city'

    def test_but_not_where_the_division_was_called_otherwise(self):
        """Den Bosch is not among the municipality's names: the API does not halve it."""
        assert self.most('Den Bosch', {'slug': 'gemeente', 'type': 'country-subareas',
                                       'name': "'s-Hertogenbosch", 'population': 160000},
                         {'slug': 'city', 'type': 'places', 'name': "'s-Hertogenbosch",
                          'population': 100000}) == 'gemeente'

    def test_a_translation_typed_halves_it_too(self):
        assert self.most('Baile Átha Cliath', {'slug': 'council', 'type': 'country-subareas', 'name': 'Dublin',
                                               'names_all': ['Baile Átha Cliath'], 'population': 592713},
                         {'slug': 'city', 'type': 'places', 'name': 'Dublin', 'population': 592713}) == 'city'

    def test_the_country_before_a_hamlet(self):
        assert self.most('Nederland', {'slug': 'nl', 'type': 'countries', 'area': 41850.0},
                         {'slug': 'hamlet', 'type': 'places', 'area': 0.2}) == 'nl'

    def test_the_region_before_a_hamlet(self):
        """A region's size still tells against a hamlet's: "Kent" is the county."""
        assert self.most('Tirol', {'slug': 'tirol', 'type': 'country-subareas', 'name': 'Tirol',
                                   'population': 771304},
                         {'slug': 'hamlet', 'type': 'places', 'population': 40}) == 'tirol'

    def test_a_hamlet_with_nothing_known_as_some_people(self):
        """Sized by nothing it weighed 0.3, and a gmina of 20 km2 named alike came first."""
        assert self.most('Wola', {'slug': 'gmina', 'type': 'country-subareas', 'name': 'Wola', 'area': 20.0},
                         {'slug': 'hamlet', 'type': 'places', 'name': 'Wola'}) == 'hamlet'

    def test_and_a_known_few_as_many(self):
        assert weighed({'type': 'places'}) < weighed({'type': 'places', 'population': 15}) < weighed(
            {'type': 'places', 'population': 40})
        assert weighed({'type': 'places', 'population': 15}) - weighed({'type': 'places'}) < 0.1
        assert weighed({'type': 'places', 'area': 25.0}) > weighed({'type': 'places'})
        assert weighed({'type': 'streets'}) < 1

    def test_a_country_of_half_a_square_kilometre_before_a_point(self):
        assert self.most('Città del Vaticano', {'slug': 'va', 'type': 'countries', 'area': 0.49},
                         {'slug': 'point', 'type': 'places'}) == 'va'

    def test_as_the_api_weighs_it(self):
        from django_osm_locations.api.queries import DEFAULT_TYPE_BOOSTS, small_size
        for size in (0, 12, 29):
            assert weighed({'type': 'places', 'area': size}) == pytest.approx(
                DEFAULT_TYPE_BOOSTS['places'] * small_size(size))

    def test_the_town_before_a_country_of_two_square_kilometres(self):
        assert self.most('Monaco', {'slug': 'mc', 'type': 'countries', 'area': 2.0},
                         {'slug': 'monaco', 'type': 'places', 'population': 38350}) == 'monaco'
