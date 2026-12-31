"""
A place whose point stands in the sea.

Borders are clipped to the coastline, and the push-down asks which borders
contain a row's centre, so a village drawn at the quay's edge was inside no
border at all: no country, and so in no pack. Port Bannatyne, on Bute, is 27m
off the land; across 43 countries 79 of 82 such points were in no pack.
"""
from unittest import mock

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


def square(x0, x1, y0, y1):
    return 'POLYGON(({0} {2}, {1} {2}, {1} {3}, {0} {3}, {0} {2}))'.format(x0, x1, y0, y1)


@pytest.fixture
def coast(settings, request):
    """
    Westland and Eastland side by side on a coast running east past them, to
    land no country owns. Parametrized, it takes other land (base), more land
    (land), both WKT polygons, and a function adding borders before the clip.
    """
    extra = getattr(request, 'param', {})
    with connection.cursor() as cursor:
        cursor.execute('DROP TABLE IF EXISTS "{0}"; DROP TABLE IF EXISTS "{0}_subdivided"'.format(LAND))
        cursor.execute('CREATE TABLE "{}" (geom geometry(Polygon, 4326))'.format(LAND))
        for polygon in list(extra.get('base', [square(18, 23, 49, SHORE)])) + list(extra.get('land', ())):
            cursor.execute('INSERT INTO "{}" VALUES (ST_GeomFromText(%s, 4326))'.format(LAND), [polygon])
    settings.LOCATIONS_LAND_POLYGONS_TABLE = LAND
    west = Country.objects.create(name='Westland', slug='westland', iso2='W1', iso3='WS1',
                                  un=931, border=box(19.0, 20.0))
    east = Country.objects.create(name='Eastland', slug='eastland', iso2='E1', iso3='ES1',
                                  un=932, border=box(20.0, 21.0))
    CountrySubarea.objects.create(name='Coast County', slug='coast-county', admin_level=6,
                                  border=box(19.0, 20.0), countrysubarea=[])
    Place.objects.create(name='Harbourtown', slug='harbourtown', border=box(19.2, 19.8, 50.5),
                         country=[], countrysubarea=[], place=[])
    extra.get('borders', lambda: None)()
    Clip().handle(types=[], table=None, resubdivide=False, dry_run=False, country=None)
    yield west, east
    RecalcScope.clear()
    with connection.cursor() as cursor:
        cursor.execute('DROP TABLE IF EXISTS "{0}"; DROP TABLE IF EXISTS "{0}_subdivided"'.format(LAND))


def place(name, lon, lat):
    return Place.objects.create(name=name, slug=name.lower().replace(' ', '-'), center=Point(lon, lat),
                                country=[], countrysubarea=[], place=[])


def bordered(model, name, polygon, **kwargs):
    return model.objects.create(name=name, slug=name.lower().replace(' ', '-'),
                                border=MultiPolygon(Polygon.from_ewkt('SRID=4326;' + polygon)), **kwargs)


def recalculate(*types):
    # as the walk runs it: on its own the command is refused
    call_command('locations_recalculate_denormalized_fields', *types, no_search_vector=True,
                 in_the_walk=True)


def ancestry(row):
    row.refresh_from_db()
    return row.country, row.countrysubarea, row.place


WESTLAND = [['Westland', 'westland']]
COUNTY = [['Coast County', 'coast-county']]
HARBOURTOWN = [['Harbourtown', 'harbourtown']]


