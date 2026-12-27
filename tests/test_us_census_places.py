"""
The United States' census-designated places that do not say ``place``.

A town with no government of its own has no administrative boundary; the
Census Bureau draws it, and OSM has 5,330 such boundary=census relations, of
which only the 1,139 with a place tag were taken. Of the towns GeoNames has
and the packs did not, 219 of 740 were these, 1.3 million people:
Florence-Graham (63,000), Security-Widefield, Kendall West. They are places
now where OSM has no town of their name there (the user's choice of
2026-12-26), drawn as boundary=census, boundary=statistical, or the TIGER
import's boundary=administrative ways of 2008.
"""
import contextlib
import io

import pytest
from django.contrib.gis.geos import MultiPolygon, Polygon

from django_osm_locations.management.commands.importers import get_importer
from django_osm_locations.models import Country, Place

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
        # Hawaii's districts: a sixth of the island, no GNIS id, no source
        (census('South Kona', ref='District 7'), False),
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
        ({'boundary': 'census', 'name': 'South Kona'}, False),
        ({'boundary': 'administrative', 'name': 'Fishhook'}, False),
        ({'boundary': 'administrative', 'place': 'locality', 'name': 'Broad Ripple', 'admin_level': '10'}, False),
        # a town's place tag is a place whatever its boundary, as before
        ({'boundary': 'census', 'place': 'village', 'name': 'Kukuihaele CDP'}, True),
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
        assert {'gnis:feature_id', 'source', 'border_type'} <= set(Delaware.whitelist_tags)


def box(x, y, size=0.1):
    return MultiPolygon(Polygon(((x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y))))


class TestWhereOSMHasNoTown:
    @pytest.fixture
    def importer(self):
        instance = Delaware.__new__(Delaware)
        instance.nodes = {}
        return instance

    def town(self, importer, name, x, y, place='village'):
        importer.nodes[len(importer.nodes) + 1] = ({'place': place, 'name': name}, (x, y))

    def keeps(self, importer, tags, kind='relation', border=None):
        importer._town_points_by_name = None
        return importer._keeps_place(kind, tags, border or box(-75.6, 39.0))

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
    path = str(tmp_path / 'delaware.osm.pbf')
    writer = osmium.SimpleWriter(path)
    for first in range(6):
        for node in ring(first * 10 + 1, -75.6 + first * 0.1, 39.0):
            writer.add(node)
    writer.add(Node(id=100, location=(-75.295, 39.005), tags={'place': 'town', 'name': 'Claymont'}))
    writer.add(Node(id=101, location=(-75.195, 39.005), tags={'place': 'city', 'name': 'Arlington'}))

    def outline(way, first, **tags):
        writer.add(Way(id=way, nodes=[first, first + 1, first + 2, first + 3, first], tags=tags))

    outline(1, 1)
    writer.add(Relation(id=1, members=[('w', 1, 'outer')], tags=census('Dover Base Housing', **GNIS)))
    outline(2, 11)
    writer.add(Relation(id=2, members=[('w', 2, 'outer')], tags=census('South Kona', ref='District 7')))
    outline(3, 21, boundary='administrative', place='locality', name='Florence-Graham')
    outline(4, 31)
    writer.add(Relation(id=4, members=[('w', 4, 'outer')], tags=census('Claymont', **GNIS)))
    outline(5, 41)
    writer.add(Relation(id=5, members=[('w', 5, 'outer')], tags={
        'type': 'boundary', 'boundary': 'census', 'name': 'Arlington', 'place': 'locality'}))
    outline(6, 51, boundary='census', name='Pupukea', **TIGER)
    writer.close()
    return path


@pytest.mark.django_db
def test_from_an_extract(extract):
    """Read, kept, and imported where no town of the name is: the town's point stays the place."""
    Country.objects.get_or_create(slug='united-states', defaults={
        'name': 'United States', 'iso2': 'US', 'iso3': 'USA', 'un': 840})
    importer = Delaware('united-states', extract)
    with contextlib.redirect_stdout(io.StringIO()):
        importer._parse_and_cache()
        importer._import_relations()
        importer._import_ways()
        importer._import_nodes()
        importer._flush_writes()
    places = {(p.name, p.relation_osm_id, p.way_osm_id, p.node_osm_id, p.border is not None)
              for p in Place.objects.all()}
    assert places == {
        ('Dover Base Housing', 1, None, None, True),
        ('Florence-Graham', None, 3, None, True),
        ('Pupukea', None, 6, None, True),
        ('Claymont', None, None, 100, False),
        # as before: with its place tag, beside the town of its name
        ('Arlington', 5, None, None, True),
        ('Arlington', None, None, 101, False),
    }
