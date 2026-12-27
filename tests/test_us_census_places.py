"""
The United States' census-designated places that do not say ``place``.

A town with no government of its own has no administrative boundary; the
Census Bureau draws it, and OSM has 5,330 such boundary=census relations, of
which only the 1,139 with a place tag were taken. Of the towns GeoNames has
and the packs did not, 219 of 740 were these, 1.3 million people:
Florence-Graham (63,000), Security-Widefield, Kendall West. They are places
now where OSM has no town of their name there (the user's choice of
2026-12-26), drawn as boundary=census, boundary=statistical, or the TIGER
import's boundary=administrative ways of 2008 -- and where the Census
Bureau's own list has a CDP of their name there (the user's choice of
2026-12-27).
"""
import contextlib
import io
from array import array

import pytest
from django.contrib.gis.geos import MultiPolygon, Point, Polygon

from django_osm_locations.management.commands.importers import get_importer
from django_osm_locations.management.commands.importers.united_states import census_name, census_places
from django_osm_locations.models import Country, Place, PlaceSubarea
from django_osm_locations.utils.same_place import fold

Delaware = get_importer('us-delaware')

CLOSED = [(1, 0), (2, 0), (2, 1), (1, 0)]
OPEN = [(1, 0), (2, 0), (2, 1)]

GNIS = {'gnis:feature_id': '2389754'}
TIGER = {'source': 'TIGER/Line® 2008 Place Shapefiles (http://www.census.gov/geo/www/tiger/)'}


def census(name='Rising Sun-Lebanon', **tags):
    return dict({'type': 'boundary', 'boundary': 'census', 'name': name}, **tags)


class TestWhich:
    @pytest.mark.parametrize('tags,expected', [
        # Delaware's, with a GNIS id
        (census(**GNIS), True),
        (census(**TIGER), True),
        (census(border_type='census_designated_place'), True),
        (census(border_type='hamlet;CDP'), True),
        # Hawaii's districts, a sixth of the island, say no more: the list
        # leaves them out (TestTheCensusList)
        (census('South Kona', ref='District 7'), True),
        (census('Jackson Hole Census County Division', border_type='census_county_division', **GNIS), False),
        (census('Tract 9400', border_type='tribal_census_tract', **GNIS), False),
        # Maryland's
        (dict(census('Oxon Hill-Glassmanor', border_type='census_designated_place'), boundary='statistical'), True),
        (dict(census('Somewhere', border_type='territorial'), boundary='statistical'), False),
        (dict(census('Fishhook', boundary='administrative')), False),
        (census(name=None, **GNIS), False),
        # a level on a census boundary says nothing (Hawaii has one at 8)
        (census(admin_level='8', border_type='census_designated_place'), True),
        # on an administrative one, everything: a neighbourhood at 10
        (dict(census('Broad Ripple', boundary='administrative', admin_level='10',
                     border_type='census_designated_place')), False),
        # what only lists its members is no outline
        (dict(census(**GNIS), type='site'), False),
        # tagged as a district, it is one (test_district_areas)
        (dict(census('Ocean View', border_type='census_designated_place', place='suburb'),
              boundary='statistical'), False),
        # a neighbourhood is no district any import takes as an area: a CDP
        (dict(census('Ocean View', border_type='census_designated_place', place='neighbourhood'),
              boundary='statistical'), True),
    ])
    def test_a_relation(self, tags, expected):
        tags = {k: v for k, v in tags.items() if v is not None}
        assert Delaware._is_relation_place(1, tags, []) is expected

    def test_one_with_a_place_tag_as_before(self):
        """Arlington, Virginia: taken whatever else it says."""
        assert Delaware._is_relation_place(1, {'boundary': 'census', 'name': 'Arlington', 'place': 'locality'}, [])
        assert not Delaware._is_relation_census_designated_place(
            {'type': 'boundary', 'boundary': 'census', 'name': 'Arlington', 'place': 'locality', **GNIS})

    @pytest.mark.parametrize('tags,expected', [
        # Florence-Graham, Vineyard, Security-Widefield: the TIGER import's ways
        ({'boundary': 'administrative', 'place': 'locality', 'name': 'Florence-Graham'}, True),
        ({'boundary': 'census', 'place': 'locality', 'name': 'Pupukea', **TIGER}, True),
        ({'boundary': 'census', 'name': 'Pupukea', **GNIS}, True),
        ({'boundary': 'census', 'name': 'South Kona'}, True),
        ({'boundary': 'administrative', 'name': 'Fishhook'}, False),
        ({'boundary': 'administrative', 'place': 'locality', 'name': 'Broad Ripple', 'admin_level': '10'}, False),
        # a town's place tag is a place whatever its boundary, as before
        ({'boundary': 'census', 'place': 'village', 'name': 'Kukuihaele CDP'}, True),
        # a district's is a district (test_district_areas)
        ({'boundary': 'census', 'place': 'suburb', 'name': 'Kalihi', **GNIS}, False),
        ({'boundary': 'census', 'place': 'neighbourhood', 'name': 'Kalihi', **GNIS}, True),
    ])
    def test_a_closed_way(self, tags, expected):
        assert Delaware._is_way_place(1, tags, CLOSED) is expected

    def test_an_open_way_is_no_outline(self):
        assert not Delaware._is_way_place(1, {'boundary': 'census', 'name': 'Pupukea', **GNIS}, OPEN)

    def test_kept_from_the_extract(self):
        importer = Delaware.__new__(Delaware)
        assert importer._is_relation_to_cache(1, census(**GNIS), [])
        assert importer._is_way_to_cache(1, {'boundary': 'census', 'name': 'Pupukea', **GNIS}, CLOSED)
        assert 'boundary' in Delaware.way_keys_of_interest
        assert 'border_type' in Delaware.whitelist_tags


