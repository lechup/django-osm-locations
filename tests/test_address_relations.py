"""
Addresses on multipolygon relations: a landmark drawn as one -- a church, a
bank, a museum -- carries its address on the relation, which the address
pass read past, so every pack lacked 19 Avenue de la Liberté in Luxembourg
(relation 2169074) and Hallgrímstorg 1 in Reykjavík (relation 6184378).
"""
import pytest

osmium = pytest.importorskip('osmium')

pytestmark = pytest.mark.django_db

Node, Way, Relation = osmium.osm.mutable.Node, osmium.osm.mutable.Way, osmium.osm.mutable.Relation


def sorted_writer(path):
    """A writer whose extract says it is sorted, as Geofabrik's do."""
    header = osmium.io.Header()
    header.set('sorting', 'Type_then_ID')
    return osmium.SimpleWriter(path, header=header)


def square(first, lon, lat, size=0.001):
    corners = [(0, 0), (size, 0), (size, size), (0, size)]
    return [Node(id=first + i, location=(lon + dx, lat + dy)) for i, (dx, dy) in enumerate(corners)]


@pytest.fixture
def extract(tmp_path):
    path = str(tmp_path / 'landmarks.osm.pbf')
    writer = sorted_writer(path)
    for node in (square(1, 19.0, 50.0) + square(11, 19.01, 50.0) + square(21, 19.02, 50.0)
                 + square(31, 19.03, 50.0, size=0.002)):
        writer.add(node)
    writer.add(Node(id=100, location=(19.05, 50.0), tags={'addr:housenumber': '7', 'addr:street': 'Lipowa'}))
    # a building way with its address
    writer.add(Way(id=1, nodes=[1, 2, 3, 4, 1], tags={'building': 'yes', 'addr:housenumber': '1', 'addr:street': 'Lipowa'}))
    # a school drawn as a multipolygon: two buildings 1.4 km apart
    writer.add(Way(id=2, nodes=[11, 12, 13, 14, 11]))
    writer.add(Way(id=3, nodes=[21, 22, 23, 24, 21], tags={'building': 'yes'}))
    writer.add(Way(id=4, nodes=[31, 32, 33, 34, 31]))
    writer.add(Relation(id=5, members=[('w', 2, 'outer'), ('w', 4, 'outer')], tags={
        'type': 'multipolygon', 'building': 'church', 'addr:housenumber': '2', 'addr:street': 'Lipowa'}))
    # a school's grounds drawn as one, not a building: not the school
    writer.add(Relation(id=9, members=[('w', 4, 'outer')], tags={
        'type': 'multipolygon', 'amenity': 'school', 'addr:housenumber': '5', 'addr:street': 'Lipowa'}))
    # one with a house number but nothing to hang it on
    writer.add(Relation(id=6, members=[('w', 3, 'outer')], tags={
        'type': 'multipolygon', 'building': 'yes', 'addr:housenumber': '3'}))
    # a parish with its office's address: a boundary, not the office
    writer.add(Relation(id=8, members=[('w', 2, 'outer')], tags={
        'type': 'boundary', 'boundary': 'religious_administration',
        'addr:housenumber': '4', 'addr:street': 'Lipowa'}))
    # a site is no outline
    writer.add(Relation(id=7, members=[('w', 3, 'outer')], tags={
        'type': 'site', 'addr:housenumber': '9', 'addr:street': 'Lipowa'}))
    writer.close()
    return path


@pytest.fixture
def written(extract, monkeypatch):
    from django_osm_locations.management.commands.importers.poland import PolandImporter

    importer = PolandImporter('polska', extract)
    importer.country_boundary = None
    rows = []
    monkeypatch.setattr(importer, '_upsert', lambda model, field, value, defaults: rows.append(
        (model.__name__, field, value, defaults)))
    monkeypatch.setattr(importer, '_flush_writes', lambda: None)
    importer.import_addresses()
    return rows


def test_a_multipolygons_address_is_read(written):
    relations = [row for row in written if row[1] == 'relation_osm_id']
    assert [(value, defaults['house_number']) for _, _, value, defaults in relations] == [(5, '2')]


def test_at_its_largest_outer_ring_not_between_them(written):
    (_, _, _, defaults), = [row for row in written if row[1] == 'relation_osm_id']
    # the larger square's five points (the first one closing it)
    assert defaults['center'].x == pytest.approx(19.03 + 0.002 * 2 / 5)
    assert defaults['center'].y == pytest.approx(50.0 + 0.002 * 2 / 5)


def test_ways_and_nodes_as_before_and_a_way_only_once(written):
    assert sorted((field, value) for _, field, value, _ in written) == [
        ('node_osm_id', 100), ('relation_osm_id', 5), ('way_osm_id', 1)]


def test_a_parish_is_not_its_office(written):
    # libosmium assembles boundaries too: the parish's average is not the office
    assert 8 not in [value for _, field, value, _ in written if field == 'relation_osm_id']


def test_grounds_are_not_a_building(written):
    assert 9 not in [value for _, field, value, _ in written if field == 'relation_osm_id']


def read(path, monkeypatch):
    from django_osm_locations.management.commands.importers.poland import PolandImporter

    importer = PolandImporter('polska', path)
    importer.country_boundary = None
    rows = []
    monkeypatch.setattr(importer, '_upsert', lambda model, field, value, defaults: rows.append((field, value)))
    monkeypatch.setattr(importer, '_flush_writes', lambda: None)
    importer.import_addresses()
    return rows


def test_an_extract_that_does_not_say_it_is_sorted_is_read_without_them(tmp_path, monkeypatch, capsys):
    """libosmium's area manager raises halfway through ways out of order; the addresses still come."""
    path = str(tmp_path / 'unsorted.osm.pbf')
    writer = osmium.SimpleWriter(path)
    for node in square(1, 19.0, 50.0) + square(11, 19.01, 50.0):
        writer.add(node)
    writer.add(Way(id=7, nodes=[1, 2, 3, 4, 1], tags={'building': 'yes', 'addr:housenumber': '1', 'addr:street': 'Lipowa'}))
    writer.add(Way(id=2, nodes=[11, 12, 13, 14, 11]))
    writer.add(Relation(id=5, members=[('w', 2, 'outer')], tags={
        'type': 'multipolygon', 'building': 'church', 'addr:housenumber': '2', 'addr:street': 'Lipowa'}))
    writer.close()
    rows = read(path, monkeypatch)
    assert ('way_osm_id', 7) in rows and ('relation_osm_id', 5) not in rows
    assert 'does not say it is sorted' in capsys.readouterr().out


def test_a_new_objects_id_is_left_alone(tmp_path, monkeypatch):
    # JOSM gives what it has not uploaded an id below 0
    path = str(tmp_path / 'new.osm.pbf')
    writer = sorted_writer(path)
    for node in square(11, 19.01, 50.0):
        writer.add(node)
    writer.add(Way(id=2, nodes=[11, 12, 13, 14, 11]))
    writer.add(Relation(id=-5, members=[('w', 2, 'outer')], tags={
        'type': 'multipolygon', 'building': 'church', 'addr:housenumber': '2', 'addr:street': 'Lipowa'}))
    writer.close()
    assert read(path, monkeypatch) == []
