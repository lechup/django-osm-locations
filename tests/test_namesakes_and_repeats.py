"""
One street of each name in each place, and one address for each house.

The cases are the Poland pack's: Podkarpacka in pieces through a village
drawn as a point, Górczewska 124 in Warszawa 160 m from the line of its
street, Pawia 23 a building and an office inside it, Okólna 76 in Łódź and
in Łagiewniki Nowe.
"""
import itertools

import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point

from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
    Command as Denorm,
)
from django_osm_locations.models import Address, Place, Street

from .conftest import square

pytestmark = pytest.mark.django_db

WOLA = ['Wola', 'wola']
KOWALE = ['Kowale', 'kowale']
# a metre east and north, near 50 degrees north
EAST = 1 / (111320 * 0.6428)
NORTH = 1 / 110540


def street(name, place, x, y, metres=100, slug=None):
    lines = MultiLineString(LineString((x, y), (x + metres * EAST, y)))
    return Street.objects.create(name=name, slug=slug or '', lines=lines, place=[place],
                                 length=metres, center=Point(x, y))


OSM_IDS = itertools.count(1)


def address(number, x, y, street_name='Polna', place=WOLA, on=None, way=False, postcode='', hung_on=None,
            registry_id=''):
    """
    A node, or with ``way`` the outline of a building; with ``hung_on`` one
    of no street, of that addr:place.
    """
    linked = {'street': [[on.name, on.slug]]} if on else {}
    osm = {} if registry_id else {'way_osm_id' if way else 'node_osm_id': next(OSM_IDS)}
    return Address.objects.create(
        name='{} {}'.format(hung_on or street_name or place[0], number), house_number=number,
        street_name=street_name, center=Point(x, y), place=[place], postcode=postcode,
        registry_id=registry_id, **linked, **osm)


def live(name):
    return list(Street.objects.filter(name=name, is_merged=False))


class TestOneStreetOfEachName:
    def test_the_pieces_in_a_village_are_one(self):
        """Wola has no border, so the import's own merge never saw them."""
        street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 400 * EAST, 50.0)
        Denorm.merge_namesake_streets()
        (polna,) = live('Polna')
        assert polna.lines.num_geom == 2
        assert polna.length == pytest.approx(200, rel=0.02)

    def test_touching_pieces_become_one_line(self):
        street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 100 * EAST, 50.0)
        Denorm.merge_namesake_streets()
        (polna,) = live('Polna')
        assert polna.lines.num_geom == 1

    def test_measured_again(self):
        street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0, 50.0 + 1000 * NORTH)
        Denorm.merge_namesake_streets()
        (polna,) = live('Polna')
        assert polna.bbox == pytest.approx(list(polna.lines.extent))
        assert polna.lines.intersects(polna.center.buffer(1e-9))

    def test_the_one_that_stays_keeps_its_centre(self):
        """
        Its place was read there. Peel Road on the Isle of Man was in Union
        Mills by its piece's centre, and in Douglas by the whole line's.
        """
        first = street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 400 * EAST, 50.0)
        Denorm.merge_namesake_streets()
        (polna,) = live('Polna')
        assert polna.pk == first.pk
        assert polna.center.equals_exact(Point(20.0, 50.0), 0)
        assert polna.lines.intersects(polna.center)

    def test_one_with_no_centre_takes_the_point_its_piece_was_placed_by(self):
        first = street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 400 * EAST, 50.0)
        Street.objects.filter(pk=first.pk).update(center=None)
        Denorm.merge_namesake_streets()
        (polna,) = live('Polna')
        assert polna.center.equals_exact(first.lines.point_on_surface, 0)

    def test_the_other_pieces_are_marked_not_deleted(self):
        first = street('Polna', WOLA, 20.0, 50.0)
        second = street('Polna', WOLA, 20.0 + 400 * EAST, 50.0)
        Denorm.merge_namesake_streets()
        assert Street.objects.get(pk=first.pk).is_merged is False
        assert Street.objects.get(pk=second.pk).is_merged is True

    def test_another_place_keeps_its_own(self):
        street('Polna', WOLA, 20.0, 50.0)
        street('Polna', KOWALE, 20.5, 50.0)
        Denorm.merge_namesake_streets()
        assert len(live('Polna')) == 2

    def test_another_name_stays(self):
        street('Polna', WOLA, 20.0, 50.0)
        street('Leśna', WOLA, 20.0 + 400 * EAST, 50.0)
        Denorm.merge_namesake_streets()
        assert len(live('Polna')) == len(live('Leśna')) == 1

    def test_a_street_without_a_place_is_left_alone(self):
        for x in (20.0, 20.1):
            Street.objects.create(name='Polna', lines=MultiLineString(LineString((x, 50), (x + 0.001, 50))))
        Denorm.merge_namesake_streets()
        assert len(live('Polna')) == 2

    def test_twice_changes_nothing_more(self):
        street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 400 * EAST, 50.0)
        Denorm.merge_namesake_streets()
        Denorm.merge_namesake_streets()
        assert len(live('Polna')) == 1


