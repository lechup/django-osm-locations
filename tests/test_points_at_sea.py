"""
A place whose point stands in the sea.

Borders are clipped to the coastline, and the push-down asks which borders
contain a row's centre, so a village drawn at the quay's edge was inside no
border at all: no country, and so in no pack. Port Bannatyne, on Bute, is 27m
off the land; across 43 countries 79 of 82 such points were in no pack.
"""
import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon
from django.core.management import call_command
from django.db import connection

from django_osm_locations.management.commands.locations_clip_borders_to_land import (
    Command as Clip,
)
from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
    Command as Denorm,
)
from django_osm_locations.models import Country, CountrySubarea, Place, PlaceSubarea
from django_osm_locations.utils.recalc_scope import RecalcScope

LAND = 'test_sea_points_land'

#: the shore, west to east: land is south of it
SHORE = 50.8


def box(x0, x1, y0=50.0, y1=51.0):
    return MultiPolygon(Polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))))


@pytest.fixture
def coast(settings):
    with connection.cursor() as cursor:
        cursor.execute('DROP TABLE IF EXISTS "{0}"; DROP TABLE IF EXISTS "{0}_subdivided"'.format(LAND))
        # land runs east past the last country, to a shore no country owns
        cursor.execute(
            'CREATE TABLE "{}" AS SELECT ST_GeomFromText('
            "'POLYGON((18 49, 23 49, 23 {s}, 18 {s}, 18 49))', 4326) AS geom".format(LAND, s=SHORE))
    settings.LOCATIONS_LAND_POLYGONS_TABLE = LAND
    west = Country.objects.create(name='Westland', slug='westland', iso2='W1', iso3='WS1',
                                  un=931, border=box(19.0, 20.0))
    east = Country.objects.create(name='Eastland', slug='eastland', iso2='E1', iso3='ES1',
                                  un=932, border=box(20.0, 21.0))
    CountrySubarea.objects.create(name='Coast County', slug='coast-county', admin_level=6,
                                  border=box(19.0, 20.0), countrysubarea=[])
    Place.objects.create(name='Harbourtown', slug='harbourtown', border=box(19.2, 19.8, 50.5),
                         country=[], countrysubarea=[], place=[])
    Clip().handle(types=[], table=None, resubdivide=False, dry_run=False, country=None)
    yield west, east
    RecalcScope.clear()
    with connection.cursor() as cursor:
        cursor.execute('DROP TABLE IF EXISTS "{0}"; DROP TABLE IF EXISTS "{0}_subdivided"'.format(LAND))


def place(name, lon, lat):
    return Place.objects.create(name=name, slug=name.lower().replace(' ', '-'), center=Point(lon, lat),
                                country=[], countrysubarea=[], place=[])


def recalculate(*types):
    call_command('locations_recalculate_denormalized_fields', *types, no_search_vector=True)


def ancestry(row):
    row.refresh_from_db()
    return row.country, row.countrysubarea, row.place


@pytest.mark.django_db(transaction=True)
class TestAPointJustOffTheShore:
    def test_it_takes_the_country_and_everything_else_of_the_land_it_is_off(self, coast):
        quay = place('Quayside', 19.5, SHORE + 0.0003)  # 33m out
        recalculate()
        assert ancestry(quay) == ([['Westland', 'westland']], [['Coast County', 'coast-county']],
                                  [['Harbourtown', 'harbourtown']])

    def test_a_district_too(self, coast):
        cove = PlaceSubarea.objects.create(name='The Cove', slug='the-cove', center=Point(19.3, SHORE + 0.0005),
                                           country=[], countrysubarea=[], place=[])
        recalculate()
        cove.refresh_from_db()
        assert cove.country == [['Westland', 'westland']]
        assert cove.place == [['Harbourtown', 'harbourtown']]

    def test_off_the_border_between_two_countries_by_the_land_it_is_off(self, coast):
        """Every level from the one point: no county of the country next door."""
        west_rock = place('West Rock', 19.9998, SHORE + 0.0003)
        east_rock = place('East Rock', 20.0002, SHORE + 0.0003)
        recalculate()
        assert ancestry(west_rock)[:2] == ([['Westland', 'westland']], [['Coast County', 'coast-county']])
        assert ancestry(east_rock)[:2] == ([['Eastland', 'eastland']], [])

    def test_a_point_on_land_is_left_to_the_push_down(self, coast):
        village = place('Inland', 19.5, 50.6)
        recalculate()
        assert ancestry(village)[0] == [['Westland', 'westland']]
        assert Denorm.at_sea is None  # the run forgets its points at sea


@pytest.mark.django_db(transaction=True)
class TestBordersTheClipLeftAsTheyWere:
    """
    The clip rewrites a border only when cutting it changed it enough, so a
    coastal border can keep its own coast, or still reach over the water.
    """

    def test_a_coast_a_few_metres_inland_of_the_land_still_places(self, coast):
        # drawn along the coastline, 5m inland of the simplified land
        gemeinde = CountrySubarea.objects.create(
            name='Strandgemeinde', slug='strandgemeinde', admin_level=8,
            border=box(19.0, 20.0, y1=SHORE - 0.00005), countrysubarea=[])
        quay = place('Kai', 19.1, SHORE + 0.0003)
        recalculate()
        assert ancestry(quay)[1] == [['Coast County', 'coast-county'],
                                     [gemeinde.name, gemeinde.slug]]

    def test_a_towns_too(self, coast):
        shoreton = Place.objects.create(name='Shoreton', slug='shoreton', border=box(19.0, 19.1, 50.5, SHORE - 0.00005),
                                        country=[], countrysubarea=[], place=[])
        jetty = PlaceSubarea.objects.create(name='Jetty', slug='jetty', center=Point(19.05, SHORE + 0.0003),
                                            country=[], countrysubarea=[], place=[])
        recalculate()
        jetty.refresh_from_db()
        assert jetty.place == [[shoreton.name, shoreton.slug]]

    def test_a_centre_in_a_border_over_the_water_takes_that_borders_country(self, coast):
        """
        The whole of an ancestry comes from one point: the levels the
        channel's border does not answer are not taken from the bank, which
        could be the other bank of an estuary. The country, which no border
        around the row gives, is the channel's own.
        """
        channel = CountrySubarea.objects.create(
            name='Channel', slug='channel', admin_level=8,
            border=box(19.4, 19.6, y1=SHORE + 0.0005), countrysubarea=[])
        buoy = place('Buoy', 19.5, SHORE + 0.0003)
        recalculate()
        assert ancestry(buoy) == ([['Westland', 'westland']], [[channel.name, channel.slug]], [])


