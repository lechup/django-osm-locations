"""
BatchUpserter -- the buffered replacement for per-object update_or_create.

Writing a country's streets one update_or_create at a time was the single
slowest part of an import, costing a SELECT plus an INSERT/UPDATE round trip per
row. These pin the semantics that has to be preserved: an existing row is
updated in place rather than duplicated, and the _presave_* hooks still run even
though bulk_create/bulk_update bypass Model.save().
"""
import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point

from django_osm_locations.management.commands.importers.base import BatchUpserter
from django_osm_locations.models import Place, Street

from .conftest import square

pytestmark = pytest.mark.django_db


def line(offset=0.0):
    return MultiLineString(LineString((offset, offset), (offset + 0.1, offset + 0.1)))


class TestDerivedFields:
    def test_derived_from_hook_names(self):
        writer = BatchUpserter(Street, 'way_osm_id')
        assert writer.derived_fields == {'bbox', 'center', 'length', 'slug'}

    def test_place_derives_area_and_population(self):
        writer = BatchUpserter(Place, 'relation_osm_id')
        assert writer.derived_fields == {'area', 'bbox', 'center', 'population', 'slug'}


class TestInsert:
    def test_creates_rows_on_flush(self):
        writer = BatchUpserter(Street, 'way_osm_id')
        writer.add(1, {'name': 'Abbey Road', 'lines': line()})
        assert Street.objects.count() == 0, 'nothing should be written before flush'

        writer.flush()
        assert Street.objects.count() == 1
        assert writer.created == 1

    def test_presave_hooks_run_on_create(self):
        """bulk_create bypasses save(), so the hooks must be invoked explicitly."""
        writer = BatchUpserter(Street, 'way_osm_id')
        writer.add(1, {'name': 'Kraków Street', 'lines': line()})
        writer.flush()

        street = Street.objects.get(way_osm_id=1)
        assert street.slug == 'krakow-street'
        assert street.length > 0
        assert street.center is not None
        assert len(street.bbox) == 4

    def test_flushes_automatically_at_batch_size(self):
        writer = BatchUpserter(Street, 'way_osm_id', batch_size=3)
        for osm_id in range(1, 4):
            writer.add(osm_id, {'name': 'S%d' % osm_id, 'lines': line(osm_id / 100)})
        assert Street.objects.count() == 3, 'should flush without an explicit call'

    def test_flush_is_idempotent_when_empty(self):
        writer = BatchUpserter(Street, 'way_osm_id')
        writer.flush()
        writer.flush()
        assert Street.objects.count() == 0


class TestUpdate:
    def test_updates_existing_row_instead_of_duplicating(self):
        Street.objects.create(way_osm_id=1, name='Old Name', lines=line())
        original = Street.objects.get(way_osm_id=1)

        writer = BatchUpserter(Street, 'way_osm_id')
        writer.add(1, {'name': 'New Name', 'lines': line(0.5)})
        writer.flush()

        assert Street.objects.count() == 1
        refreshed = Street.objects.get(way_osm_id=1)
        assert refreshed.id == original.id
        assert refreshed.name == 'New Name'
        assert writer.updated == 1
        assert writer.created == 0

    def test_mixed_batch_splits_creates_and_updates(self):
        Street.objects.create(way_osm_id=1, name='Existing', lines=line())

        writer = BatchUpserter(Street, 'way_osm_id')
        writer.add(1, {'name': 'Updated', 'lines': line()})
        writer.add(2, {'name': 'Brand New', 'lines': line(0.2)})
        writer.flush()

        assert writer.created == 1
        assert writer.updated == 1
        assert Street.objects.count() == 2
        assert Street.objects.get(way_osm_id=1).name == 'Updated'

    def test_last_write_wins_within_a_batch(self):
        """Matches repeated update_or_create on the same key."""
        writer = BatchUpserter(Street, 'way_osm_id')
        writer.add(1, {'name': 'First', 'lines': line()})
        writer.add(1, {'name': 'Second', 'lines': line()})
        writer.flush()

        assert Street.objects.count() == 1
        assert Street.objects.get(way_osm_id=1).name == 'Second'