class TestAJoinedStreetPlacedAlongItsWholeLine:
    """
    Douglas Road on the Isle of Man: the piece that stays has no houses near
    it, those along the rest of it say Ballasalla, a village in Malew.
    """

    MALEW = ['Malew', 'malew']
    BALLASALLA = ['Ballasalla', 'ballasalla']

    def malew(self):
        Place.objects.create(name='Malew', slug='malew', border=MultiPolygon(square(19.9, 49.9, 0.5)),
                             center=Point(20.1, 50.1), area=1000)
        Place.objects.create(name='Ballasalla', slug='ballasalla', center=Point(20.02, 50.0),
                             place=[self.MALEW])

    def douglas_road(self):
        stays = street('Douglas Road', self.MALEW, 20.0, 50.0)
        piece = street('Douglas Road', self.MALEW, 20.0 + 400 * EAST, 50.0)
        for number in ('1', '2', '3'):
            Address.objects.create(
                name='Douglas Road {}'.format(number), house_number=number, street_name='Douglas Road',
                settlement_name='Ballasalla', place=[self.MALEW],
                center=Point(piece.center.x + 50 * EAST, 50.0 + 20 * NORTH), node_osm_id=next(OSM_IDS))
        return stays, piece

    def test_it_takes_the_settlement_its_houses_name(self):
        self.malew()
        stays, piece = self.douglas_road()
        Denorm.update_street_place_field()
        assert Street.objects.get(pk=stays.pk).place == [self.MALEW]
        assert Street.objects.get(pk=piece.pk).place == [self.MALEW, self.BALLASALLA]

        Denorm.merge_namesake_streets()

        (road,) = live('Douglas Road')
        assert road.pk == stays.pk
        assert road.place == [self.MALEW, self.BALLASALLA]

    def test_as_a_second_run_would(self):
        """From the places its centre is in: the piece's settlement is not carried over."""
        self.malew()
        stays, piece = self.douglas_road()
        Denorm.update_street_place_field()
        Street.objects.filter(pk=stays.pk).update(place=[self.MALEW, ['Grenaby', 'grenaby']])
        Denorm.merge_namesake_streets()
        assert Street.objects.get(pk=stays.pk).place == [self.MALEW, self.BALLASALLA]

    def test_its_country_from_its_place_again(self, country):
        self.malew()
        Place.objects.filter(slug='malew').update(country=[[country.name, country.slug]])
        stays, piece = self.douglas_road()
        Denorm.update_street_place_field()
        Denorm.merge_namesake_streets()
        assert Street.objects.get(pk=stays.pk).country == [[country.name, country.slug]]

    def test_pieces_placed_alike_are_placed_again_too(self):
        """
        Two houses at the junction count for both pieces and once for the
        whole: each piece says Zalesie two to one, the whole street ties two
        all, and the next run gives it the name first in the alphabet.
        """
        self.malew()
        zalesie, brzozow = ['Zalesie', 'zalesie'], ['Brzozow', 'brzozow']
        for name, slug in (zalesie, brzozow):
            Place.objects.create(name=name, slug=slug, center=Point(20.05, 50.0), place=[self.MALEW])
        stays = street('Polna', self.MALEW, 20.0, 50.0)
        street('Polna', self.MALEW, 20.0 + 100 * EAST, 50.0)
        for metres, settlement in ((100, 'Zalesie'), (101, 'Zalesie'), (-60, 'Brzozow'), (260, 'Brzozow')):
            Address.objects.create(
                name='Polna {}'.format(metres), house_number=str(metres), street_name='Polna',
                settlement_name=settlement, place=[self.MALEW], node_osm_id=next(OSM_IDS),
                center=Point(20.0 + metres * EAST, 50.0 + 20 * NORTH))
        Denorm.update_street_place_field()
        assert {tuple(map(tuple, s.place)) for s in live('Polna')} == {(tuple(self.MALEW), tuple(zalesie))}

        Denorm.merge_namesake_streets()

        assert Street.objects.get(pk=stays.pk).place == [self.MALEW, brzozow]

    def test_a_centre_off_the_joined_line_is_put_on_it_and_placed_there(self):
        """A union that had to snap may move the vertex the centre was."""
        from django_osm_locations.management.commands.locations_recalculate_areas_and_lengths import (
            Command as Areas,
        )

        self.malew()
        stays, piece = self.douglas_road()
        Street.objects.filter(pk=stays.pk).update(center=Point(20.0, 50.0 + 1e-6))
        Denorm.merge_namesake_streets()
        road = Street.objects.get(pk=stays.pk)
        assert road.lines.distance(road.center) < Areas.ON_LINE_DEGREES
        assert road.center.distance(Point(20.0, 50.0)) < 2e-6

    def test_one_left_in_no_place_keeps_nothing_of_its_piece(self):
        """
        Its country and region came from its piece's place: the walk empties
        them first, and nothing gives them again here.
        """
        westland = [['Westland', 'westland']]
        stays = street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 400 * EAST, 50.0)
        Street.objects.filter(pk=stays.pk).update(
            place=[WOLA, KOWALE], country=westland, countrysubarea=[['Kraj', 'kraj']])
        Denorm.merge_namesake_streets()
        road = Street.objects.get(pk=stays.pk)
        assert (road.place, road.country, road.countrysubarea) == ([], [], [])

    def test_a_street_not_joined_is_not_placed_again(self):
        self.malew()
        self.douglas_road()
        Denorm.update_street_place_field()
        other = street('Castletown Road', self.MALEW, 20.3, 50.0)
        Street.objects.filter(pk=other.pk).update(place=[['Elsewhere', 'elsewhere']])
        Denorm.merge_namesake_streets()
        assert Street.objects.get(pk=other.pk).place == [['Elsewhere', 'elsewhere']]