def box(x, y, size=0.1):
    return MultiPolygon(Polygon(((x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y))))


class EveryName(dict):
    """A Census list with a CDP of every name, of 40 km², inside box(-75.6, 39.0): 96 km²."""

    def get(self, name, default=None):
        return [(Point(-75.55, 39.05), 40.0)]


class TestTheCensusList:
    """Hamakua, a county division with a GNIS id, a CDP drawn in 2008 a city has taken in since: not on it."""

    @pytest.fixture
    def importer(self):
        instance = Delaware.__new__(Delaware)
        instance.nodes, instance.relations, instance.ways = {}, {}, {}
        instance.country_boundary = None
        here = [(Point(-75.55, 39.05), 40.0)]
        instance._census_places = lambda: {'pupukea': here, 'south kona': [(Point(-70.0, 30.0), 40.0)],
                                           census_name('Ewa Beach'): here, census_name('St. Georges'): here,
                                           census_name("St. Mary's"): here, census_name('Aceitunas'): here}
        return instance

    def keeps(self, importer, tags, border=None):
        importer._towns_by_name = importer._drawn_twice_by_name = None
        importer.relations[999] = (tags, [])
        return importer._keeps_place('relation', 999, tags, border or box(-75.6, 39.0))

    def test_on_it(self, importer):
        assert self.keeps(importer, census('Pupukea', **GNIS))
        assert self.keeps(importer, census('Pupukea CDP'))

    def test_written_another_way(self, importer):
        """The list is ASCII, St. for Saint; Puerto Rico's comunidades are on it without the word."""
        assert self.keeps(importer, census('ʻEwa Beach'))
        assert self.keeps(importer, census('Saint Georges'))
        assert self.keeps(importer, census('St Marys'))
        assert self.keeps(importer, census('Aceitunas Comunidad'))
        assert self.keeps(importer, census('Aceitunas'))

    def test_not_on_it(self, importer):
        assert not self.keeps(importer, census('Hamakua', ref='District 1'))
        assert not self.keeps(importer, census('Jackson Hole CCD', **GNIS))

    def test_one_of_its_name_elsewhere_is_not_it(self, importer):
        assert not self.keeps(importer, census('South Kona'))

    def test_much_larger_than_it_is_not_it(self, importer):
        """The Pahrump CCD and the Pahrump CDP: an outline of more than three times its area, and 5 km²."""
        assert self.keeps(importer, census('Pupukea'), box(-75.6, 39.0, 0.11))  # 116 km²
        assert not self.keeps(importer, census('Pupukea'), box(-75.6, 39.0, 0.12))  # 139 km²

    def test_what_is_not_a_designated_place_is_not_looked_up(self, importer):
        assert self.keeps(importer, {'boundary': 'census', 'name': 'Hamakua', 'place': 'locality'})

    def test_the_list(self):
        places = census_places()
        assert sum(len(found) for found in places.values()) > 12000
        claymont, = places['claymont']
        assert claymont[0].distance(Point(-75.46, 39.80)) < 0.01
        assert fold('Florence-Graham') in places and fold('Rising Sun–Lebanon') in places
        assert 'hamakua' not in places
        assert {census_name(name) for name in ('ʻEwa Beach', 'Saint Georges', 'Kāneʻohe', 'Aceitunas comunidad',
                                               'Adjuntas zona urbana')} <= set(places)


