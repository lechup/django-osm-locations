"""
Districts drawn as areas.

Lisbon's Alfama and Bairro Alto, Monte Estoril, Bari's Palese: ``place=suburb``
or ``quarter`` on an outline of their own, a way or a relation that is no
administrative border. Only borders taken by each country's admin_level and
points were imported, so half of Portugal's and Switzerland's were in no pack
under their name. They are place subareas with that border now.
"""
import contextlib
import io

import pytest
from django.contrib.gis.geos import MultiPolygon

from django_osm_locations.management.commands.importers.base import BaseImporter
from django_osm_locations.management.commands.importers.germany import GermanyImporter
from django_osm_locations.management.commands.importers.norway import NorwayImporter
from django_osm_locations.management.commands.importers.poland import PolandImporter
from django_osm_locations.models import PlaceSubarea

from django.contrib.gis.geos import Point, Polygon

from django_osm_locations.models import Place

from .conftest import square

CLOSED = [(9.1, 38.7), (9.2, 38.7), (9.2, 38.8), (9.1, 38.7)]
OPEN = [(9.1, 38.7), (9.2, 38.7), (9.2, 38.8)]


class TestWhich:
    @pytest.mark.parametrize('importer', [BaseImporter, GermanyImporter, PolandImporter, NorwayImporter])
    @pytest.mark.parametrize('tags,expected', [
        ({'place': 'suburb', 'name': 'Alfama'}, True),
        ({'place': 'quarter', 'name': 'Bairro Alto'}, True),
        ({'place': 'neighbourhood', 'name': 'Quinta da Torralva'}, False),
        ({'place': 'suburb'}, False),
        ({'place': 'village', 'name': 'Raisdorf'}, False),
        ({'landuse': 'residential', 'name': 'Alfama'}, False),
    ])
    def test_a_district(self, importer, tags, expected):
        assert importer._is_way_placesubarea(1, tags, CLOSED) is expected
        assert importer._is_relation_district_area(1, dict(tags, type='multipolygon'), []) is expected
        assert importer._is_relation_district_area(1, dict(tags, type='boundary', boundary='place'), []) is expected

    def test_an_open_way_is_no_area(self):
        assert not BaseImporter._is_way_placesubarea(1, {'place': 'suburb', 'name': 'Alfama'}, OPEN)

    def test_a_way_whatever_its_boundary(self):
        """No country's rules read a way's admin_level: an administrative way is no one else's."""
        tags = {'place': 'suburb', 'name': 'Kreis 1', 'boundary': 'administrative', 'admin_level': '10'}
        assert GermanyImporter._is_way_placesubarea(1, tags, CLOSED)

    def test_an_administrative_relation_is_the_country_s_to_take_or_leave(self):
        tags = {'type': 'boundary', 'place': 'suburb', 'name': 'Kreis 1', 'boundary': 'administrative',
                'admin_level': '11'}
        assert not GermanyImporter._is_relation_placesubarea(1, tags, [])
        assert not GermanyImporter._is_relation_district_area(1, tags, [])

    @pytest.mark.parametrize('kind', [None, 'site', 'collection', 'associatedStreet'])
    def test_a_relation_that_is_no_outline(self, kind):
        """A site lists what is in it: its members' rings are no border."""
        tags = {'place': 'quarter', 'name': 'Palese'}
        if kind:
            tags['type'] = kind
        assert not BaseImporter._is_relation_district_area(1, tags, [])

    def test_what_the_country_takes_already_is_left_to_it(self):
        """Poland takes a level 10 border as a district by its rules; a place=suburb on it changes nothing."""
        tags = {'place': 'suburb', 'name': 'Bałuty', 'boundary': 'administrative', 'admin_level': '10'}
        assert PolandImporter._is_relation_placesubarea(1, tags, [])
        assert not PolandImporter._is_relation_district_area(1, tags, [])

    def test_kept_from_the_extract(self):
        importer = BaseImporter.__new__(BaseImporter)
        assert importer._is_way_to_cache(1, {'place': 'suburb', 'name': 'Alfama'}, CLOSED)
        assert importer._is_relation_to_cache(1, {'type': 'multipolygon', 'place': 'quarter', 'name': 'Palese'}, [])
        assert not importer._is_relation_to_cache(1, {'type': 'multipolygon', 'place': 'neighbourhood',
                                                      'name': 'Célula G'}, [])