class TestACentreOnItsLine:
    """The areas pass moves a street's centre only to put one on its line."""

    def centre_after_the_pass(self, polna):
        from django_osm_locations.management.commands.locations_recalculate_areas_and_lengths import (
            Command as Areas,
        )

        Areas.set_center_for_lines(Street)
        return Street.objects.get(pk=polna.pk).center

    def test_one_on_its_line_stays(self):
        polna = street('Polna', WOLA, 20.0, 50.0)
        Street.objects.filter(pk=polna.pk).update(lines=MultiLineString(LineString(
            (20.0, 50.0), (20.0 + 50 * EAST, 50.0), (20.0 + 100 * EAST, 50.0))))
        polna.refresh_from_db()
        assert not polna.lines.point_on_surface.equals(polna.center)
        assert self.centre_after_the_pass(polna).equals_exact(Point(20.0, 50.0), 0)

    def test_one_off_its_line_is_put_on_it(self):
        polna = street('Polna', WOLA, 20.0, 50.0)
        Street.objects.filter(pk=polna.pk).update(center=Point(20.0, 50.1))
        assert self.centre_after_the_pass(polna).equals_exact(polna.lines.point_on_surface, 0)

    def test_a_street_with_none_gets_one(self):
        polna = street('Polna', WOLA, 20.0, 50.0)
        Street.objects.filter(pk=polna.pk).update(center=None)
        assert self.centre_after_the_pass(polna).equals_exact(polna.lines.point_on_surface, 0)

    def test_one_a_rounding_error_off_its_line_stays(self):
        """A vertex a union had to snap may have moved by as much."""
        polna = street('Polna', WOLA, 20.0, 50.0)
        Street.objects.filter(pk=polna.pk).update(center=Point(20.0 + 1e-10, 50.0 + 1e-10))
        assert self.centre_after_the_pass(polna).equals_exact(Point(20.0 + 1e-10, 50.0 + 1e-10), 0)

    def test_a_street_the_import_joined_is_centred_on_the_whole_of_it(self):
        """Nothing has been placed by its piece's centre yet, and the pass keeps one on the line."""
        from django_osm_locations.management.commands.importers.base import BaseImporter

        wola = Place.objects.create(name='Wola', slug='wola', border=MultiPolygon(square(19.9, 49.9, 0.3)))
        first = street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 400 * EAST, 50.0, metres=1000)

        joined = BaseImporter._merge_place_streets(wola)
        # not yet: the next place takes its streets by their centres
        assert joined == [first.pk]
        assert Street.objects.get(pk=first.pk).center.equals_exact(Point(20.0, 50.0), 0)

        BaseImporter._centre_joined_streets(joined)
        polna = Street.objects.get(pk=first.pk)
        assert polna.lines.num_geom == 2
        assert polna.center.equals_exact(polna.lines.point_on_surface, 0)
        assert not polna.center.equals_exact(Point(20.0, 50.0), 0)

    def test_a_joined_street_keeps_its_piece_centre(self):
        """So a second run reads its place where the first did."""
        first = street('Polna', WOLA, 20.0, 50.0)
        street('Polna', WOLA, 20.0 + 400 * EAST, 50.0, metres=1000)
        Denorm.merge_namesake_streets()
        (polna,) = live('Polna')
        assert not polna.lines.point_on_surface.equals(polna.center)
        assert self.centre_after_the_pass(first).equals_exact(Point(20.0, 50.0), 0)