class TestWhereOSMHasNoTown:
    @pytest.fixture
    def importer(self):
        instance = Delaware.__new__(Delaware)
        instance.nodes, instance.relations, instance.ways = {}, {}, {}
        instance.country_boundary = None
        instance._census_places = EveryName
        return instance

    def town(self, importer, name, x, y, place='village'):
        importer.nodes[len(importer.nodes) + 1] = ({'place': place, 'name': name}, (x, y))

    def keeps(self, importer, tags, kind='relation', border=None):
        importer._towns_by_name = importer._drawn_twice_by_name = None
        if kind == 'relation':
            importer.relations[999] = (tags, [])
        else:
            importer.ways[999] = (tags, array('d', [0, 0, 1, 0, 1, 1, 0, 0]))
        return importer._keeps_place(kind, 999, tags, border or box(-75.6, 39.0))

    def kept_itself(self, importer, osm_id):
        """A relation of the cache, with its own border."""
        importer._towns_by_name = importer._drawn_twice_by_name = None
        tags, members = importer.relations[osm_id]
        return importer._keeps_place('relation', osm_id, tags, importer._get_border_from_members(members))

    def outline(self, importer, kind, tags, border):
        """A town drawn with a border, as the cache holds it."""
        osm_id = len(importer.relations) + len(importer.ways) + 1
        if kind == 'way':
            ring = [c for xy in border[0].exterior_ring.coords for c in xy]
            importer.ways[osm_id] = (tags, array('d', ring))
        else:
            importer.relations[osm_id] = (tags, [(osm_id, 'w', 'outer')])
            importer._are_all_members_cached = lambda members: True
            importer._get_border_from_members = lambda members: border

    def test_a_town_drawn_with_a_border(self, importer):
        """A town's way, an incorporated place's boundary, Arlington's census one: each is the place."""
        cdp = census('Arlington', **GNIS)
        self.outline(importer, 'way', {'place': 'town', 'name': 'Arlington'}, box(-75.58, 39.02, 0.05))
        assert not self.keeps(importer, cdp)
        importer.ways.clear()
        self.outline(importer, 'relation', {'boundary': 'administrative', 'admin_level': '8', 'name': 'Arlington'},
                     box(-75.65, 38.95, 0.3))
        assert not self.keeps(importer, cdp)
        importer.relations.clear()
        self.outline(importer, 'relation', {'type': 'boundary', 'boundary': 'census', 'name': 'Arlington',
                                            'place': 'locality'}, box(-75.58, 39.02, 0.05))
        assert not self.keeps(importer, cdp)

    def test_not_one_beside_it(self, importer):
        self.outline(importer, 'way', {'place': 'town', 'name': 'Arlington'}, box(-75.4, 39.0, 0.05))
        assert self.keeps(importer, census('Arlington', **GNIS))

    def test_another_designated_place_is_no_town(self, importer):
        """The TIGER way and the census relation of one CDP: both are imported, and _merge_places makes them one."""
        self.outline(importer, 'way', {'boundary': 'administrative', 'place': 'locality', 'name': 'Bear'},
                     box(-75.58, 39.02, 0.05))
        assert self.keeps(importer, census('Bear', **GNIS))

    def test_a_label_its_township_takes_is_no_town(self, importer):
        """Marlboro, the label of Marlboro Township, NJ: never imported, so the Marlboro CDP is the only Marlboro."""
        self.town(importer, 'Marlboro', -75.55, 39.05)
        township = {'boundary': 'administrative', 'admin_level': '8', 'name': 'Marlboro Township'}
        importer.relations[1] = (township, [(1, 'n', 'label')])
        importer._get_center_node_id_from_members = lambda members: 1 if members == [(1, 'n', 'label')] else None
        importer._are_all_members_cached = lambda members: True
        importer._get_border_from_members = lambda members: box(-75.7, 38.9, 0.4) if members else None
        assert self.keeps(importer, census('Marlboro', **GNIS))
        # a township that is not imported, its ring open: its label is a town
        importer._get_border_from_members = lambda members: None
        assert not self.keeps(importer, census('Marlboro', **GNIS))

    def test_a_town_s_label_in_it(self, importer):
        """
        Town X drawn as a relation, its centre outside the CDP X and not round
        its inner point, its label in it: _merge_places would fold the town
        into the CDP by the label, its centre.
        """
        self.town(importer, 'Hamlet', -75.505, 39.005)
        town = {'boundary': 'administrative', 'admin_level': '8', 'name': 'Arlington'}
        importer.relations[1] = (town, [(1, 'n', 'label'), (1, 'w', 'outer')])
        importer._get_center_node_id_from_members = lambda members: 1 if (1, 'n', 'label') in members else None
        importer._are_all_members_cached = lambda members: True
        importer._get_border_from_members = lambda members: box(-75.51, 39.0, 0.3) if members else None
        assert not self.keeps(importer, census('Arlington', **GNIS))

    def test_one_drawn_twice_under_two_spellings_is_taken_once(self, importer):
        """Kukuihaele and the Kukuihaele CDP; Rising Sun–Lebanon and Rising Sun-Lebanon: the relation, not the way."""
        importer._are_all_members_cached = lambda members: True
        importer._get_border_from_members = lambda members: box(-75.58, 39.02, 0.05) if members else None
        importer.relations[5] = (census('Kukuihaele', **GNIS), [(5, 'w', 'outer')])
        way = {'boundary': 'census', 'name': 'Kukuihaele CDP', **TIGER}
        assert not self.keeps(importer, way, kind='way')
        assert self.kept_itself(importer, 5)
        # two relations: the first
        importer.relations[5] = (census('Rising Sun–Lebanon', **GNIS), [(5, 'w', 'outer')])
        assert not self.keeps(importer, census('Rising Sun-Lebanon', **GNIS))

    def test_not_for_one_left_out_for_the_list(self, importer):
        """Kukuihaele CDP, the relation, drawn over 3 times the list's area: the way is the CDP."""
        importer._are_all_members_cached = lambda members: True
        importer._get_border_from_members = lambda members: box(-75.6, 39.0, 0.2) if members else None
        importer.relations[5] = (census('Kukuihaele CDP', **GNIS), [(5, 'w', 'outer')])
        assert not self.keeps(importer, census('Kukuihaele CDP', **GNIS), border=box(-75.6, 39.0, 0.2))
        assert self.keeps(importer, {'boundary': 'census', 'name': 'Kukuihaele', **TIGER}, kind='way')

    def test_one_spelling_twice_too(self, importer):
        """
        Bear, the relation redrawn and the TIGER way of 2008, shifted: the way's
        centre may lie outside the relation, where _merge_places would leave both.
        """
        importer._are_all_members_cached = lambda members: True
        importer._get_border_from_members = lambda members: box(-75.58, 39.02, 0.05) if members else None
        importer.relations[5] = (census('Bear', **GNIS), [(5, 'w', 'outer')])
        way = {'boundary': 'administrative', 'place': 'locality', 'name': 'Bear'}
        assert not self.keeps(importer, way, kind='way', border=box(-75.6, 39.0, 0.07))
        assert self.kept_itself(importer, 5)

    def test_a_town_over_the_state_line_is_not_the_state_s(self, importer):
        """Its point is left out of the state's pack, so the CDP is not left out for it."""
        self.town(importer, 'Delmar', -75.55, 39.05)
        importer._within_country = lambda geometry: False
        assert self.keeps(importer, census('Delmar', **GNIS))

    def test_none_of_its_name(self, importer):
        self.town(importer, 'Dover', -75.55, 39.05)
        assert self.keeps(importer, census('Dover Base Housing', **GNIS))

    def test_a_town_of_its_name_in_it_is_the_place(self, importer):
        """Claymont the town's point in the Claymont CDP: the point stays, the CDP is left out."""
        self.town(importer, 'Claymont', -75.55, 39.05, place='town')
        assert not self.keeps(importer, census('Claymont', **GNIS))

    def test_just_outside_it_too(self, importer):
        self.town(importer, 'Claymont', -75.6003, 39.05)
        assert not self.keeps(importer, census('Claymont', **GNIS))

    def test_not_further(self, importer):
        """Pike Creek's hamlet point lies in Pike Creek Valley, not in the Pike Creek CDP."""
        self.town(importer, 'Pike Creek', -75.61, 39.05, place='hamlet')
        assert self.keeps(importer, census('Pike Creek', **GNIS))

    def test_written_another_way(self, importer):
        """Rising Sun–Lebanon the village, with a dash; Kukuihaele and the Kukuihaele CDP."""
        self.town(importer, 'Rising Sun–Lebanon', -75.55, 39.05)
        self.town(importer, 'Kukuihaele', -75.56, 39.05)
        assert not self.keeps(importer, census('Rising Sun-Lebanon', **GNIS))
        assert not self.keeps(importer, census('Kukuihaele CDP', **GNIS))

    def test_a_town_written_as_the_census_does_not(self, importer):
        """Kāneʻohe the town in the Kaneohe CDP; St. Georges in Saint Georges."""
        self.town(importer, 'Kāneʻohe', -75.55, 39.05, place='town')
        self.town(importer, 'St. Georges', -75.56, 39.05)
        assert not self.keeps(importer, census('Kaneohe', **GNIS))
        assert not self.keeps(importer, census('Saint Georges', **GNIS))

    def test_a_town_of_another_name_is_not_it(self, importer):
        """Oxon Hill in Oxon Hill-Glassmanor."""
        self.town(importer, 'Oxon Hill', -75.55, 39.05, place='town')
        assert self.keeps(importer, census('Oxon Hill-Glassmanor', border_type='census_designated_place'))

    def test_a_neighbourhood_point_is_no_town(self, importer):
        """Highland Acres the neighbourhood: the pack has no place of that name."""
        self.town(importer, 'Highland Acres', -75.55, 39.05, place='neighbourhood')
        assert self.keeps(importer, census('Highland Acres', **GNIS))

    def test_the_ones_with_a_place_tag_as_before(self, importer):
        self.town(importer, 'Arlington', -75.55, 39.05, place='city')
        assert self.keeps(importer, {'boundary': 'census', 'name': 'Arlington', 'place': 'locality'})

    def test_a_way_too(self, importer):
        self.town(importer, 'Florence-Graham', -75.55, 39.05)
        tiger = {'boundary': 'administrative', 'place': 'locality', 'name': 'Florence-Graham'}
        assert not self.keeps(importer, tiger, kind='way')
        importer.nodes.clear()
        assert self.keeps(importer, tiger, kind='way')