class TestAnUnchangedRowIsNotWritten:
    """
    An import run again over its own rows rewrote every one: Poland's 492,200
    register houses, unchanged, took 36 minutes of a second run.
    """

    @staticmethod
    def updates(writer, rows):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as queries:
            for key, defaults in rows:
                writer.add(key, defaults)
            writer.flush()
        return [q['sql'] for q in queries if q['sql'].startswith('UPDATE')]

    def test_the_same_values_again_write_nothing(self):
        # the import's line has no SRID; the row read back has the field's
        writer = BatchUpserter(Street, 'way_osm_id')
        writer.add(1, {'name': 'Abbey Road', 'lines': line()})
        writer.flush()
        writer = BatchUpserter(Street, 'way_osm_id')
        assert self.updates(writer, [(1, {'name': 'Abbey Road', 'lines': line()})]) == []
        assert (writer.unchanged, writer.updated, writer.created) == (1, 0, 0)

    def test_a_point_with_its_srid_too(self):
        from django_osm_locations.models import Address

        defaults = {'name': 'Łąkowa 5', 'house_number': '5', 'street_name': 'Łąkowa',
                    'center': Point(19.94, 50.06, srid=4326)}
        writer = BatchUpserter(Address, 'registry_id')
        writer.add('PRG:1', dict(defaults))
        writer.flush()
        writer = BatchUpserter(Address, 'registry_id')
        assert self.updates(writer, [('PRG:1', dict(defaults))]) == []
        assert writer.unchanged == 1

    def test_one_field_changed_writes_the_row(self):
        Street.objects.create(way_osm_id=1, name='Abbey Road', lines=line())
        writer = BatchUpserter(Street, 'way_osm_id')
        assert len(self.updates(writer, [(1, {'name': 'Abbey Road', 'lines': line(0.5)})])) == 1
        assert writer.updated == 1
        assert Street.objects.get(way_osm_id=1).bbox == list(line(0.5).extent)

    def test_a_derived_field_out_of_step_writes_the_row(self):
        """What the update writes is the import's fields and those the hooks
        derive: a bbox left wrong is written again, as it was before."""
        writer = BatchUpserter(Street, 'way_osm_id')
        writer.add(1, {'name': 'Abbey Road', 'lines': line()})
        writer.flush()
        Street.objects.filter(way_osm_id=1).update(bbox=[0, 0, 0, 0])
        writer = BatchUpserter(Street, 'way_osm_id')
        assert len(self.updates(writer, [(1, {'name': 'Abbey Road', 'lines': line()})])) == 1
        assert Street.objects.get(way_osm_id=1).bbox == list(line().extent)

    def test_in_a_batch_only_the_changed_are_written(self):
        writer = BatchUpserter(Street, 'way_osm_id')
        for osm_id in (1, 2, 3):
            writer.add(osm_id, {'name': 'Road {}'.format(osm_id), 'lines': line()})
        writer.flush()
        writer = BatchUpserter(Street, 'way_osm_id')
        self.updates(writer, [(1, {'name': 'Road 1', 'lines': line()}),
                              (2, {'name': 'Road two', 'lines': line()}),
                              (3, {'name': 'Road 3', 'lines': line()}),
                              (4, {'name': 'Road 4', 'lines': line()})])
        assert (writer.unchanged, writer.updated, writer.created) == (2, 1, 1)
        assert Street.objects.get(way_osm_id=2).name == 'Road two'

    def test_a_border_the_same_writes_nothing(self):
        writer = BatchUpserter(Place, 'relation_osm_id')
        writer.add(7, {'name': 'Douglas', 'border': MultiPolygon(square(1, 1))})
        writer.flush()
        writer = BatchUpserter(Place, 'relation_osm_id')
        assert self.updates(writer, [(7, {'name': 'Douglas', 'border': MultiPolygon(square(1, 1))})]) == []
        assert writer.unchanged == 1


