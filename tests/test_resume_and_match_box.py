"""
Resuming a recalculation, and matching by place before matching by name.

The settlement step matched addresses to streets by name first, which pairs
each street with every address of that name in the country -- 393 million
pairs for Polna alone, 5.7 billion planner cost units for the step against
27.9 million once a small box narrows it through the GiST index. Killing it to
swap the query in used to mean repeating two hours of phases that had already
committed; --from resumes on the same code path instead.
"""
import math
from unittest import mock

import pytest
from django.core.management.base import CommandError

from django_osm_locations.management.commands.locations_recalculate_all import (
    Command as RecalculateAll,
)
from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
    Command as Denorm,
)

EFFECTFUL = (
    'clean_denorm_fields_before_update', 'update_street_place_field',
    'inherit_street_ancestry_from_place', 'inherit_address_ancestry_from_place',
    'merge_namesake_streets',
    'update_address_street_field', 'place_addresses_outside_places',
    'link_addresses_to_streets_in_their_place', 'place_addresses_in_their_streets_town',
    'merge_repeated_houses',
    'update_street_postal_names',
    'update_postcodes',
    'clean_denorm_fields_after_update',
    'update_address_slugs', 'qualify_shared_address_slugs',
)


def run(**options):
    """Run the walk with every side effect replaced by a recorder."""
    called = []
    patches = [mock.patch(
        'django_osm_locations.management.commands.locations_recalculate_all.call_command',
        side_effect=lambda name, *a, **kw: called.append(
            '{}:{}'.format(name.replace('locations_recalculate_', ''), a[0] if a else '')),
    )]
    for name in EFFECTFUL:
        patches.append(mock.patch.object(
            Denorm, name, side_effect=lambda n=name: called.append(n)))
    command = RecalculateAll()
    command.report_write_amplification = lambda: None
    for p in patches:
        p.start()
    try:
        command.handle(**options)
    finally:
        for p in patches:
            p.stop()
    return called


class TestResuming:
    def test_everything_runs_without_it(self):
        called = run()
        assert called[0] == 'areas_and_lengths:'
        assert 'clean_denorm_fields_before_update' in called

    def test_earlier_phases_are_skipped(self):
        called = run(start_from='streets without a place')
        assert 'areas_and_lengths:' not in called
        assert 'clean_denorm_fields_before_update' not in called, (
            'cleaning would wipe everything the skipped phases committed')
        assert called[0] == 'update_street_place_field'

    def test_everything_after_the_phase_still_runs_in_order(self):
        full = run()
        resumed = run(start_from='streets without a place')
        assert resumed == full[full.index('update_street_place_field'):]

    def test_a_phase_inside_the_level_loop_can_be_named(self):
        called = run(start_from='slugs: Street')
        assert called[0] == 'slugs:Street'

    def test_a_name_that_matches_nothing_is_an_error(self):
        """A typo must not quietly skip every phase and report success."""
        with pytest.raises(CommandError, match='No phase called'):
            run(start_from='streets without a plcae')


class TestTheMatchBox:
    def test_both_name_matches_look_in_the_box_first(self):
        for sql, name_match in (
                (Denorm.get_sql_for_street_settlement_from_addresses(), 'a.street_name = st.name'),
                (Denorm.get_sql_for_address_street_link(), 'name = a2.street_name')):
            assert 'ST_Expand' in sql and name_match in sql
            assert sql.index('ST_Expand') < sql.index(name_match)

    def test_the_box_adds_no_parameter(self):
        """
        The box is formatted in, the distances stay bound: the link's one, and
        the vote's two, the address's and the settlement's reach. psycopg2
        counts placeholders across the whole string, comments included.
        """
        assert Denorm.get_sql_for_street_settlement_from_addresses().count('%s') == 2
        assert Denorm.get_sql_for_address_street_link().count('%s') == 1

    @pytest.mark.parametrize('latitude', [0, 45, 55, 60, 71])
    def test_the_box_never_drops_a_match_within_the_radius(self, latitude):
        """
        The box must hold ADDRESS_MATCH_METRES in every direction at every
        latitude this package imports, up to the top of Norway.
        """
        metres_per_degree_lat = 111_320
        metres_per_degree_lon = 111_320 * math.cos(math.radians(latitude))
        box = Denorm.MATCH_BOX_DEGREES
        assert box * metres_per_degree_lat > Denorm.ADDRESS_MATCH_METRES
        assert box * metres_per_degree_lon > Denorm.ADDRESS_MATCH_METRES


class TestThePlaceIsFoundByName:
    """
    A 1% sample of the settlement step took 6m07s with no index on place names
    and 22s with one -- every addressed street looks up the nearest place of
    the name its addresses give.
    """

    def test_place_names_are_indexed(self):
        from django_osm_locations.models import Place

        indexed = [tuple(index.fields) for index in Place._meta.indexes]
        assert ('name',) in indexed

    def test_the_lookup_orders_by_distance_not_the_knn_operator(self):
        sql = Denorm.get_sql_for_street_settlement_from_addresses()
        lookup = sql[sql.index('CROSS JOIN LATERAL'):]
        assert 'ST_Distance(p.center::geography, st2.center::geography), p.id' in lookup
        assert '<->' not in lookup

    def test_the_comment_keeps_the_placeholder_count(self):
        """The SQL carries comments now, and psycopg2 counts placeholders in them."""
        sql = Denorm.get_sql_for_street_settlement_from_addresses()
        assert sql.count('%s') == 2
        assert sql.count('%') == 2