osmium = pytest.importorskip('osmium')
Node, Way, Relation = osmium.osm.mutable.Node, osmium.osm.mutable.Way, osmium.osm.mutable.Relation


def ring(first, lon, lat, size=0.01):
    corners = [(0, 0), (size, 0), (size, size), (0, size)]
    return [Node(id=first + i, location=(lon + dx, lat + dy)) for i, (dx, dy) in enumerate(corners)]


@pytest.fixture
def extract(tmp_path):
    return write_extract(str(tmp_path / 'delaware.osm.pbf'))


def write_extract(path, claymont=True):
    writer = osmium.SimpleWriter(path)
    for first in range(8):
        for node in ring(first * 10 + 1, -75.6 + first * 0.1, 39.0):
            writer.add(node)
    if claymont:
        writer.add(Node(id=100, location=(-75.295, 39.005), tags={'place': 'town', 'name': 'Claymont'}))
    writer.add(Node(id=101, location=(-75.195, 39.005), tags={'place': 'city', 'name': 'Arlington'}))

    def outline(way, first, **tags):
        writer.add(Way(id=way, nodes=[first, first + 1, first + 2, first + 3, first], tags=tags))

    outline(1, 1)
    writer.add(Relation(id=1, members=[('w', 1, 'outer')], tags=census('Dover Base Housing', **GNIS)))
    outline(2, 11)
    # not on the Census list
    writer.add(Relation(id=2, members=[('w', 2, 'outer')], tags=census('South Kona', ref='District 7')))
    outline(3, 21, boundary='administrative', place='locality', name='Florence-Graham')
    outline(4, 31)
    writer.add(Relation(id=4, members=[('w', 4, 'outer')], tags=census('Claymont', **GNIS)))
    outline(5, 41)
    writer.add(Relation(id=5, members=[('w', 5, 'outer')], tags={
        'type': 'boundary', 'boundary': 'census', 'name': 'Arlington', 'place': 'locality'}))
    outline(6, 51, boundary='census', name='Pupukea', **TIGER)
    # Maryland's: a town of another name as its label is a town of its own
    writer.add(Node(id=102, location=(-74.995, 39.005), tags={'place': 'town', 'name': 'Oxon Hill'}))
    outline(7, 61)
    writer.add(Relation(id=7, members=[('w', 7, 'outer'), ('n', 102, 'label')], tags=dict(census(
        'Oxon Hill-Glassmanor', border_type='census_designated_place'), boundary='statistical')))
    # a census outline tagged as a district is one
    outline(8, 71, boundary='census', place='suburb', name='Kalihi', **GNIS)
    writer.close()
    return path