@pytest.mark.django_db(transaction=True)
class TestAPointJustOffTheShore:
    def test_it_takes_the_country_and_everything_else_of_the_land_it_is_off(self, coast):
        quay = place('Quayside', 19.5, SHORE + 0.0003)  # 33m out
        recalculate()
        assert ancestry(quay) == (WESTLAND, COUNTY, HARBOURTOWN)

    def test_a_district_too(self, coast):
        cove = PlaceSubarea.objects.create(name='The Cove', slug='the-cove', center=Point(19.3, SHORE + 0.0005),
                                           country=[], countrysubarea=[], place=[])
        recalculate()
        cove.refresh_from_db()
        assert cove.country == WESTLAND
        assert cove.place == HARBOURTOWN

    def test_off_the_border_between_two_countries_by_the_land_it_is_off(self, coast):
        """Every level from the one point: no county of the country next door."""
        west_rock = place('West Rock', 19.9998, SHORE + 0.0003)
        east_rock = place('East Rock', 20.0002, SHORE + 0.0003)
        recalculate()
        assert ancestry(west_rock)[:2] == (WESTLAND, COUNTY)
        assert ancestry(east_rock)[:2] == ([['Eastland', 'eastland']], [])

    def test_a_point_on_land_is_left_to_the_push_down(self, coast):
        village = place('Inland', 19.5, 50.6)
        recalculate()
        assert ancestry(village)[0] == WESTLAND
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
        assert ancestry(quay)[1] == COUNTY + [[gemeinde.name, gemeinde.slug]]

    def test_a_towns_too(self, coast):
        shoreton = Place.objects.create(name='Shoreton', slug='shoreton', border=box(19.0, 19.1, 50.5, SHORE - 0.00005),
                                        country=[], countrysubarea=[], place=[])
        jetty = PlaceSubarea.objects.create(name='Jetty', slug='jetty', center=Point(19.05, SHORE + 0.0003),
                                            country=[], countrysubarea=[], place=[])
        recalculate()
        jetty.refresh_from_db()
        assert jetty.place == [[shoreton.name, shoreton.slug]]

    def test_a_centre_in_a_border_over_the_water_keeps_it_and_gains_the_rest(self, coast):
        """
        The channel's border reaches over the water, so the buoy is in it;
        the point on land is in it too, and adds the country, the county and
        the town, which the clip cut back to the shore.
        """
        channel = CountrySubarea.objects.create(
            name='Channel', slug='channel', admin_level=8,
            border=box(19.4, 19.6, y1=SHORE + 0.0005), countrysubarea=[])
        buoy = place('Buoy', 19.5, SHORE + 0.0003)
        recalculate()
        assert ancestry(buoy) == (WESTLAND, COUNTY + [[channel.name, channel.slug]], HARBOURTOWN)

    def test_a_point_on_land_outside_that_border_does_not_place(self, coast):
        """The bank the buoy is not in is not taken for it: it keeps what the push-down gave."""
        CountrySubarea.objects.create(
            name='Fairway', slug='fairway', admin_level=8,
            border=box(19.4, 19.6, SHORE + 0.0001, SHORE + 0.0005), countrysubarea=[])
        buoy = place('Buoy', 19.5, SHORE + 0.0003)
        recalculate()
        assert ancestry(buoy) == ([], [['Fairway', 'fairway']], [])

    @pytest.mark.parametrize('coast', [
        {'land': [square(19.4, 19.6, SHORE + 0.0007, SHORE + 0.002)]},  # the far bank, a tile of its own
        {'base': [  # the far bank an arm of the same land, one tile
            'POLYGON((18 49, 23 49, 23 {s}, 19.61 {s}, 19.61 {n}, 19.4 {n}, 19.4 {f}, 19.6 {f}, 19.6 {s},'
            ' 18 {s}, 18 49))'.format(s=SHORE, f=SHORE + 0.0007, n=SHORE + 0.002)]},
    ], indirect=True, ids=['two tiles', 'one tile'])
    def test_the_near_bank_outside_that_border_is_passed_over_for_its_own(self, coast):
        """
        The hamlet is in Southbank's border, which reaches over the estuary;
        the far bank is 22m off and not in it, its own bank 55m off.
        """
        CountrySubarea.objects.create(
            name='Southbank', slug='southbank', admin_level=8,
            border=box(19.0, 20.0, y1=SHORE + 0.0006), countrysubarea=[])
        hamlet = place('Estuary Hamlet', 19.5, SHORE + 0.0005)
        recalculate()
        # Southbank first: reaching over the water, it is the larger
        assert ancestry(hamlet) == (WESTLAND, [['Southbank', 'southbank']] + COUNTY, HARBOURTOWN)

    @pytest.mark.parametrize('coast', [{
        'land': [square(22.0, 22.01, SHORE + 0.0008, SHORE + 0.002)],  # an isle off the land no country owns
    }], indirect=True)
    def test_a_shore_only_its_deep_point_owns_is_passed_over_too(self, coast):
        """
        Farland's border keeps its own coast 5m inland, so on the shore
        south of the buoy only the point 22m in is Farland's, and that one
        is outside the buoy field the buoy is in: the isle north of it is
        Farland's and in the field.
        """
        Country.objects.create(name='Farland', slug='farland', iso2='F9', iso3='FA9', un=938, border=MultiPolygon(
            box(21.5, 22.5, 50.0, SHORE - 0.00005)[0], box(21.99, 22.02, SHORE + 0.0007, SHORE + 0.003)[0]))
        CountrySubarea.objects.create(name='Buoy Field', slug='buoy-field', admin_level=8,
                                      border=box(21.9, 22.1, SHORE + 0.0001, SHORE + 0.0025), countrysubarea=[])
        buoy = place('Field Buoy', 22.005, SHORE + 0.0003)  # 33m off the land, 55m off the isle
        recalculate()
        assert ancestry(buoy)[:2] == ([['Farland', 'farland']], [['Buoy Field', 'buoy-field']])

    def test_a_place_in_a_district_only_is_placed_by_the_land(self, coast):
        """A district is not pushed onto a place, so for a place it is no border at all."""
        PlaceSubarea.objects.create(name='Harbour District', slug='harbour-district',
                                    border=box(19.45, 19.55, y1=SHORE + 0.0005),
                                    country=[], countrysubarea=[], place=[])
        hamlet = place('Moorings', 19.5, SHORE + 0.0003)
        recalculate()
        assert ancestry(hamlet) == (WESTLAND, COUNTY, HARBOURTOWN)


