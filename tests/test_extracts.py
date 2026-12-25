"""
Two extracts read as one: Spain's Canary Islands come from Africa's.

The merge has to keep each file's order, write a shared object once, and do it
without holding either file in memory.
"""
import os

import pytest

osmium = pytest.importorskip('osmium')

from django_osm_locations.utils.extracts import cut_extract, is_stale, merge_extracts  # noqa: E402

Node = osmium.osm.mutable.Node
Way = osmium.osm.mutable.Way
Relation = osmium.osm.mutable.Relation


def extract(path, objects):
    writer = osmium.SimpleWriter(str(path))
    for obj in objects:
        writer.add(obj)
    writer.close()
    return str(path)


def node(id, version=1, x=0.0):
    return Node(id=id, version=version, location=(x, 0.0), tags={'v': str(version)})


def contents(path):
    return [(obj.type_str(), obj.id, obj.version) for obj in osmium.FileProcessor(path)]


@pytest.fixture
def mainland(tmp_path):
    return extract(tmp_path / 'spain.osm.pbf', [
        node(1), node(2), node(5),
        Way(id=10, version=1, nodes=[1, 2]),
        Relation(id=100, version=1, members=[('w', 10, 'outer')]),
    ])


@pytest.fixture
def islands(tmp_path):
    return extract(tmp_path / 'canary-islands.osm.pbf', [
        node(3), node(5), node(7),
        Way(id=11, version=1, nodes=[3, 7]),
        # the country's relation, newer in this extract
        Relation(id=100, version=2, members=[('w', 10, 'outer'), ('w', 11, 'outer')]),
    ])


class TestMerge:
    def test_everything_from_both_in_one_sorted_file(self, tmp_path, mainland, islands):
        out = str(tmp_path / 'spain-merged.osm.pbf')
        merge_extracts([mainland, islands], out)
        assert contents(out) == [
            ('n', 1, 1), ('n', 2, 1), ('n', 3, 1), ('n', 5, 1), ('n', 7, 1),
            ('w', 10, 1), ('w', 11, 1),
            ('r', 100, 2),
        ]

    def test_an_object_in_both_is_written_once_in_its_newest_version(
            self, tmp_path, mainland, islands):
        out = str(tmp_path / 'spain-merged.osm.pbf')
        written = merge_extracts([mainland, islands], out)
        assert written == 8
        members = [len(obj.members) for obj in osmium.FileProcessor(out, osmium.osm.RELATION)]
        assert members == [2]

    def test_the_tags_come_through(self, tmp_path, mainland, islands):
        out = str(tmp_path / 'spain-merged.osm.pbf')
        merge_extracts([mainland, islands], out)
        tags = {obj.id: obj.tags.get('v') for obj in osmium.FileProcessor(out, osmium.osm.NODE)}
        assert tags[7] == '1'

    def test_no_partial_file_is_left_behind(self, tmp_path, mainland, islands):
        out = tmp_path / 'spain-merged.osm.pbf'
        merge_extracts([mainland, islands], str(out))
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith('.part')] == []


class TestStale:
    def test_missing_is_stale(self, tmp_path, mainland):
        assert is_stale(str(tmp_path / 'nothing.osm.pbf'), [mainland])

    def test_older_than_a_source_is_stale(self, tmp_path, mainland, islands):
        import os
        out = str(tmp_path / 'spain-merged.osm.pbf')
        merge_extracts([mainland, islands], out)
        assert not is_stale(out, [mainland, islands])
        os.utime(islands, (os.path.getmtime(out) + 10,) * 2)
        assert is_stale(out, [mainland, islands])