def on_the_list(importer):
    """The extract's CDPs on the Census list, at their outlines: ring() of 1 km²."""
    names = ['Dover Base Housing', None, 'Florence-Graham', 'Claymont', None, 'Pupukea', 'Oxon Hill-Glassmanor']
    importer._census_places = lambda: {fold(name): [(Point(-75.595 + n * 0.1, 39.005), 1.0)]
                                       for n, name in enumerate(names) if name}


def united_states():
    Country.objects.get_or_create(slug='united-states', defaults={
        'name': 'United States', 'iso2': 'US', 'iso3': 'USA', 'un': 840})


@pytest.mark.django_db
def test_from_an_extract(extract):
    """Read, kept, and imported where no town of the name is: the town's point stays the place."""
    united_states()
    importer = Delaware('united-states', extract)
    on_the_list(importer)
    with contextlib.redirect_stdout(io.StringIO()):
        importer._parse_and_cache()
        importer._import_relations()
        importer._import_ways()
        importer._import_nodes()
        importer._flush_writes()
    places = {(p.name, p.relation_osm_id, p.way_osm_id, p.node_osm_id, p.border is not None)
              for p in Place.objects.all()}
    assert set(PlaceSubarea.objects.values_list('name', 'way_osm_id')) == {('Kalihi', 8)}
    assert places == {
        ('Oxon Hill-Glassmanor', 7, None, None, True),
        ('Oxon Hill', None, None, 102, False),
        ('Dover Base Housing', 1, None, None, True),
        ('Florence-Graham', None, 3, None, True),
        ('Pupukea', None, 6, None, True),
        ('Claymont', None, None, 100, False),
        # as before: with its place tag, beside the town of its name
        ('Arlington', 5, None, None, True),
        ('Arlington', None, None, 101, False),
    }