BREAKWATER = square(19.45, 19.55, SHORE + 0.00005, SHORE + 0.00015)  # 11m wide, 5m off the shore


@pytest.mark.django_db(transaction=True)
class TestTheStepInland:
    @pytest.mark.parametrize('coast', [{
        'land': [BREAKWATER],
        'borders': lambda: bordered(Place, 'Quay', square(19.45, 19.55, 50.7, SHORE),
                                    country=[], countrysubarea=[], place=[]),
    }], indirect=True)
    def test_does_not_cross_the_water_to_the_next_land(self, coast):
        """22m in from the breakwater is across its 5m gap, on the quay beyond."""
        harbour = place('Boat Harbour', 19.5, SHORE + 0.0004)  # 28m off the breakwater
        recalculate()
        assert ancestry(harbour) == (WESTLAND, COUNTY, HARBOURTOWN)

    @pytest.mark.parametrize('coast', [{
        'land': [BREAKWATER],
        'borders': lambda: bordered(Place, 'Mole', BREAKWATER, country=[], countrysubarea=[], place=[]),
    }], indirect=True)
    def test_stays_inside_what_the_shore_is_in(self, coast):
        harbour = place('Boat Harbour', 19.5, SHORE + 0.0004)
        recalculate()
        assert ancestry(harbour)[2] == HARBOURTOWN + [['Mole', 'mole']]


    @pytest.mark.parametrize('coast', [{
        # the land in two tiles, the seam 13m inland of the shore
        'base': [square(18, 23, SHORE - 0.00012, SHORE), square(18, 23, 49, SHORE - 0.00012)],
    }], indirect=True)
    def test_crosses_the_seam_between_two_tiles_of_one_land(self, coast):
        gemeinde = CountrySubarea.objects.create(
            name='Strandgemeinde', slug='strandgemeinde', admin_level=8,
            border=box(19.0, 20.0, y1=SHORE - 0.00005), countrysubarea=[])
        quay = place('Kai', 19.1, SHORE + 0.0003)
        recalculate()
        assert ancestry(quay)[1] == COUNTY + [[gemeinde.name, gemeinde.slug]]

    @pytest.mark.parametrize('coast', [{
        # a spit 35m wide at the shore and 222m long, to a tip of 9 degrees
        'land': ['POLYGON((19.5 {s}, 19.5005 {s}, 19.50025 {t}, 19.5 {s}))'.format(s=SHORE, t=SHORE + 0.002)],
    }], indirect=True)
    def test_off_the_tip_of_a_spit_by_the_tip(self, coast):
        """50m off the tip, 60 degrees off its line: on from the tip is water."""
        buoy = place('Spit Buoy', 19.50086, SHORE + 0.002225)
        recalculate()
        assert ancestry(buoy) == (WESTLAND, COUNTY, HARBOURTOWN)


