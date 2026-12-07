"""
A street found by the town its houses name, as well as by the place it is in.

America addresses by post office: Lehigh Avenue is in Lackawanna and Basswood
Drive in Cheektowaga, and their houses say Buffalo. us-ny-2026-11-25 put them
in Buffalo by that; us-ny-2026-12-07 in the places their borders put them in
(#29), and "Lehigh Avenue Buffalo" no longer found them.
"""
import pytest
from django.contrib.gis.geos import LineString, MultiLineString, Point

from django_osm_locations.api.queries import build_query, found_as_typed, fuzzy_clause
from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
    Command as Denorm,
)
from django_osm_locations.models import Address, Street
from django_osm_locations.search.indexes import INDEXES, postal_names


def a_street(name, place, postal=(), pk=1):
    return Street(id=pk, name=name, slug=name.lower().replace(' ', '-'),
                  lines=MultiLineString(LineString((0, 0), (0.1, 0.1))), center=Point(0.05, 0.05),
                  place=[[place, place.lower()]], postal_names=list(postal), bbox=[])


def an_address(settlement, place):
    return Address(id=1, name='Lehigh Avenue 12', slug='lehigh-avenue-12', house_number='12',
                   street_name='Lehigh Avenue', settlement_name=settlement,
                   center=Point(0.05, 0.05), street=[['Lehigh Avenue', 'lehigh-avenue']],
                   place=[[place, place.lower()]], bbox=[])


class TestTheNamesKept:
    def test_a_town_it_is_not_in(self):
        assert postal_names(['Buffalo'], ['Lehigh Avenue', 'Lackawanna', 'Erie County']) == ['Buffalo']

    def test_not_the_town_it_is_in(self):
        assert postal_names(['Buffalo'], ['Elm Street', 'Buffalo', 'Erie County']) is None

    def test_compared_as_typed(self):
        assert postal_names(['BIALYSTOK', 'Białystok '], ['Lipowa', 'Białystok']) is None

    def test_each_once_in_its_order(self):
        assert postal_names(['Buffalo', 'Depew', 'Buffalo', ''], ['Cheektowaga']) == ['Buffalo', 'Depew']

    def test_none_given(self):
        assert postal_names(None, ['Lackawanna']) is None


class TestTheDocument:
    def test_a_street_has_the_towns_its_houses_name(self):
        doc = INDEXES['streets'].document(a_street('Lehigh Avenue', 'Lackawanna', ['Buffalo']))
        assert doc['postal_names'] == ['Buffalo']
        assert [entry['name'] for entry in doc['ancestry']] == ['Lackawanna']

    def test_a_street_in_the_town_has_nothing_to_add(self):
        doc = INDEXES['streets'].document(a_street('Elm Street', 'Buffalo', ['Buffalo']))
        assert doc['postal_names'] is None

    def test_an_address_has_its_own(self):
        doc = INDEXES['addresses'].document(an_address('Buffalo', 'Lackawanna'))
        assert doc['postal_names'] == ['Buffalo']
        assert doc['settlement_name'] == 'Buffalo'

    def test_an_address_naming_its_place_or_nothing(self):
        assert INDEXES['addresses'].document(an_address('Lackawanna', 'Lackawanna'))['postal_names'] is None
        assert INDEXES['addresses'].document(an_address('', 'Lackawanna'))['postal_names'] is None

    def test_searched_as_the_ancestry_is(self):
        for index in ('streets', 'addresses'):
            mapping = INDEXES[index].properties['postal_names']
            assert mapping['analyzer'] == 'location_prefix'
            assert 'words' in mapping['fields']

    def test_no_other_index_has_them(self):
        for index in ('countries', 'country-subareas', 'places', 'place-subareas'):
            assert 'postal_names' not in INDEXES[index].properties


class TestTheQuery:
    def test_every_word_may_be_found_among_them(self):
        match = build_query(q='Lehigh Avenue Buffalo')['bool']['must'][0]['multi_match']
        assert 'postal_names' in match['fields']

    def test_below_the_ancestry_when_found_whole(self):
        words = build_query(q='Lehigh Avenue Buffalo')['bool']['should'][1]['multi_match']
        assert 'postal_names.words^0.5' in words['fields']
        assert 'ancestry_names.words' in words['fields']

    def test_and_misspelt(self):
        fields = [f for clause in fuzzy_clause('Bufalo')['bool']['should']
                  for f in clause['multi_match']['fields']]
        assert 'postal_names' in fields
        assert 'postal_names.words^0.5' in fields

    def test_the_town_typed_is_no_typo(self):
        source = {'name': 'Lehigh Avenue', 'ancestry': [{'name': 'Lackawanna'}],
                  'postal_names': ['Buffalo']}
        assert found_as_typed('Lehigh Avenue Buffalo', source)


@pytest.mark.django_db
class TestTheRecalculation:
    def street(self, name, merged=False):
        return Street.objects.create(name=name, slug=name.lower().replace(' ', '-'),
                                     lines=MultiLineString(LineString((0, 0), (0.1, 0.1))),
                                     is_merged=merged)

    def houses(self, street, settlement, count, merged=False):
        for number in range(count):
            Address.objects.create(name='{} {}'.format(street.name, number), house_number=str(number),
                                   center=Point(0.05, 0.05), settlement_name=settlement,
                                   street=[[street.name, street.slug]], is_merged=merged)

    def test_the_most_named_first_and_no_more_than_three(self):
        lehigh = self.street('Lehigh Avenue')
        for town, count in (('Lackawanna', 2), ('Buffalo', 5), ('Depew', 3), ('Sloan', 2)):
            self.houses(lehigh, town, count)
        Denorm.update_street_postal_names()
        lehigh.refresh_from_db()
        assert lehigh.postal_names == ['Buffalo', 'Depew', 'Lackawanna']

    def test_one_house_may_be_a_typo(self):
        lehigh = self.street('Lehigh Avenue')
        self.houses(lehigh, 'Buffalo', 2)
        self.houses(lehigh, 'Bufalo', 1)
        Denorm.update_street_postal_names()
        lehigh.refresh_from_db()
        assert lehigh.postal_names == ['Buffalo']

    def test_a_merged_house_or_street_counts_for_nothing(self):
        lehigh, twin = self.street('Lehigh Avenue'), self.street('Basswood Drive', merged=True)
        self.houses(lehigh, 'Buffalo', 3, merged=True)
        self.houses(twin, 'Buffalo', 3)
        Denorm.update_street_postal_names()
        lehigh.refresh_from_db()
        twin.refresh_from_db()
        assert lehigh.postal_names == []
        assert twin.postal_names == []

    def test_run_again_it_forgets_what_is_gone(self):
        lehigh = self.street('Lehigh Avenue')
        Street.objects.filter(pk=lehigh.pk).update(postal_names=['Buffalo'])
        self.houses(lehigh, '', 3)
        Denorm.update_street_postal_names()
        lehigh.refresh_from_db()
        assert lehigh.postal_names == []

    def test_a_step_of_the_recalculation(self):
        import inspect

        from django_osm_locations.management.commands import locations_recalculate_all

        source = inspect.getsource(locations_recalculate_all.Command._walk)
        assert source.index('merge_repeated_houses') < source.index('update_street_postal_names') \
            < source.index('update_address_slugs')
