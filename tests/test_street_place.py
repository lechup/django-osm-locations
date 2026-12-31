"""
Streets that fall inside no place.

A street gets a place from the point-in-polygon pass only if it lies inside
one's border, and 771,253 of the live Polish and British streets lie inside
none -- rural roads, trunk roads between towns. They keep their country and
country subarea, so they remain findable, but they have no town in their
ancestry and nothing to qualify a duplicate slug against.
"""
import pytest

from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
    Command as Denorm,
)


class TestNearestPlaceSql:
    def test_only_streets_without_a_place_are_touched(self):
        sql = Denorm.get_sql_for_street_place_field()
        assert 'array_length(s2.place, 1) IS NULL' in sql

    def test_it_uses_the_knn_operator(self):
        """`<->` walks the GiST index; ORDER BY ST_Distance would scan."""
        assert 'ORDER BY center <-> s2.center' in Denorm.get_sql_for_street_place_field()

    def test_it_is_one_statement_not_a_loop(self):
        """
        The Python version did a query and a save() per street -- about three
        rows a second, some seventy hours for the streets that need it, which
        is presumably why it was written and never called.
        """
        sql = Denorm.get_sql_for_street_place_field()
        assert sql.count('UPDATE') == 1
        assert 'CROSS JOIN LATERAL' in sql

    def test_merged_places_are_not_offered(self):
        """They are duplicates the import already resolved, and unindexed."""
        assert 'NOT is_merged' in Denorm.get_sql_for_street_place_field()

    def test_the_search_is_bounded(self):
        sql = Denorm.get_sql_for_street_place_field()
        assert 'ST_DWithin' in sql

    def test_the_bound_matches_the_radius_used_elsewhere(self):
        """Place.near_bbox already reaches 25km."""
        assert Denorm.NEAREST_PLACE_KM == 25


class TestItIsActuallyCalled:
    def test_the_pass_runs_after_the_arrays_are_cleaned(self, monkeypatch):
        """
        Only meaningful once every place has been pushed down and the
        placeholder element stripped -- and it was never called at all before.
        """
        calls = []
        monkeypatch.setattr(Denorm, 'clean_denorm_fields_before_update',
                            classmethod(lambda cls: calls.append('clean_before')))
        monkeypatch.setattr(Denorm, 'update_denorm_fields_for_model_class',
                            classmethod(lambda cls, model, **kwargs: None))
        monkeypatch.setattr(Denorm, 'clean_denorm_fields_after_update',
                            classmethod(lambda cls: calls.append('clean_after')))
        monkeypatch.setattr(Denorm, 'update_street_place_field',
                            classmethod(lambda cls: calls.append('street_place')))
        monkeypatch.setattr(Denorm, 'update_search_vector_field',
                            classmethod(lambda cls: None))

        Denorm().handle(types=[], no_clean_before=False, no_clean_after=False,
                        no_search_vector=True, in_the_walk=True)

        assert calls == ['clean_before', 'clean_after', 'street_place']

    def test_it_is_skipped_when_the_caller_cleans_for_itself(self, monkeypatch):
        """The top-down walk cleans once around the whole thing."""
        calls = []
        monkeypatch.setattr(Denorm, 'update_denorm_fields_for_model_class',
                            classmethod(lambda cls, model, **kwargs: None))
        monkeypatch.setattr(Denorm, 'update_street_place_field',
                            classmethod(lambda cls: calls.append('street_place')))
        monkeypatch.setattr(Denorm, 'update_search_vector_field',
                            classmethod(lambda cls: None))

        Denorm().handle(types=[], no_clean_before=True, no_clean_after=True,
                        no_search_vector=True, in_the_walk=True)

        assert calls == []