# Nine pieces of land nearer to the reef than the isle is, in degrees, and
# all further in metres: at 51 degrees north a degree east is 0.63 of one north.
ISLETS = [square(19.4990 + i * 0.0003, 19.4992 + i * 0.0003, SHORE + 0.0001, SHORE + 0.0003) for i in range(8)]
ISLE = square(19.505, 19.515, SHORE + 0.003, SHORE + 0.005)


@pytest.mark.django_db(transaction=True)
class TestTheNearestShoreInMetres:
    @pytest.mark.parametrize('coast', [{
        'land': ISLETS + [ISLE],
        'borders': lambda: bordered(Place, 'Isle', ISLE, country=[], countrysubarea=[], place=[]),
    }], indirect=True)
    def test_not_in_degrees(self, coast):
        reef = place('Reef', 19.5, SHORE + 0.004)  # isle 352m east; islets 412m south
        recalculate()
        assert ancestry(reef)[2] == HARBOURTOWN + [['Isle', 'isle']]


@pytest.mark.django_db(transaction=True)
class TestAPlaceIsWhatContainsThePointOnLand:
    def test_a_town_a_few_metres_along_the_coast_is_not_it(self, coast):
        # 7m east of Harbourtown's edge: the county covers the land, the town does not
        hamlet = place('Next Cove', 19.8001, SHORE + 0.0003)
        recalculate()
        assert ancestry(hamlet) == (WESTLAND, COUNTY, [])