class TestACentreOfAChangedLine:
    """
    The hook keeps a centre already there and the areas pass moves one only
    off its line: a way extended past its old centre would keep it.
    """

    A_B_C = MultiLineString(LineString((20.0, 50.0), (20.01, 50.0), (20.02, 50.0)))
    A_TO_E = MultiLineString(LineString((20.0, 50.0), (20.01, 50.0), (20.02, 50.0),
                                        (20.03, 50.0), (20.04, 50.0)))

    def written(self, rows):
        for defaults in rows:
            writer = BatchUpserter(Street, 'way_osm_id')
            writer.add(1, defaults)
            writer.flush()
        return Street.objects.get(way_osm_id=1)

    def test_a_way_extended_past_its_centre_is_centred_anew(self):
        street = self.written([{'name': 'Abbey Road', 'lines': self.A_B_C},
                               {'name': 'Abbey Road', 'lines': self.A_TO_E}])
        assert street.center.equals_exact(Point(20.02, 50.0), 0)
        assert street.center.equals_exact(street.lines.point_on_surface, 0)

    def test_as_a_fresh_import_centres_it(self):
        Street.objects.all().delete()
        fresh = self.written([{'name': 'Abbey Road', 'lines': self.A_TO_E}])
        Street.objects.all().delete()
        again = self.written([{'name': 'Abbey Road', 'lines': self.A_B_C},
                              {'name': 'Abbey Road', 'lines': self.A_TO_E}])
        assert again.center.equals_exact(fresh.center, 0)

    def test_a_line_as_it_was_keeps_its_centre(self):
        """A street joined of pieces in a recalculation keeps its piece's."""
        street = self.written([{'name': 'Abbey Road', 'lines': self.A_B_C}])
        Street.objects.filter(pk=street.pk).update(center=Point(20.0, 50.0))
        street = self.written([{'name': 'Abbey Road Mews', 'lines': self.A_B_C}])
        assert street.center.equals_exact(Point(20.0, 50.0), 0)

    def test_a_centre_given_is_written_as_given(self):
        writer = BatchUpserter(Place, 'node_osm_id')
        writer.add(7, {'name': 'Wola', 'center': Point(20.0, 50.0)})
        writer.flush()
        writer = BatchUpserter(Place, 'node_osm_id')
        writer.add(7, {'name': 'Wola', 'center': Point(20.5, 50.0)})
        writer.flush()
        assert Place.objects.get(node_osm_id=7).center.equals_exact(Point(20.5, 50.0), 0)


class TestTheWritesGoWithoutJit:
    """
    bulk_update writes a CASE of a branch per row for each field, and JIT
    compiled it all first: 5,000 of Poland's addresses took 742 s with it and
    20 s without.
    """

    @staticmethod
    def jit():
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('jit')")
            return cursor.fetchone()[0]

    def test_off_while_writing_and_as_it_was_after(self):
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL jit = on")
        seen = []
        with BatchUpserter._without_jit():
            seen.append(self.jit())
        assert seen == ['off']
        assert self.jit() == 'on'

    def test_a_write_that_fails_takes_the_setting_back_with_it(self):
        from django.db import DataError, connection, transaction

        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL jit = on")
        with pytest.raises(DataError):
            with transaction.atomic(), BatchUpserter._without_jit():
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1 / 0")
        assert self.jit() == 'on'


class TestPlaces:
    def test_border_model_derives_area_and_bbox(self):
        writer = BatchUpserter(Place, 'relation_osm_id')
        writer.add(7, {'name': 'Douglas', 'border': MultiPolygon(square(1, 1))})
        writer.flush()

        place = Place.objects.get(relation_osm_id=7)
        assert place.slug == 'douglas'
        assert place.area > 0
        assert place.center is not None
        assert len(place.bbox) == 4

    def test_population_junk_is_coerced(self):
        writer = BatchUpserter(Place, 'relation_osm_id')
        writer.add(7, {'name': 'X', 'border': MultiPolygon(square(2, 2)), 'population': '~900'})
        writer.flush()
        assert Place.objects.get(relation_osm_id=7).population == 0