class TestImport:
    @pytest.fixture
    def importer(self):
        instance = BaseImporter.__new__(BaseImporter)
        instance._within_country = lambda geometry: True
        instance.already_imported_places_node_ids = set()
        instance.written = []
        instance._upsert = lambda model, key, osm_id, defaults: instance.written.append(
            (model, key, osm_id, defaults))
        return instance

    def test_a_way_becomes_a_place_subarea_with_its_border(self, importer):
        importer._import_way(945061630, {'place': 'suburb', 'name': 'Alfama', 'name:en': 'Alfama (en)',
                                         'population': '1000', 'wikidata': 'Q634112'}, CLOSED)
        (model, key, osm_id, defaults), = importer.written
        assert (model, key, osm_id) == (PlaceSubarea, 'way_osm_id', 945061630)
        border = defaults.pop('border')
        assert isinstance(border, MultiPolygon) and border.num_geom == 1
        assert defaults == {'name': 'Alfama', 'names': {'en': 'Alfama (en)'}, 'population': '1000',
                            'wikidata': 'Q634112'}

    def test_outside_the_country_it_is_left(self, importer):
        importer._within_country = lambda geometry: False
        importer._import_way(1, {'place': 'suburb', 'name': 'Elsewhere'}, CLOSED)
        assert importer.written == []

    def test_a_relation_goes_the_way_of_a_border(self, importer):
        importer._are_all_members_cached = lambda members: True
        importer._get_border_from_members = lambda members: MultiPolygon(square(9.1, 38.7, 0.1))
        importer._get_center_node_id_from_members = lambda members: None
        importer._import_relation(7817933, {'type': 'multipolygon', 'place': 'suburb',
                                            'name': 'Quinta da Beloura'}, [(1, 'w', 'outer')])
        (model, key, osm_id, defaults), = importer.written
        assert (model, key, osm_id, defaults['name'], defaults['admin_level']) == (
            PlaceSubarea, 'relation_osm_id', 7817933, 'Quinta da Beloura', None)

    def test_an_area_has_no_admin_level_whatever_its_tags_say(self, importer):
        """The merge tells an area from an administrative border by its admin_level."""
        importer._are_all_members_cached = lambda members: True
        importer._get_border_from_members = lambda members: MultiPolygon(square(9.1, 38.7, 0.1))
        importer._get_center_node_id_from_members = lambda members: None
        importer._import_relation(1, {'type': 'multipolygon', 'place': 'quarter', 'name': 'Centro',
                                      'admin_level': '10'}, [(1, 'w', 'outer')])
        (_, _, _, defaults), = importer.written
        assert defaults['admin_level'] is None


osmium = pytest.importorskip('osmium')
Node, Way, Relation = osmium.osm.mutable.Node, osmium.osm.mutable.Way, osmium.osm.mutable.Relation


def ring(first, lon, lat, size=0.01):
    corners = [(0, 0), (size, 0), (size, size), (0, size)]
    return [Node(id=first + i, location=(lon + dx, lat + dy)) for i, (dx, dy) in enumerate(corners)]


@pytest.fixture
def extract(tmp_path):
    path = str(tmp_path / 'districts.osm.pbf')
    writer = osmium.SimpleWriter(path)
    for node in (ring(1, 19.0, 50.0) + ring(11, 19.1, 50.0) + ring(21, 19.2, 50.0) + ring(31, 19.3, 50.0)
                 + ring(41, 19.4, 50.0)):
        writer.add(node)
    # a district point inside the area of its name: the same district, twice
    writer.add(Node(id=100, location=(19.005, 50.005), tags={'place': 'suburb', 'name': 'Alfama'}))
    writer.add(Way(id=1, nodes=[1, 2, 3, 4, 1], tags={'place': 'suburb', 'name': 'Alfama'}))
    writer.add(Way(id=2, nodes=[11, 12, 13, 14, 11]))
    writer.add(Way(id=3, nodes=[21, 22, 23, 24, 21], tags={'place': 'neighbourhood', 'name': 'Célula G'}))
    writer.add(Way(id=4, nodes=[31, 32, 33, 34, 31], tags={'place': 'quarter', 'name': 'Ortskern'}))
    writer.add(Relation(id=5, members=[('w', 2, 'outer')], tags={
        'type': 'multipolygon', 'place': 'quarter', 'name': 'Bairro Alto'}))
    # a site of a quarter's buildings is no outline of it
    writer.add(Relation(id=6, members=[('w', 3, 'outer')], tags={
        'type': 'site', 'place': 'quarter', 'name': 'Célula G'}))
    # a way and the multipolygon made of it, both tagged: one district
    writer.add(Way(id=7, nodes=[41, 42, 43, 44, 41], tags={'place': 'suburb', 'name': 'Graça'}))
    writer.add(Relation(id=8, members=[('w', 7, 'outer')], tags={
        'type': 'multipolygon', 'place': 'suburb', 'name': 'Graça'}))
    writer.close()
    return path