class TestTheWalkRunsItInTimeToMatter:
    """
    The slug pass qualifies a duplicate street by its place, so attaching the
    strays has to happen before streets are slugged. Running it after the walk
    -- where it first sat -- left 771,321 streets slugged with no place to
    qualify by, and the OSM-id fallback rate unmoved at 27.7% through a
    twelve-hour recalculation.
    """

    def _order(self):
        from unittest import mock

        from django_osm_locations.management.commands.locations_recalculate_all import (
            Command as RecalculateAll,
        )

        order = []
        with mock.patch(
            'django_osm_locations.management.commands.locations_recalculate_all.call_command',
            side_effect=lambda name, *a, **kw: order.append(
                '{}:{}'.format(name.replace('locations_recalculate_', ''), a[0] if a else '')
            ),
        ), mock.patch.object(Denorm, 'clean_denorm_fields_before_update'), \
                mock.patch.object(Denorm, 'inherit_address_ancestry_from_place'), \
                mock.patch.object(Denorm, 'inherit_street_ancestry_from_place'), \
                mock.patch.object(Denorm, 'update_address_street_field'), \
                mock.patch.object(Denorm, 'place_addresses_outside_places'), \
                mock.patch.object(Denorm, 'merge_namesake_streets'), \
                mock.patch.object(Denorm, 'link_addresses_to_streets_in_their_place'), \
                mock.patch.object(Denorm, 'place_addresses_in_their_streets_town'), \
                mock.patch.object(Denorm, 'merge_repeated_houses'), \
                mock.patch.object(Denorm, 'update_street_postal_names'), \
                mock.patch.object(Denorm, 'update_postcodes'), \
                mock.patch.object(Denorm, 'update_address_slugs'), \
                mock.patch.object(Denorm, 'qualify_shared_address_slugs'), \
                mock.patch.object(Denorm, 'clean_denorm_fields_after_update'), \
                mock.patch.object(Denorm, 'update_street_place_field',
                                  side_effect=lambda: order.append('attach')):
            RecalculateAll().handle()
        return order

    def test_it_runs_at_all(self):
        assert 'attach' in self._order()

    def test_it_runs_before_streets_are_slugged(self):
        order = self._order()
        assert order.index('attach') < order.index('slugs:Street')

    def test_it_runs_after_places_have_been_pushed_down(self):
        """There is nothing to be nearest to until places are in the arrays."""
        order = self._order()
        assert order.index('denormalized_fields:Place') < order.index('attach')


class TestItToleratesThePlaceholder:
    def test_an_array_holding_only_the_placeholder_counts_as_empty(self):
        """
        Mid-walk the arrays still carry ['','']; a street with no place looks
        like [['','']] rather than {}.
        """
        sql = Denorm.get_sql_for_street_place_field()
        assert "ARRAY[ARRAY['','']]::varchar[]" in sql