def run_import(path):
    importer = Delaware('united-states', path)
    on_the_list(importer)
    with contextlib.redirect_stdout(io.StringIO()):
        importer._parse_and_cache()
        importer._import_relations()
        importer._import_ways()
        importer._import_nodes()
        importer._flush_writes()
        # the import dies in the address pass; --merge-only: another
        # importer, which has parsed nothing
        Delaware('united-states', path).do_merge()


@pytest.mark.django_db
def test_an_update_leaves_out_what_a_run_before_it_took(extract, tmp_path):
    """
    The Claymont CDP, imported before OSM had the town's point: once it has,
    the point is the place, and the CDP is flagged merged -- not deleted, and
    not the place the point is folded into. Flagged by the import, so a
    merge run on its own sees it too; unflagged once taken again.
    """
    united_states()
    country = Country.objects.get(slug='united-states')
    earlier = Place.objects.create(country=[[country.name, country.slug]], name='Claymont', relation_osm_id=4,
                                   border=box(-75.3, 39.0, 0.01), center=Point(-75.295, 39.005))
    run_import(extract)
    earlier.refresh_from_db()
    assert earlier.is_merged
    town = Place.objects.get(node_osm_id=100)
    assert not town.is_merged
    assert set(Place.objects.not_merged().filter(name='Claymont').values_list('node_osm_id', flat=True)) == {100}
    # OSM deletes the town's point; an update does not delete its row, which
    # stays the place
    later = write_extract(str(tmp_path / 'later.osm.pbf'), claymont=False)
    run_import(later)
    earlier.refresh_from_db()
    assert earlier.is_merged
    # with no place of its name there, the CDP is the place again
    Place.objects.filter(node_osm_id=100).delete()
    run_import(later)
    earlier.refresh_from_db()
    assert not earlier.is_merged