class TestCut:
    """San Marino's corner of Italy, without indexing the rest of it."""

    @pytest.fixture
    def italy(self, tmp_path):
        return extract(tmp_path / 'italy.osm.pbf', [
            node(1, x=0.5), node(2, x=0.6),      # inside the corner
            node(3, x=5.0),                      # outside, on a way that enters it
            node(4, x=9.0), node(5, x=9.5),      # far away
            Way(id=10, version=1, nodes=[1, 2]),
            Way(id=11, version=1, nodes=[2, 3]),
            Way(id=12, version=1, nodes=[4, 5]),
            Relation(id=100, version=1, members=[('w', 10, 'outer'), ('w', 11, 'outer')]),
            Relation(id=101, version=1, members=[('w', 12, 'outer')]),
            # reaching past the corner: comes through with members missing
            Relation(id=102, version=1, members=[('w', 11, 'outer'), ('w', 12, 'outer')]),
        ])

    def test_the_corner_and_what_it_touches(self, tmp_path, italy):
        out = str(tmp_path / 'san-marino-cut.osm.pbf')
        cut_extract(italy, (0.0, -1.0, 1.0, 1.0), out)
        assert [(t, i) for t, i, _ in contents(out)] == [
            ('n', 1), ('n', 2), ('n', 3), ('w', 10), ('w', 11), ('r', 100), ('r', 102),
        ]

    def test_a_way_leaving_the_corner_keeps_its_far_node(self, tmp_path, italy):
        out = str(tmp_path / 'cut.osm.pbf')
        cut_extract(italy, (0.0, -1.0, 1.0, 1.0), out)
        far = [obj.location.lon for obj in osmium.FileProcessor(out, osmium.osm.NODE) if obj.id == 3]
        assert far == [5.0]

    def test_an_empty_corner_writes_an_empty_file(self, tmp_path, italy):
        out = str(tmp_path / 'cut.osm.pbf')
        assert cut_extract(italy, (50.0, 50.0, 51.0, 51.0), out) == 0
        assert contents(out) == []


class TestBordersOnly:
    """The state lines the state extracts cut off, read out of the country's."""

    @pytest.fixture
    def country(self, tmp_path):
        return extract(tmp_path / 'us.osm.pbf', [
            node(1, x=0.0), node(2, x=1.0), node(3, x=2.0), node(4, x=9.0),
            Way(id=10, version=1, nodes=[1, 2]), Way(id=11, version=1, nodes=[2, 3]),
            Way(id=12, version=1, nodes=[3, 4]),
            Relation(id=100, version=1, members=[('w', 10, 'outer'), ('w', 11, 'outer')],
                     tags={'admin_level': '4', 'ISO3166-2': 'US-WY'}),
            Relation(id=101, version=1, members=[('w', 12, 'outer')],
                     tags={'admin_level': '6', 'name': 'a county'}),
        ])

    def test_only_what_is_asked_for_with_everything_it_needs(self, tmp_path, country):
        from django_osm_locations.utils.extracts import relations_extract

        out = str(tmp_path / 'us-borders.osm.pbf')
        relations_extract(country, out, lambda tags: tags.get('admin_level') == '4')
        assert [(t, i) for t, i, _ in contents(out)] == [
            ('n', 1), ('n', 2), ('n', 3), ('w', 10), ('w', 11), ('r', 100)]

    def test_a_way_the_country_lacks_is_filled_in_from_a_neighbour(self, tmp_path):
        """Alaska's ring stays open without the 150 m of it on the Yukon coast."""
        from django_osm_locations.utils.extracts import relations_extract

        country = extract(tmp_path / 'us.osm.pbf', [
            node(1, x=0.0), node(2, x=1.0),
            Way(id=10, version=1, nodes=[1, 2]),
            Relation(id=100, version=1, members=[('w', 10, 'outer'), ('w', 11, 'outer')],
                     tags={'admin_level': '4', 'ISO3166-2': 'US-AK'}),
        ])
        yukon = extract(tmp_path / 'yukon.osm.pbf', [
            node(2, x=1.0), node(3, x=2.0), node(8, x=8.0),
            Way(id=11, version=1, nodes=[2, 3]),
            Way(id=12, version=1, nodes=[3, 8]),     # not a member: stays behind
        ])
        out = str(tmp_path / 'us-borders.osm.pbf')
        written, missing = relations_extract(
            country, out, lambda tags: tags.get('admin_level') == '4', fill_from=[yukon])
        assert [(t, i) for t, i, _ in contents(out)] == [
            ('n', 1), ('n', 2), ('n', 3), ('w', 10), ('w', 11), ('r', 100)]
        assert written == 6
        assert missing == []
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            'us-borders.osm.pbf', 'us.osm.pbf', 'yukon.osm.pbf']

    def test_a_way_in_no_extract_is_named(self, tmp_path, country):
        from django_osm_locations.utils.extracts import relations_extract

        broken = extract(tmp_path / 'broken.osm.pbf', [
            node(1), node(2), Way(id=10, version=1, nodes=[1, 2]),
            Relation(id=100, version=1, members=[('w', 10, 'outer'), ('w', 99, 'outer')],
                     tags={'admin_level': '4'}),
        ])
        _, missing = relations_extract(broken, str(tmp_path / 'out.osm.pbf'),
                                       lambda tags: tags.get('admin_level') == '4')
        assert missing == [99]

    def test_alaska_is_filled_in_from_yukon(self):
        from django_osm_locations.management.commands.importers import get_importer

        assert get_importer('us-alaska').borders_fill_from == ('north-america/canada/yukon',)

    def test_a_state_reads_its_borders_from_the_country(self):
        from django_osm_locations.management.commands.importers import get_importer

        importer = get_importer('us-wyoming')
        assert importer.borders_from == 'north-america/us'
        assert importer.is_border_relation(
            {'boundary': 'administrative', 'admin_level': '4', 'ISO3166-2': 'US-WY'})
        assert importer.is_border_relation({'boundary': 'administrative', 'admin_level': '6'})
        assert not importer.is_border_relation({'boundary': 'administrative', 'admin_level': '8'})
        assert get_importer('poland').borders_from is None