@pytest.mark.django_db
def test_from_an_extract(extract):
    """Read, kept -- a relation with its type -- imported, and the point of the same name folded into its area."""
    importer = PolandImporter('polska', extract)
    with contextlib.redirect_stdout(io.StringIO()):
        importer._parse_and_cache()
        importer._import_relations()
        importer._import_ways()
        importer._import_nodes()
        importer._flush_writes()
    assert BaseImporter._merge_district_points() == (2, 0)
    rows = {(d.name, d.way_osm_id, d.relation_osm_id, d.node_osm_id, d.border is not None, d.is_merged)
            for d in PlaceSubarea.objects.exclude(name='Graça')}
    assert rows == {('Alfama', 1, None, None, True, False), ('Bairro Alto', None, 5, None, True, False),
                    ('Ortskern', 4, None, None, True, False), ('Alfama', None, None, 100, False, True)}
    first, second = PlaceSubarea.objects.filter(name='Graça').order_by('id')
    assert {first.way_osm_id, second.way_osm_id} == {7, None}
    assert not first.is_merged and second.is_merged and second.merged_into_id == first.id


def area(name, x, y, size=0.01, admin_level=None):
    return PlaceSubarea.objects.create(name=name, border=MultiPolygon(square(x, y, size)), admin_level=admin_level)


def merge(*places):
    """The merge's district steps, as do_merge runs them, over ``places``."""
    if places:
        BaseImporter._merge_district_borders(Place.objects.filter(pk__in=[place.pk for place in places]))
    return BaseImporter._merge_district_points()


def merged(*districts):
    for district in districts:
        district.refresh_from_db()
    return [(d.is_merged, d.merged_into_id) for d in districts]