@pytest.mark.django_db(transaction=True)
class TestWhatIsLeftAtSea:
    def test_a_town_drawn_again_in_its_harbour(self, coast):
        """
        A point of Harbourtown's name 78m out, too far for the importer to
        fold it into the town: it is the town, not a village under itself.
        """
        again = place('Harbourtown', 19.5, SHORE + 0.0007)
        recalculate()
        assert ancestry(again) == ([], [], [])

    def test_a_village_drawn_again_in_its_harbour(self, coast):
        """Portby's node is 333m inland, the second Portby 78m out."""
        portby = place('Portby', 19.5, SHORE - 0.003)
        again = place('Portby', 19.5, SHORE + 0.0007)
        recalculate()
        assert ancestry(again) == ([], [], [])
        assert ancestry(portby)[0] == WESTLAND

    def test_a_namesake_further_off_is_another_place(self, coast):
        place('Nowa Wieś', 19.5, SHORE - 0.027)  # 3km inland
        hamlet = place('Nowa Wieś', 19.5, SHORE + 0.0007)
        recalculate()
        assert ancestry(hamlet)[0] == WESTLAND

    @pytest.mark.parametrize('coast', [{
        'borders': lambda: bordered(PlaceSubarea, 'Harbour Basin', square(19.45, 19.55, SHORE - 0.000005, SHORE + 0.01),
                                    relation_osm_id=1, country=[], countrysubarea=[], place=[]),
    }], indirect=True)
    def test_an_area_the_clip_found_no_land_in(self, coast):
        """Under 1% land: the clip took its border, kept its centre in the basin, and it claims nothing."""
        basin = PlaceSubarea.objects.get(slug='harbour-basin')
        assert basin.border is None and basin.center is not None
        recalculate()
        basin.refresh_from_db()
        assert (basin.country, basin.place) == ([], [])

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

    @pytest.mark.parametrize('coast', [{
        # the neighbour's land across a strait, on a tile of its own
        'base': [square(18, 21, 49, SHORE)],
        'land': [square(21.0001, 21.1, SHORE + 0.0005, SHORE + 0.01)],
    }], indirect=True)
    def test_off_a_shore_no_country_owns_the_next_shore_is_not_tried(self, coast):
        """Helsingborg again: the Danish shore further off does not place it."""
        hamlet = place('Strait Hamlet', 21.0003, SHORE + 0.0003)  # 22m off the strange shore, 39m off Eastland
        recalculate()
        assert ancestry(hamlet) == ([], [], [])

    def test_a_scoped_run_decides_as_a_global_one_and_keeps_its_own(self, coast):
        west, _ = coast
        RecalcScope.country = west  # the clauses alone; the scope's table is not needed for them
        try:
            listing = Denorm.get_sql_for_points_at_sea(Place, 'tiles')
            assert 'k.id = {}'.format(west.id) in listing
            assert 'locations_recalc_scope' in listing
            assert 'locations_recalc_scope' not in Denorm._within_all(Place, 'p', 'q')
            unscoped = Denorm.get_sql_for_points_at_sea(Place, 'tiles', scoped=False)
            assert 'locations_recalc_scope' not in unscoped
            assert 'k.id = {}'.format(west.id) not in unscoped
            assert 'anc.id = {}'.format(west.id) in Denorm.get_sql_for_update_denorm_fields_at_sea(
                'place', 'country', Country)
        finally:
            RecalcScope.country = None


@pytest.mark.django_db(transaction=True)
class TestAScopedRun:
    def test_claims_the_points_its_land_places(self, coast):
        """
        Neumland's border, which the clip left as it was, reaches over the
        bay to 7m from the hamlet, and was the nearest border: Bosnia's at
        Neum, for a Croatian hamlet. Westland's land is what places it.
        """
        from django_osm_locations.management.commands.locations_recalculate_all import (
            Command as RecalculateAll,
        )
        west, _ = coast
        Country.objects.create(name='Neumland', slug='neumland', iso2='N9', iso3='NM9', un=939,
                               border=box(19.5001, 19.6, SHORE + 0.0002, SHORE + 0.01))
        hamlet = place('Bay Hamlet', 19.5, SHORE + 0.0003)
        RecalcScope.build(west, RecalculateAll.SCOPED_MODELS)
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM locations_recalc_scope WHERE model = 'place'")
            assert hamlet.id in {row[0] for row in cursor.fetchall()}
        recalculate()
        assert ancestry(hamlet) == (WESTLAND, COUNTY, HARBOURTOWN)