class TestTheStreetInItsPlace:
    def test_however_far_from_the_line(self):
        """Górczewska 124 stands 160 m from its street, beyond the first link's 100 m."""
        polna = street('Polna', WOLA, 20.0, 50.0, slug='polna-wola')
        house = address('124', 20.0, 50.0 + 160 * NORTH)
        Denorm.link_addresses_to_streets_in_their_place()
        house.refresh_from_db()
        assert house.street == [['Polna', polna.slug]]

    def test_not_the_one_of_that_name_elsewhere(self):
        street('Polna', KOWALE, 20.0, 50.0, slug='polna-kowale')
        house = address('5', 20.0, 50.0 + 20 * NORTH)
        Denorm.link_addresses_to_streets_in_their_place()
        house.refresh_from_db()
        assert not house.street

    def test_not_a_piece_already_merged(self):
        street('Polna', WOLA, 20.0, 50.0, slug='polna-wola')
        merged = street('Polna', WOLA, 20.0, 50.0 + 300 * NORTH, slug='polna-wola-2')
        Street.objects.filter(pk=merged.pk).update(is_merged=True)
        house = address('5', 20.0, 50.0 + 290 * NORTH)
        Denorm.link_addresses_to_streets_in_their_place()
        house.refresh_from_db()
        assert house.street == [['Polna', 'polna-wola']]

    def test_an_address_already_linked_keeps_its_street(self):
        street('Polna', WOLA, 20.0, 50.0, slug='polna-wola')
        other = street('Polna', WOLA, 21.0, 50.0, slug='polna-wola-elsewhere')
        house = address('5', 20.0, 50.0 + 300 * NORTH, on=other)
        Denorm.link_addresses_to_streets_in_their_place()
        house.refresh_from_db()
        assert house.street == [['Polna', 'polna-wola-elsewhere']]

    def test_a_village_address_with_no_street_named_stays(self):
        street('Polna', WOLA, 20.0, 50.0, slug='polna-wola')
        house = address('5', 20.0, 50.0, street_name='')
        Denorm.link_addresses_to_streets_in_their_place()
        house.refresh_from_db()
        assert not house.street

    def test_the_temporary_index_is_gone_afterwards(self):
        from django.db import connection

        Denorm.link_addresses_to_streets_in_their_place()
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('locations_street_name_place_tmp')")
            assert cursor.fetchone()[0] is None