@pytest.mark.django_db(transaction=True)
class TestAPlaceIsWhatContainsThePointOnLand:
    def test_a_town_a_few_metres_along_the_coast_is_not_it(self, coast):
        # 7m east of Harbourtown's edge: the county covers the land, the town does not
        hamlet = place('Next Cove', 19.8001, SHORE + 0.0003)
        recalculate()
        assert ancestry(hamlet) == ([['Westland', 'westland']], [['Coast County', 'coast-county']], [])


@pytest.mark.django_db(transaction=True)
class TestWhatIsLeftAtSea:
    def test_beyond_reach(self, coast):
        far = place('Far Out', 19.5, SHORE + 0.06)  # 6.7km
        recalculate()
        assert ancestry(far) == ([], [], [])

    def test_off_a_shore_no_country_owns(self, coast):
        """
        The nearest land, not the nearest border: off the neighbour's shore,
        7m past Eastland's last border, the nearest border is Eastland's but
        the land is the neighbour's -- the Swedish hamlet off Helsingborg,
        nearer to Denmark's border than to any other a Danish database holds.
        """
        foreign = place('Foreign Bay', 21.0001, SHORE + 0.0003)
        recalculate()
        assert ancestry(foreign) == ([], [], [])

    def test_a_scoped_run_places_by_its_own_country_alone(self, coast):
        west, _ = coast
        RecalcScope.country = west  # the clause alone; the scope's table is not needed for it
        try:
            assert 'k.id = {}'.format(west.id) in ''.join(Denorm.get_sql_for_points_at_sea('place', 'tiles'))
            assert 'anc.id = {}'.format(west.id) in Denorm.get_sql_for_update_denorm_fields_at_sea(
                'place', 'country', Country)
        finally:
            RecalcScope.country = None


@pytest.mark.django_db
class TestWithoutLand:
    def test_no_tiles_no_sea(self, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = None
        assert Denorm.find_points_at_sea() is None

    def test_a_missing_table_is_no_sea_either(self, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = 'no_such_land'
        assert Denorm.find_points_at_sea() is None


class TestTheSql:
    def statements(self):
        return Denorm.get_sql_for_points_at_sea('place', 'tiles')

    def test_only_point_rows_off_the_land_are_listed(self):
        listing = self.statements()[0]
        assert 't.border IS NULL' in listing
        assert 'NOT EXISTS (SELECT 1 FROM "tiles" l' in listing

    def test_the_rows_at_sea_are_fenced_off_before_the_costly_tests(self):
        for statement in self.statements()[1:3]:
            assert 'OFFSET 0' in statement

    def test_a_row_inside_any_border_is_marked(self):
        marking = self.statements()[1]
        for table in ('locations_country', 'locations_countrysubarea', 'locations_place',
                      'locations_placesubarea'):
            assert 'FROM "{}" b'.format(table) in marking

    def test_the_reach_and_the_step_are_metres(self):
        placing = self.statements()[2]
        assert 'ST_DWithin(c.shore::geography, t.center::geography, 5000)' in placing
        assert 'ST_Project(c.shore::geography, {}'.format(Denorm.INLAND_METRES) in placing
        assert Denorm.SEA_REACH_METRES == 5000

    def test_the_step_inland_passes_the_coastlines_simplification(self):
        from django_osm_locations.management.commands.locations_clip_borders_to_land import (
            SIMPLIFY_DEGREES,
        )
        assert Denorm.INLAND_METRES == round(2 * SIMPLIFY_DEGREES * 111320) == 22
        assert Denorm.EDGE_METRES < 1

    def test_every_level_is_by_containment(self):
        for field, ancestor in (('country', Country), ('countrysubarea', CountrySubarea),
                                ('place', Place), ('placesubarea', PlaceSubarea)):
            sql = Denorm.get_sql_for_update_denorm_fields_at_sea('placesubarea', field, ancestor)
            assert 'ST_Intersects(anc.border, s.point)' in sql
            assert 'ST_DWithin' not in sql

    def test_it_filters_as_the_push_down_does(self):
        sql = Denorm.get_sql_for_update_denorm_fields_at_sea('place', 'place', Place)
        assert 'NOT anc.is_merged' in sql
        assert 'anc.id <> d2.id' in sql

    def test_the_country_in_a_border_is_the_smallest_borders(self):
        sql = Denorm.get_sql_for_country_at_sea('place')
        assert 'ORDER BY x.area ASC NULLS LAST' in sql
        assert sql.count('UNION ALL') == len(Denorm.HOLDERS) - 1

    def test_the_levels_that_can_be_at_sea(self):
        assert Denorm.AT_SEA == (Place, PlaceSubarea)