@pytest.mark.django_db
class TestMerge:
    def test_not_the_next_town_s_district_of_the_name(self):
        """An L-shaped comune's box covers the next town's Centro."""
        comune = Place.objects.create(name='Comune', border=MultiPolygon(Polygon((
            (10.0, 45.0), (10.2, 45.0), (10.2, 45.05), (10.05, 45.05), (10.05, 45.2), (10.0, 45.2), (10.0, 45.0)))))
        mine, theirs = area('Centro', 10.01, 45.01), area('Centro', 10.15, 45.15)
        merge(comune)
        assert merged(mine, theirs) == [(False, None), (False, None)]

    def test_two_areas_of_a_name_apart_are_two_districts(self):
        gemeinde = Place.objects.create(name='Gemeinde', border=MultiPolygon(square(8.0, 47.0, 0.5)))
        one, other = area('Ortskern', 8.1, 47.1), area('Ortskern', 8.3, 47.3)
        merge(gemeinde)
        assert merged(one, other) == [(False, None), (False, None)]

    def test_one_drawn_twice_is_one(self):
        """A way and the relation made of it: the first imported stays, never both merged."""
        first, second = area('Graça', 9.1, 38.7), area('Graça', 9.1, 38.7)
        assert merge() == (1, 0)
        assert merged(first, second) == [(False, None), (True, first.id)]

    def test_three_of_a_name_go_to_the_first(self):
        """The third's centre is in the second only, the second's in the first."""
        first = area('Baixa', 9.0, 38.0, size=0.02)
        second = PlaceSubarea.objects.create(name='Baixa', border=MultiPolygon(Polygon((
            (9.01, 38.0), (9.025, 38.0), (9.025, 38.02), (9.01, 38.02), (9.01, 38.0)))))
        third = PlaceSubarea.objects.create(name='Baixa', border=MultiPolygon(Polygon((
            (9.019, 38.0), (9.03, 38.0), (9.03, 38.02), (9.019, 38.02), (9.019, 38.0)))))
        assert second.border.point_on_surface.intersects(first.border)
        assert not third.border.point_on_surface.intersects(first.border)
        assert third.border.point_on_surface.intersects(second.border)
        merge()
        assert merged(first, second, third) == [(False, None), (True, first.id), (True, first.id)]

    def test_the_smaller_goes_to_the_larger_whichever_came_first(self):
        """A small multipolygon, imported first as relations are, in a way that holds it."""
        small = area('Ortskern', 8.1, 47.1, size=0.01)
        large = area('Ortskern', 8.1, 47.1, size=0.05)
        assert not large.border.point_on_surface.intersects(small.border)
        merge()
        assert merged(small, large) == [(True, large.id), (False, None)]

    def test_a_point_in_an_area_merged_away_goes_with_it(self):
        """In the smaller outline, not in the larger one it went to."""
        smaller = PlaceSubarea.objects.create(name='Graça', border=MultiPolygon(Polygon((
            (9.0, 38.0), (9.1, 38.0), (9.1, 38.1), (9.0, 38.1), (9.0, 38.0)))))
        larger = PlaceSubarea.objects.create(name='Graça', border=MultiPolygon(Polygon((
            (9.04, 38.0), (9.25, 38.0), (9.25, 38.1), (9.04, 38.1), (9.04, 38.0)))))
        point = PlaceSubarea.objects.create(name='Graça', center=Point(9.02, 38.05), node_osm_id=35)
        merge()
        assert merged(smaller, larger, point) == [(True, larger.id), (False, None), (True, larger.id)]

    def test_an_area_larger_than_the_place_of_its_name_in_it_stays(self):
        """Kirchdorf the suburb, ten times Kirchdorf the village it holds: a district beyond the village."""
        Place.objects.create(name='Kirchdorf', border=MultiPolygon(square(10.0, 53.0, 0.02)))
        suburb = area('Kirchdorf', 9.975, 52.975, size=0.07)
        assert suburb.border.point_on_surface.intersects(Place.objects.get().border)
        merge()
        assert merged(suburb) == [(False, None)]

    def test_a_merge_is_not_undone(self):
        """Merged by an earlier extract, or by another country's merge in one database: it stays, as ever."""
        Place.objects.create(name='Łódź', border=MultiPolygon(square(19.3, 51.6, 0.4)))
        one = area('Polesie', 19.35, 51.7, admin_level=10)
        other = area('Polesie', 19.4, 51.75, admin_level=10)
        apart = area('Graça', 9.1, 38.7)
        away = area('Graça', 9.3, 38.9)
        PlaceSubarea.objects.filter(id=other.id).update(is_merged=True, merged_into=one.id)
        PlaceSubarea.objects.filter(id=away.id).update(is_merged=True, merged_into=apart.id)
        merge()
        assert merged(one, other, away) == [(False, None), (True, one.id), (True, apart.id)]

    def test_the_area_left_is_their_outlines_together(self):
        """A street in the part only the smaller covered keeps the district."""
        smaller = PlaceSubarea.objects.create(name='Graça', border=MultiPolygon(Polygon((
            (9.0, 38.0), (9.1, 38.0), (9.1, 38.1), (9.0, 38.1), (9.0, 38.0)))))
        larger = PlaceSubarea.objects.create(name='Graça', border=MultiPolygon(Polygon((
            (9.04, 38.0), (9.25, 38.0), (9.25, 38.1), (9.04, 38.1), (9.04, 38.0)))))
        merge()
        larger.refresh_from_db()
        assert larger.border.contains(Point(9.02, 38.05)) and larger.border.contains(Point(9.2, 38.05))
        assert larger.border.num_geom == 1 and larger.center is not None and larger.border.contains(larger.center)
        assert larger.bbox == [9.0, 38.0, 9.25, 38.1]

    def test_an_administrative_border_is_not_joined_to_an_area(self):
        district = area('Altstadt', 7.0, 51.0, size=0.01, admin_level=10)
        PlaceSubarea.objects.create(name='Altstadt', border=MultiPolygon(Polygon((
            (6.99, 50.99), (7.06, 50.99), (7.06, 51.02), (6.99, 51.02), (6.99, 50.99)))))
        merge()
        district.refresh_from_db()
        assert district.border.equals(MultiPolygon(square(7.0, 51.0, 0.01)))

    def test_an_area_around_an_administrative_district_of_its_name_goes_to_it(self):
        """Altstadt the suburb outline around Altstadt the district, its centre outside it: not Altstadt > Altstadt."""
        district = area('Altstadt', 7.0, 51.0, size=0.01, admin_level=10)
        suburb = PlaceSubarea.objects.create(name='Altstadt', border=MultiPolygon(Polygon((
            (6.99, 50.99), (7.06, 50.99), (7.06, 51.02), (6.99, 51.02), (6.99, 50.99)))))
        assert not suburb.border.point_on_surface.intersects(district.border)
        merge()
        assert merged(district, suburb) == [(False, None), (True, district.id)]

    def test_the_smallest_administrative_border_takes_it_as_a_point(self):
        """Ortsteil Mitte in Bezirk Mitte: the outline and the point in it go to the Ortsteil, as the point did alone."""
        bezirk = area('Mitte', 13.3, 52.48, size=0.1, admin_level=9)
        ortsteil = area('Mitte', 13.36, 52.5, size=0.03, admin_level=10)
        outline = area('Mitte', 13.37, 52.51, size=0.01)
        point = PlaceSubarea.objects.create(name='Mitte', center=Point(13.375, 52.515), node_osm_id=36)
        merge()
        assert merged(bezirk, ortsteil, outline, point) == [
            (False, None), (False, None), (True, ortsteil.id), (True, ortsteil.id)]

    def test_an_area_in_an_administrative_district_of_its_name_goes_to_it(self):
        """Whichever was imported first: the border stays, with its admin_level."""
        quarter = area('Neustadt', 7.1, 51.1)
        district = area('Neustadt', 7.0, 51.0, size=0.2, admin_level=10)
        merge()
        assert merged(quarter, district) == [(True, district.id), (False, None)]

    def test_administrative_borders_of_a_name_are_one_as_before(self):
        """An area of the name touching one of them changes nothing."""
        stadt = Place.objects.create(name='Stadt', border=MultiPolygon(square(7.0, 51.0, 1.0)))
        one = area('Nord', 7.1, 51.8, admin_level=9)
        beside = area('Nord', 7.11, 51.8)
        other = area('Nord', 7.8, 51.8, admin_level=9)
        merge(stadt)
        assert merged(one, beside, other) == [(False, None), (False, None), (True, one.id)]

    def test_an_area_named_as_its_place_adds_nothing_nor_does_its_point(self):
        """Neuhof's quarter Neuhof and the point Neuhof in it: one Neuhof, the place."""
        Place.objects.create(name='Neuhof', border=MultiPolygon(square(9.0, 50.0, 0.2)))
        quarter = area('Neuhof', 9.05, 50.05)
        point = PlaceSubarea.objects.create(name='Neuhof', center=Point(9.055, 50.055), node_osm_id=31)
        assert merge() == (0, 2)
        assert merged(quarter, point) == [(True, None), (True, None)]

    def test_an_administrative_district_named_as_its_place_stays(self):
        """And an area of the name in it, imported first, is the place's: the district is not lost with it."""
        neuhof = Place.objects.create(name='Neuhof', border=MultiPolygon(square(9.0, 50.0, 0.2)))
        quarter = area('Neuhof', 9.05, 50.05)
        district = area('Neuhof', 9.04, 50.04, size=0.05, admin_level=10)
        merge(neuhof)
        assert merged(quarter, district) == [(True, None), (False, None)]

    def test_a_point_beside_an_area_is_another_village_s(self):
        """800 m off a quarter's outline, in the same municipality: a district of its own."""
        Place.objects.create(name='Gemeinde', border=MultiPolygon(square(8.0, 47.0, 0.5)))
        quarter = area('Oberdorf', 8.1, 47.1)
        point = PlaceSubarea.objects.create(name='Oberdorf', center=Point(8.12, 47.105), node_osm_id=32)
        merge()
        assert merged(quarter, point) == [(False, None), (False, None)]

    def test_a_point_beside_an_administrative_border_as_before(self):
        Place.objects.create(name='Düsseldorf', border=MultiPolygon(square(6.7, 51.2, 0.2)))
        district = area('Grafenberg', 6.8, 51.23, admin_level=10)
        point = PlaceSubarea.objects.create(name='Grafenberg', center=Point(6.815, 51.235), node_osm_id=33)
        merge()
        assert merged(point) == [(True, district.id)]

    def test_a_point_of_an_area_merged_since_goes_on(self):
        first, second = area('Graça', 9.1, 38.7), area('Graça', 9.1, 38.7)
        point = PlaceSubarea.objects.create(name='Graça', center=Point(9.105, 38.705), node_osm_id=34,
                                            is_merged=True, merged_into=second)
        merge()
        assert merged(point) == [(True, first.id)]