@pytest.mark.django_db(transaction=True)
class TestTheFallbackStaysInTheStreetsCountry:
    """
    A street in no place takes the nearest one, up to 25km away, and then
    inherits that place's country. Near a border the nearest place can be
    across it. The street is placed in a country by its own border first, and
    the fallback looks only within that country.
    """

    @pytest.fixture
    def border(self):
        from django.contrib.gis.geos import (
            LineString, MultiLineString, MultiPolygon, Point, Polygon,
        )

        from django_osm_locations.models import Country, Place, Street

        def box(x0, x1):
            return MultiPolygon(Polygon(((x0, 50.0), (x1, 50.0), (x1, 51.0), (x0, 51.0), (x0, 50.0))))

        # Westland is x < 20, Eastland x >= 20
        Country.objects.create(name='Westland', slug='westland', iso2='W1', iso3='WS1',
                               un=931, border=box(19.0, 20.0))
        Country.objects.create(name='Eastland', slug='eastland', iso2='E1', iso3='ES1',
                               un=932, border=box(20.0, 21.0))
        # a place just across the border, and one further back at home
        Place.objects.create(name='Across', slug='across', center=Point(20.01, 50.5),
                             country=[['Eastland', 'eastland']])
        Place.objects.create(name='Home', slug='home', center=Point(19.90, 50.5),
                             country=[['Westland', 'westland']])
        # a street in Westland, 1.4km from Across and 6.4km from Home
        street = Street.objects.create(
            name='Graniczna', slug='graniczna', country=[], place=[],
            lines=MultiLineString(LineString((19.989, 50.5), (19.991, 50.5))))
        return street

    def test_the_street_takes_a_place_in_its_own_country(self, border):
        from django.db import connection

        with connection.cursor() as cursor:
            for statement in Denorm.SQL_FOR_COUNTRY_TILES:
                cursor.execute(statement)
            cursor.execute(Denorm.get_sql_for_placeless_street_country())
            cursor.execute(Denorm.get_sql_for_street_place_field(),
                           [Denorm.NEAREST_PLACE_KM * 1000])
        border.refresh_from_db()
        assert [list(p) for p in border.place] == [['Home', 'home']]

    def test_and_so_inherits_the_right_country(self, border):
        from django.db import connection

        with connection.cursor() as cursor:
            for statement in Denorm.SQL_FOR_COUNTRY_TILES:
                cursor.execute(statement)
            cursor.execute(Denorm.get_sql_for_placeless_street_country())
            cursor.execute(Denorm.get_sql_for_street_place_field(),
                           [Denorm.NEAREST_PLACE_KM * 1000])
        Denorm.inherit_street_ancestry_from_place()
        border.refresh_from_db()
        assert [list(p) for p in border.country] == [['Westland', 'westland']]

    def test_without_the_country_it_would_have_crossed(self, border):
        """The fixture has to reproduce the bug, or it proves nothing."""
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(Denorm.get_sql_for_street_place_field(),
                           [Denorm.NEAREST_PLACE_KM * 1000])
        border.refresh_from_db()
        assert [list(p) for p in border.place] == [['Across', 'across']]

    @staticmethod
    def on_the_border():
        """A street whose centre is on the line both countries' tiles hold."""
        from django.contrib.gis.geos import LineString, MultiLineString, Point

        from django_osm_locations.models import Street

        return Street.objects.create(
            name='Miedza', slug='miedza', country=[], place=[], center=Point(20.0, 50.6),
            lines=MultiLineString(LineString((19.999, 50.6), (20.001, 50.6))))

    @staticmethod
    def placeless_country():
        from django.db import connection

        with connection.cursor() as cursor:
            for statement in Denorm.SQL_FOR_COUNTRY_TILES:
                cursor.execute(statement)
            cursor.execute(Denorm.get_sql_for_placeless_street_country())

    def test_in_two_countries_tiles_the_lower_id(self, border):
        """The same on every run; its houses take it through the street link."""
        street = self.on_the_border()
        self.placeless_country()
        street.refresh_from_db()
        assert [list(p) for p in street.country] == [['Westland', 'westland']]

    def test_a_scoped_run_its_own(self, border):
        from django_osm_locations.models import Country, Street
        from django_osm_locations.utils.recalc_scope import RecalcScope

        street = self.on_the_border()
        RecalcScope.build(Country.objects.get(slug='eastland'), [Street])
        try:
            self.placeless_country()
        finally:
            RecalcScope.clear()
        street.refresh_from_db()
        assert [list(p) for p in street.country] == [['Eastland', 'eastland']]

    def test_a_street_that_already_has_a_place_is_not_tested(self, border):
        """The containment test is for the placeless ones only."""
        from django.db import connection

        from django_osm_locations.models import Street

        Street.objects.filter(pk=border.pk).update(place=[['Home', 'home']])
        with connection.cursor() as cursor:
            for statement in Denorm.SQL_FOR_COUNTRY_TILES:
                cursor.execute(statement)
            cursor.execute(Denorm.get_sql_for_placeless_street_country())
            assert cursor.rowcount == 0