class TestOneAddressForEachHouse:
    @pytest.fixture
    def pawia(self):
        return street('Pawia', WOLA, 20.0, 50.0, slug='pawia-wola')

    def live(self):
        return list(Address.objects.filter(is_merged=False).order_by('id'))

    def test_a_building_and_the_office_in_it(self, pawia):
        building = address('23', 20.0, 50.0, 'Pawia', on=pawia, way=True)
        address('23', 20.0 + 12 * EAST, 50.0, 'Pawia', on=pawia, postcode='31-154')
        Denorm.merge_repeated_houses()
        (house,) = self.live()
        assert house.pk == building.pk
        assert house.center.coords == pytest.approx((20.0, 50.0))
        assert house.postcode == '31-154'

    def test_two_buildings_between_them(self, pawia):
        address('38', 20.0, 50.0, 'Pawia', on=pawia, way=True)
        address('38', 20.0 + 40 * EAST, 50.0, 'Pawia', on=pawia, way=True)
        Denorm.merge_repeated_houses()
        (house,) = self.live()
        assert house.center.coords == pytest.approx((20.0 + 20 * EAST, 50.0))
        assert house.bbox == pytest.approx(house.near_bbox())

    def test_far_apart_they_are_two_houses(self, pawia):
        """Okólna 76 in Łódź and in Łagiewniki Nowe."""
        address('76', 20.0, 50.0, 'Pawia', on=pawia)
        address('76', 20.0 + 6000 * EAST, 50.0, 'Pawia', on=pawia)
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 2

    def test_another_number_is_another_house(self, pawia):
        address('23', 20.0, 50.0, 'Pawia', on=pawia)
        address('25', 20.0, 50.0, 'Pawia', on=pawia)
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 2

    def test_12a_and_12A_are_one(self, pawia):
        address('12a', 20.0, 50.0, 'Pawia', on=pawia)
        address('12A', 20.0 + 5 * EAST, 50.0, 'Pawia', on=pawia)
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 1

    def test_without_a_street_by_the_street_they_name(self):
        """Their slug is their place's, so wola-5 is house 5 on every street of Wola."""
        address('5', 20.0, 50.0, 'Polna')
        address('5', 20.0 + 10 * EAST, 50.0, 'Polna')
        address('5', 20.0 + 20 * EAST, 50.0, 'Leśna')
        Denorm.merge_repeated_houses()
        assert sorted(a.street_name for a in self.live()) == ['Leśna', 'Polna']

    def test_village_addresses_with_no_street_by_their_place(self):
        address('5', 20.0, 50.0, street_name='')
        address('5', 20.0 + 10 * EAST, 50.0, street_name='')
        address('5', 20.0, 50.0, street_name='', place=KOWALE)
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 2

    def test_twice_changes_nothing_more(self, pawia):
        address('23', 20.0, 50.0, 'Pawia', on=pawia, way=True)
        address('23', 20.0 + 12 * EAST, 50.0, 'Pawia', on=pawia)
        Denorm.merge_repeated_houses()
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 1