class TestWritersAreNotDeclaredInAdvance:
    """
    Every model/lookup-field pair an import path writes needs a writer, and a
    fixed declaration of them is a trap: the address pass arrived with two
    lookup fields of its own, nothing added them, and the KeyError surfaced 52
    minutes into a real import with every other pass already done.
    """

    @staticmethod
    def _importer():
        from django_osm_locations.management.commands.importers.poland import (
            PolandImporter,
        )

        return PolandImporter('polska', 'unused.osm.pbf')

    @pytest.mark.django_db
    @pytest.mark.parametrize('model_name,field', [
        ('Address', 'node_osm_id'),
        ('Address', 'way_osm_id'),
        ('Address', 'relation_osm_id'),
        ('Place', 'relation_osm_id'),
        ('Place', 'way_osm_id'),
        ('Place', 'node_osm_id'),
        ('Street', 'relation_osm_id'),
        ('Street', 'way_osm_id'),
        ('CountrySubarea', 'relation_osm_id'),
        ('PlaceSubarea', 'relation_osm_id'),
    ])
    def test_a_writer_appears_for_any_pair_a_pass_uses(self, model_name, field):
        from django.apps import apps

        model = apps.get_model('locations', model_name)
        importer = self._importer()
        importer._upsert(model, field, 1, {'name': 'somewhere'})
        assert (model, field) in importer.writers

    @pytest.mark.django_db
    def test_the_same_pair_reuses_one_writer(self):
        """Otherwise each row would be its own batch, which is the thing the
        buffering exists to avoid."""
        from django.apps import apps

        model = apps.get_model('locations', 'Address')
        importer = self._importer()
        importer._upsert(model, 'node_osm_id', 1, {'name': 'a'})
        first = importer.writers[(model, 'node_osm_id')]
        importer._upsert(model, 'node_osm_id', 2, {'name': 'b'})
        assert importer.writers[(model, 'node_osm_id')] is first

    @pytest.mark.django_db
    def test_flushing_covers_writers_made_on_the_way(self):
        from django.apps import apps

        model = apps.get_model('locations', 'Address')
        importer = self._importer()
        importer._upsert(model, 'node_osm_id', 12345, {
            'name': 'Łąkowa 5', 'house_number': '5', 'street_name': 'Łąkowa',
        })
        importer._flush_writes()
        assert model.objects.filter(node_osm_id=12345).exists()


class TestStatisticsKeepUp:
    """
    A country's database starts with tables never analysed, and the import is
    one transaction autovacuum cannot see into: every lookup of a batch's ids
    was planned as a scan of the whole table.
    """

    def analyses(self, writer, rows):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as queries:
            for osm_id in range(1, rows + 1):
                writer.add(osm_id, {'name': 'Road {}'.format(osm_id), 'lines': line()})
            writer.flush()
        return [q['sql'] for q in queries if q['sql'].startswith('ANALYZE')]

    def test_the_table_is_analysed_once_it_has_grown(self):
        writer = BatchUpserter(Street, 'way_osm_id', batch_size=2)
        writer.ANALYZE_FROM = 4
        assert self.analyses(writer, 4) == ['ANALYZE "locations_street"']

    def test_then_each_time_it_doubles(self):
        writer = BatchUpserter(Street, 'way_osm_id', batch_size=2)
        writer.ANALYZE_FROM = 4
        # at 4, 8 and 16 rows; not at every batch in between
        assert len(self.analyses(writer, 16)) == 3

    def test_a_small_import_never_pays_for_it(self):
        writer = BatchUpserter(Street, 'way_osm_id', batch_size=2)
        assert self.analyses(writer, 6) == []
