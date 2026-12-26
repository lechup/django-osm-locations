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
        ({'place': 'suburb', 'name': 'Kreis 1', 'boundary': 'administrative', 'admin_level': '9'}, False),
        ({'place': 'village', 'name': 'Raisdorf'}, False),
        ({'landuse': 'residential', 'name': 'Alfama'}, False),
    ])
    def test_a_closed_way_of_a_district(self, importer, tags, expected):
        assert importer._is_way_placesubarea(1, tags, CLOSED) is expected
        assert importer._is_relation_district_area(1, tags, []) is expected

    def test_an_open_way_is_no_area(self):
        assert not BaseImporter._is_way_placesubarea(1, {'place': 'suburb', 'name': 'Alfama'}, OPEN)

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


osmium = pytest.importorskip('osmium')
Node, Way, Relation = osmium.osm.mutable.Node, osmium.osm.mutable.Way, osmium.osm.mutable.Relation


def ring(first, lon, lat, size=0.01):
    corners = [(0, 0), (size, 0), (size, size), (0, size)]
    return [Node(id=first + i, location=(lon + dx, lat + dy)) for i, (dx, dy) in enumerate(corners)]


@pytest.fixture
def extract(tmp_path):
    path = str(tmp_path / 'districts.osm.pbf')
    writer = osmium.SimpleWriter(path)
    for node in ring(1, 19.0, 50.0) + ring(11, 19.1, 50.0) + ring(21, 19.2, 50.0) + ring(31, 19.3, 50.0):
        writer.add(node)
    # a district point inside the area of its name: the same district, twice
    writer.add(Node(id=100, location=(19.005, 50.005), tags={'place': 'suburb', 'name': 'Alfama'}))
    writer.add(Way(id=1, nodes=[1, 2, 3, 4, 1], tags={'place': 'suburb', 'name': 'Alfama'}))
    writer.add(Way(id=2, nodes=[11, 12, 13, 14, 11]))
    writer.add(Way(id=3, nodes=[21, 22, 23, 24, 21], tags={'place': 'neighbourhood', 'name': 'Célula G'}))
    writer.add(Way(id=4, nodes=[31, 32, 33, 34, 31], tags={'place': 'quarter', 'name': 'Ortskern'}))
    writer.add(Relation(id=5, members=[('w', 2, 'outer')], tags={
        'type': 'multipolygon', 'place': 'quarter', 'name': 'Bairro Alto'}))
    writer.close()
    return path


@pytest.mark.django_db
def test_from_an_extract(extract):
    """Read, kept, imported, and the point of the same name folded into its area."""
    importer = PolandImporter('polska', extract)
    with contextlib.redirect_stdout(io.StringIO()):
        importer._parse_and_cache()
        importer._import_relations()
        importer._import_ways()
        importer._import_nodes()
        importer._flush_writes()
    assert BaseImporter._merge_district_points() == (1, 0)
    rows = {(d.name, d.way_osm_id, d.relation_osm_id, d.node_osm_id, d.border is not None, d.is_merged)
            for d in PlaceSubarea.objects.all()}
    assert rows == {('Alfama', 1, None, None, True, False), ('Bairro Alto', None, 5, None, True, False),
                    ('Ortskern', 4, None, None, True, False), ('Alfama', None, None, 100, False, True)}