class TestAdministrativeBordersOfOneName:
    """
    Joined in their place, by its border: its box reaches over the
    neighbours, and two of theirs called Centrum were one row, its border in
    two towns, the streets of one carrying the other's district.
    """

    @pytest.fixture
    def towns(self, db):
        # an L: its box holds the corner where the other two are
        ell = Place.objects.create(name='Ell', border=MultiPolygon(Polygon((
            (0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 3), (0, 0)))))
        beside = Place.objects.create(name='Beside', border=MultiPolygon(square(1.2, 1.2, 0.6)))
        corner = Place.objects.create(name='Corner', border=MultiPolygon(square(2.2, 2.2, 0.6)))
        return ell, beside, corner

    def test_namesakes_of_two_neighbours_stay_two(self, towns):
        one, two = area('Centrum', 1.4, 1.4, 0.1, 10), area('Centrum', 2.4, 2.4, 0.1, 10)
        borders = [one.border.wkt, two.border.wkt]
        merge(*towns)
        assert merged(one, two) == [(False, None), (False, None)]
        assert [one.border.wkt, two.border.wkt] == borders

    def test_namesakes_in_one_place_are_joined(self, towns):
        one, two = area('Mitte', 0.2, 0.2, 0.1, 10), area('Mitte', 0.2, 2.2, 0.1, 10)
        merge(*towns)
        assert merged(one, two) == [(False, None), (True, one.id)]
        assert one.border.area == pytest.approx(0.02)

    def test_an_update_joins_them_again(self, towns):
        """It writes each one's own outline again, and leaves the merged one merged."""
        one, two = area('Mitte', 0.2, 0.2, 0.1, 10), area('Mitte', 0.2, 2.2, 0.1, 10)
        merge(*towns)
        PlaceSubarea.objects.filter(pk=one.pk).update(border=MultiPolygon(square(0.2, 0.2, 0.1)))
        merge(*towns)
        assert merged(one, two) == [(False, None), (True, one.id)]
        assert one.border.area == pytest.approx(0.02)

    def test_an_update_undoes_a_join_of_two_towns(self, towns):
        """A database built before: Warszawa's Centrum merged into Wołomin's, then each one's outline written."""
        one, two = area('Centrum', 1.4, 1.4, 0.1, 10), area('Centrum', 2.4, 2.4, 0.1, 10)
        two.mark_as_merged(into=one)
        merge(*towns)
        assert merged(one, two) == [(False, None), (False, None)]

    @pytest.mark.parametrize('order', ['middle first', 'middle second', 'middle last'])
    @pytest.mark.parametrize('places', ['west first', 'east first'])
    def test_a_district_two_places_hold_is_in_one(self, db, order, places):
        """
        In the smaller, or the first of two alike: by its id or the order of
        the places, it joined West's Rynek and East's.
        """
        west = Place.objects.create(name='West', border=MultiPolygon(square(0, 0, 2)))
        east = Place.objects.create(name='East', border=MultiPolygon(square(1, 0, 2.5)))
        made = {}
        at = {'first': 0.2, 'middle': 1.4, 'last': 2.6}
        names = {'middle first': ('middle', 'first', 'last'), 'middle second': ('first', 'middle', 'last'),
                 'middle last': ('first', 'last', 'middle')}[order]
        for name in names:
            made[name] = area('Rynek', at[name], 0.5, 0.1, 9)
        first, middle, last = made['first'], made['middle'], made['last']
        outline = last.border.wkt
        merge(*((west, east) if places == 'west first' else (east, west)))
        base = min(first, middle, key=lambda district: district.id)
        other = middle if base is first else first
        assert merged(base, other, last) == [(False, None), (True, base.id), (False, None)]
        assert base.border.area == pytest.approx(0.02) and last.border.wkt == outline