class TestTheyKeepSayingTheyAreSorted:
    """The importer reads addresses on multipolygons only from an extract that says it is sorted."""

    @staticmethod
    def sorted_extract(path, objects):
        header = osmium.io.Header()
        header.set('sorting', 'Type_then_ID')
        writer = osmium.SimpleWriter(str(path), header=header)
        for obj in objects:
            writer.add(obj)
        writer.close()
        return str(path)

    def test_a_merge_of_sorted_extracts_says_so(self, tmp_path):
        from django_osm_locations.utils.extracts import is_sorted

        one = self.sorted_extract(tmp_path / 'one.osm.pbf', [node(1), node(3)])
        two = self.sorted_extract(tmp_path / 'two.osm.pbf', [node(2)])
        out = str(tmp_path / 'merged.osm.pbf')
        merge_extracts([one, two], out)
        assert is_sorted(one) and is_sorted(out)

    def test_not_where_one_of_them_does_not(self, tmp_path):
        from django_osm_locations.utils.extracts import is_sorted

        one = self.sorted_extract(tmp_path / 'one.osm.pbf', [node(1)])
        two = extract(tmp_path / 'two.osm.pbf', [node(2)])
        out = str(tmp_path / 'merged.osm.pbf')
        merge_extracts([one, two], out)
        assert not is_sorted(two) and not is_sorted(out)

    def test_a_cut_says_so(self, tmp_path):
        from django_osm_locations.utils.extracts import is_sorted

        whole = self.sorted_extract(tmp_path / 'whole.osm.pbf', [node(1, x=0.5), node(2, x=5.0)])
        out = str(tmp_path / 'corner.osm.pbf')
        cut_extract(whole, (0.0, -1.0, 1.0, 1.0), out)
        assert is_sorted(out)

    def test_one_written_before_it_said_so_is_written_again(self, tmp_path):
        """A merge from before 0.4.28 would keep the importer from the addresses on multipolygons."""
        from django_osm_locations.utils.extracts import is_sorted

        one = self.sorted_extract(tmp_path / 'one.osm.pbf', [node(1)])
        out = extract(tmp_path / 'merged.osm.pbf', [node(1)])
        os.utime(out, (os.path.getmtime(one) + 10,) * 2)
        assert is_stale(out, [one])
        merge_extracts([one], out)
        assert is_sorted(out) and not is_stale(out, [one])

    def test_by_what_it_is_written_from(self, tmp_path):
        """The borders are written from the country's extract, newer than them or not."""
        country = extract(tmp_path / 'us.osm.pbf', [node(1)])
        neighbour = self.sorted_extract(tmp_path / 'yukon.osm.pbf', [node(2)])
        out = extract(tmp_path / 'borders.osm.pbf', [node(1)])
        os.utime(out, (os.path.getmtime(neighbour) + 10,) * 2)
        assert is_stale(out, [neighbour])
        assert not is_stale(out, [neighbour], sorted_from=[country, neighbour])

    def test_nothing_to_go_by_says_nothing(self, tmp_path):
        out = extract(tmp_path / 'borders.osm.pbf', [node(1)])
        assert not is_stale(out, [])

    def test_not_from_sources_that_do_not_say_so(self, tmp_path):
        one = extract(tmp_path / 'one.osm.pbf', [node(1)])
        out = extract(tmp_path / 'merged.osm.pbf', [node(1)])
        os.utime(out, (os.path.getmtime(one) + 10,) * 2)
        assert not is_stale(out, [one])