@pytest.mark.django_db
class TestWithoutLand:
    def test_no_tiles_no_sea(self, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = None
        assert Denorm.find_points_at_sea() is None

    def test_a_missing_table_is_no_sea_either(self, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = 'no_such_land'
        assert Denorm.find_points_at_sea() is None


class TestTheSql:
    def listing(self, model=Place):
        return Denorm.get_sql_for_points_at_sea(model, 'tiles')

    def test_only_point_rows_off_the_land_are_listed(self):
        listing = self.listing()
        assert 't.border IS NULL' in listing
        assert 'AND NOT EXISTS (SELECT 1 FROM "tiles" l' in listing

    def test_the_rows_at_sea_are_fenced_off_before_the_costly_tests(self):
        assert 'OFFSET 0' in self.listing()

    def test_only_points_are_at_sea(self):
        assert 't.way_osm_id IS NULL AND t.relation_osm_id IS NULL' in self.listing()

    def test_the_shores_tried_are_bounded(self):
        assert 'LIMIT {}'.format(Denorm.SEA_SHORES_TRIED) in self.listing()

    def test_a_border_with_no_land_in_reach_is_not_searched(self):
        holders = Denorm._holders_on_land(Place, 'tiles')
        for table in ('locations_country', 'locations_countrysubarea', 'locations_place'):
            assert 'FROM "{}" b'.format(table) in holders
        assert holders in self.listing()

    def test_the_nearest_shore_is_in_metres_not_by_the_index(self):
        listing = self.listing()
        assert '<->' not in listing
        assert 'n.far <= 5000' in listing
        assert Denorm.SEA_REACH_METRES == 5000

    def test_the_step_inland_passes_the_coastlines_simplification(self):
        from django_osm_locations.management.commands.locations_clip_borders_to_land import (
            SIMPLIFY_DEGREES,
        )
        assert Denorm.INLAND_METRES == round(2 * SIMPLIFY_DEGREES * 111320) == 22
        assert Denorm.EDGE_METRES < 1

    def test_the_levels_around_a_row_are_those_pushed_onto_it(self):
        assert Denorm.ancestors_of(Place) == [Country, CountrySubarea, Place]
        assert Denorm.ancestors_of(PlaceSubarea) == [Country, CountrySubarea, Place, PlaceSubarea]
        assert 'locations_placesubarea' not in self.listing(Place)
        assert 'locations_placesubarea' in self.listing(PlaceSubarea)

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

    def test_the_levels_that_can_be_at_sea(self):
        assert Denorm.AT_SEA == (Place, PlaceSubarea)


class TestARunOnItsOwn:
    """
    Run on its own, the command emptied every row's ancestry and gave back
    only what containment does: no street kept its country, and
    locations_reindex --country picks rows by it.
    """

    @pytest.mark.parametrize('options', [{}, {'no_clean_before': True}, {'no_clean_before': True,
                                                                         'no_clean_after': True}])
    def test_it_is_refused_however_it_is_asked(self, options):
        """Not cleaning first is no way out: the ancestry is appended again, or never inherited."""
        from django.core.management.base import CommandError

        with mock.patch.object(Denorm, 'clean_denorm_fields_before_update') as clean, \
                mock.patch.object(Denorm, 'update_denorm_fields_for_model_class') as push, \
                pytest.raises(CommandError, match='locations_recalculate_all for the ancestry'):
            call_command('locations_recalculate_denormalized_fields', **options)
        clean.assert_not_called()
        push.assert_not_called()

    def test_nor_from_the_command_line(self):
        """The walk's own option is no flag."""
        from django.core.management.base import CommandError

        with pytest.raises(CommandError):
            call_command('locations_recalculate_denormalized_fields', '--in-the-walk')

    def test_the_search_vectors_alone(self):
        with mock.patch.object(Denorm, 'update_search_vector_field') as vectors, \
                mock.patch.object(Denorm, 'clean_denorm_fields_before_update') as clean, \
                mock.patch.object(Denorm, 'update_denorm_fields_for_model_class') as push, \
                mock.patch('django_osm_locations.management.commands.'
                           'locations_recalculate_denormalized_fields.relax_durability'):
            call_command('locations_recalculate_denormalized_fields', search_vector_only=True)
        vectors.assert_called_once_with()
        clean.assert_not_called()
        push.assert_not_called()

    def test_the_search_vectors_alone_take_no_types(self):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match='takes no types'):
            call_command('locations_recalculate_denormalized_fields', 'Place', search_vector_only=True)