class TestAHouseOfNoStreetNamedAsOneOfAStreet:
    """
    Plac Defilad 1 in Warsaw: the house of addr:street=Plac Defilad, and two
    of addr:place=Plac Defilad beside it, of one score in the search.
    """

    @pytest.fixture
    def square(self):
        return street('Plac Defilad', WOLA, 20.0, 50.0, slug='plac-defilad-wola')

    def live(self):
        return list(Address.objects.filter(is_merged=False).order_by('id'))

    def test_is_that_house(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        placed = address('1', 20.0 + 20 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        other = address('1', 20.0, 50.0 + 60 * NORTH, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        assert self.live() == [kept]
        for row in (placed, other):
            row.refresh_from_db()
            assert (row.is_merged, row.merged_into_id) == (True, kept.pk)

    def test_the_street_s_stays_where_it_is(self, square):
        """Though the other is the building: a second run measures the same."""
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 20 * EAST, 50.0, street_name='', hung_on='Plac Defilad', way=True)
        Denorm.merge_repeated_houses()
        (house,) = self.live()
        assert house.pk == kept.pk
        assert house.center.coords == pytest.approx((20.0, 50.0))

    def test_with_the_postcode_it_has_where_the_street_s_has_none(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 20 * EAST, 50.0, street_name='', hung_on='Plac Defilad', postcode='00-901')
        Denorm.merge_repeated_houses()
        kept.refresh_from_db()
        assert (kept.postcode, kept.postcode_registry) == ('00-901', '')

    def test_and_not_where_it_has_one(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square, postcode='00-901')
        address('1', 20.0 + 20 * EAST, 50.0, street_name='', hung_on='Plac Defilad', postcode='00-999')
        Denorm.merge_repeated_houses()
        kept.refresh_from_db()
        assert kept.postcode == '00-901'

    def test_osm_s_own_before_one_a_register_gave_it(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        Address.objects.filter(pk=kept.pk).update(postcode='00-999', postcode_registry='PRG')
        address('1', 20.0 + 20 * EAST, 50.0, street_name='', hung_on='Plac Defilad', postcode='00-901')
        Denorm.merge_repeated_houses()
        kept.refresh_from_db()
        assert (kept.postcode, kept.postcode_registry) == ('00-901', '')

    def test_and_osm_s_of_two_before_a_register_s_whatever_their_order(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        # two houses of no street, 180 m apart, each 90 m from the street's: the register's first
        address('1', 20.0 + 90 * EAST, 50.0, street_name='', hung_on='Plac Defilad', postcode='00-999',
                registry_id='PRG:1')
        address('1', 20.0 - 90 * EAST, 50.0, street_name='', hung_on='Plac Defilad', postcode='00-901')
        Denorm.merge_repeated_houses()
        kept.refresh_from_db()
        assert (kept.postcode, kept.postcode_registry) == ('00-901', '')
        assert self.live() == [kept]

    def test_not_one_of_its_number_in_the_other_case(self, square):
        """Its old slug is kept by its OSM id and its number as it was."""
        address('12a', 20.0, 50.0, 'Plac Defilad', on=square)
        address('12A', 20.0 + 5 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 2

    def test_the_rows_merged_into_it_go_on_with_it(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 20 * EAST, 50.0, street_name='', hung_on='Plac Defilad', way=True)
        shop = address('1', 20.0 + 25 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        shop.refresh_from_db()
        assert self.live() == [kept] and shop.merged_into_id == kept.pk

    def test_not_osm_s_of_no_street_into_a_register_s_of_one(self, square):
        """A register's stands for no house OSM has: both stay, as before."""
        osm = address('1', 20.0, 50.0, street_name='', hung_on='Plac Defilad')
        registered = address('1', 20.0 + 5 * EAST, 50.0, 'Plac Defilad', on=square, registry_id='PRG:1')
        Denorm.merge_repeated_houses()
        assert self.live() == [osm, registered]

    def test_and_a_register_s_of_none_goes_into_osm_s_of_a_street(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 5 * EAST, 50.0, street_name='', hung_on='Plac Defilad', registry_id='PRG:1')
        Denorm.merge_repeated_houses()
        assert self.live() == [kept]

    def test_not_one_far_off(self, square):
        address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 120 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 2

    def test_not_one_of_another_place(self, square):
        address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 5 * EAST, 50.0, street_name='', hung_on='Plac Defilad', place=KOWALE)
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 2

    def test_nor_one_of_another_name_or_number(self, square):
        address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 5 * EAST, 50.0, street_name='', hung_on='Plac Zamkowy')
        address('2', 20.0 + 5 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 3

    def test_nor_one_that_names_another_street(self, square):
        """Of a street not linked yet: it is that street's, by its name."""
        address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 5 * EAST, 50.0, 'Marszałkowska', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 2

    def test_in_the_case_of_its_name_whatever(self, square):
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 5 * EAST, 50.0, street_name='', hung_on='plac Defilad')
        Denorm.merge_repeated_houses()
        assert self.live() == [kept]

    def test_the_nearest_in_metres_not_in_degrees(self, square):
        """95 m east is more degrees than 140 m north, at 50 degrees."""
        other = street('Plac Defilad', WOLA, 20.0, 50.0 + 140 * NORTH, slug='plac-defilad-wola-2')
        east = address('1', 20.0 + 95 * EAST, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0, 50.0 + 140 * NORTH, 'Plac Defilad', on=other)
        address('1', 20.0, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        live = self.live()
        assert len(live) == 2 and east in live

    def test_two_of_one_house_between_two_such_stay_one(self, square):
        """Each nearer another piece, both beyond its reach: one house of no street, as before."""
        other = street('Plac Defilad', WOLA, 20.0 + 1000 * EAST, 50.0, slug='plac-defilad-wola-2')
        address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 1000 * EAST, 50.0, 'Plac Defilad', on=other)
        address('1', 20.0 + 480 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        address('1', 20.0 + 520 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 3

    def test_a_house_of_two_rows_goes_whole_where_it_stands(self, square):
        """Measured from where the house is, between its rows."""
        kept = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 60 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        address('1', 20.0 + 120 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        assert self.live() == [kept]

    def test_nor_are_two_houses_of_the_street_made_one_through_it(self, square):
        """Two buildings of Plac Defilad 1 160 m apart, one of no street 70 m from the first, twice."""
        first = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        second = address('1', 20.0 + 160 * EAST, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 70 * EAST, 50.0, street_name='', hung_on='Plac Defilad', way=True)
        Denorm.merge_repeated_houses()
        Denorm.merge_repeated_houses()
        assert self.live() == [first, second]
        first.refresh_from_db()
        assert first.center.coords == pytest.approx((20.0, 50.0))

    def test_into_each_name_s_own_house(self, square):
        castle = street('Plac Zamkowy', WOLA, 20.0 + 200 * EAST, 50.0, slug='plac-zamkowy-wola')
        defilad = address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        zamkowy = address('1', 20.0 + 200 * EAST, 50.0, 'Plac Zamkowy', on=castle)
        address('1', 20.0 + 30 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        address('1', 20.0 + 170 * EAST, 50.0, street_name='', hung_on='Plac Zamkowy')
        Denorm.merge_repeated_houses()
        assert self.live() == [defilad, zamkowy]

    def test_twice_changes_nothing_more(self, square):
        address('1', 20.0, 50.0, 'Plac Defilad', on=square)
        address('1', 20.0 + 20 * EAST, 50.0, street_name='', hung_on='Plac Defilad')
        Denorm.merge_repeated_houses()
        Denorm.merge_repeated_houses()
        assert len(self.live()) == 1
