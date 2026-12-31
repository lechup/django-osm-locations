"""
locations_update: fetch OSM diffs, reimport, reindex.

The replication server is mocked here. The network path was exercised by hand
against Geofabrik (an extract rewound to sequence 4890 caught up to 4908), but
the command's own logic -- what it refuses to do, and what it chains -- is worth
pinning without a network dependency.
"""
import io
from unittest import mock

import pytest
from django.core.management import CommandError, call_command

UPDATE = 'django_osm_locations.management.commands.locations_update'

from django_osm_locations.management.commands.locations_update import Command  # noqa: E402

#: the check itself, as the class has it before a fixture patches it out
CHECK_THE_LAND = Command.__dict__['_check_the_land']


class FakeState:
    def __init__(self, sequence):
        self.sequence = sequence


class FakeHeader:
    def __init__(self, url='http://example.invalid/updates', sequence=100, timestamp='t'):
        self.url = url
        self.sequence = sequence
        self.timestamp = timestamp


@pytest.fixture
def extract(tmp_path, settings):
    """A file standing in for a downloaded extract."""
    settings.LOCATIONS_DATA_DIR = str(tmp_path)
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    path.write_bytes(b'not really a pbf')
    return path


@pytest.fixture
def replication():
    """Patch out the replication server and header reader."""
    server = mock.MagicMock()
    server.get_state_info.return_value = FakeState(118)

    def apply_diffs_to_file(infile, outfile, start_id, **kwargs):
        # the real call writes the merged extract, and the command then moves
        # it into place, so the fake has to produce a file too
        with open(outfile, 'wb') as handle:
            handle.write(b'updated extract')
        return (118, 0)

    server.apply_diffs_to_file.side_effect = apply_diffs_to_file

    utils = mock.MagicMock()
    utils.get_replication_header.return_value = FakeHeader()

    with mock.patch('{}._load_replication'.format(UPDATE),
                    return_value=(utils, lambda url: server)):
        yield server, utils


@pytest.fixture(autouse=True)
def sorted_extract():
    """The stand-in extract is no pbf to read a header of: whether it says it is sorted is set here."""
    with mock.patch('{}.is_sorted'.format(UPDATE), return_value=False) as is_sorted:
        yield is_sorted


@pytest.fixture(autouse=True)
def no_country_indexes():
    """The check of what a rebuild would evict reads the cluster: see TestTheRebuildIsChecked."""
    with mock.patch('{}.Command._check_the_rebuild'.format(UPDATE)) as check:
        yield check


def run(*args, **kwargs):
    out = io.StringIO()
    call_command('locations_update', *args, stdout=out, **kwargs)
    return out.getvalue()


class TestRefusals:
    def test_unknown_country(self, replication):
        with pytest.raises(CommandError) as exc:
            run('atlantis')
        assert 'not a known country' in str(exc.value)

    def test_missing_extract(self, tmp_path, settings, replication):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        with pytest.raises(CommandError) as exc:
            run('isle-of-man')
        assert 'locations_import' in str(exc.value), 'should say how to get an extract'

    def test_extract_without_replication_header(self, extract, replication):
        _, utils = replication
        utils.get_replication_header.return_value = FakeHeader(url=None, sequence=None)
        with pytest.raises(CommandError) as exc:
            run('isle-of-man')
        assert 'no replication header' in str(exc.value)


class TestDryRun:
    def test_reports_how_far_behind(self, extract, replication):
        output = run('isle-of-man', '--dry-run')
        assert 'at sequence 100' in output
        assert '18 behind' in output
        assert 'would download' in output

    def test_downloads_nothing(self, extract, replication):
        server, _ = replication
        run('isle-of-man', '--dry-run')
        server.apply_diffs_to_file.assert_not_called()

    def test_does_not_reindex(self, extract, replication):
        with mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man', '--dry-run')
        chained.assert_not_called()


class TestUpToDate:
    def test_stops_when_already_current(self, extract, replication):
        server, _ = replication
        server.get_state_info.return_value = FakeState(100)   # same as the file
        output = run('isle-of-man')
        assert 'already up to date' in output
        server.apply_diffs_to_file.assert_not_called()

    def test_nothing_is_chained_when_nothing_changed(self, extract, replication):
        server, _ = replication
        server.get_state_info.return_value = FakeState(100)
        with mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man')
        chained.assert_not_called()


class TestUpdate:
    @pytest.fixture(autouse=True)
    def no_import(self):
        """The importer itself is covered by the .pbf integration tests."""
        with mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport:
            yield reimport

    @pytest.fixture(autouse=True)
    def chained(self):
        """Recalculate and reindex are covered by their own tests."""
        with mock.patch('{}.call_command'.format(UPDATE)) as call:
            yield call

    @staticmethod
    def names(chained):
        return [call.args[0] for call in chained.call_args_list]

    def test_downloads_from_the_next_sequence(self, extract, replication):
        server, _ = replication
        run('isle-of-man')
        assert server.apply_diffs_to_file.call_args[0][2] == 101, \
            'should resume at the sequence after the one in the file'

    def test_a_sorted_extract_still_says_so(self, extract, replication, sorted_extract):
        """The import reads the addresses on multipolygons only from an extract that says it is sorted."""
        server, _ = replication
        sorted_extract.return_value = True
        run('isle-of-man')
        assert server.apply_diffs_to_file.call_args.kwargs['extra_headers'] == {'sorting': 'Type_then_ID'}

    def test_one_an_update_from_geofabrik_wrote_says_so_again(self, extract, replication):
        """An update before 0.4.28 wrote a header with the replication keys alone."""
        server, utils = replication
        utils.get_replication_header.return_value = FakeHeader(
            url='https://download.geofabrik.de/europe/isle-of-man-updates')
        run('isle-of-man')
        assert server.apply_diffs_to_file.call_args.kwargs['extra_headers'] == {'sorting': 'Type_then_ID'}

    def test_one_that_did_not_does_not(self, extract, replication):
        server, _ = replication
        run('isle-of-man')
        assert server.apply_diffs_to_file.call_args.kwargs['extra_headers'] is None

    def test_writes_to_a_temporary_file_with_a_known_extension(self, extract, replication):
        """libosmium picks the output format from the extension."""
        server, _ = replication
        run('isle-of-man')
        outfile = server.apply_diffs_to_file.call_args[0][1]
        assert outfile.endswith('.osm.pbf')
        assert outfile != str(extract), 'must not write over the live extract'

    def test_the_updated_extract_replaces_the_old_one(self, extract, replication):
        run('isle-of-man')
        assert extract.read_bytes() == b'updated extract'
        assert not list(extract.parent.glob('*.updating*')), 'temp file left behind'

    def test_reimports_after_updating(self, extract, replication, no_import):
        run('isle-of-man')
        no_import.assert_called_once()

    def test_chains_recalculate_then_reindex(self, extract, replication, chained):
        run('isle-of-man')
        assert self.names(chained) == ['locations_recalculate_all', 'locations_reindex']

    def test_no_reindex_flag(self, extract, replication, chained):
        run('isle-of-man', '--no-reindex')
        assert self.names(chained) == ['locations_recalculate_all']

    def test_no_recalculate_flag(self, extract, replication, chained):
        run('isle-of-man', '--no-recalculate')
        assert self.names(chained) == ['locations_reindex']


class TestTheClip:
    """The import writes OSM's borders over the clipped ones: Gdańsk had the bay back."""

    @pytest.fixture(autouse=True)
    def no_import(self):
        with mock.patch('{}.Command._reimport'.format(UPDATE)), \
                mock.patch('{}.Command._check_the_land'.format(UPDATE)):
            yield

    @pytest.mark.django_db
    def test_a_table_named_and_not_there_stops_before_anything(self, extract, replication, settings):
        """Found by the clip, it was after hours of import, and again on every run."""
        server, _ = replication
        settings.LOCATIONS_LAND_POLYGONS_TABLE = 'no_such_land'
        with mock.patch('{}.Command._check_the_land'.format(UPDATE), new=CHECK_THE_LAND), \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            with pytest.raises(CommandError, match='No such table: no_such_land'):
                run('isle-of-man')
        server.apply_diffs_to_file.assert_not_called()
        chained.assert_not_called()

    def test_a_country_named_twice_is_updated_once(self, extract, replication, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = None
        with mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man', 'Isle-of-Man')
        reimport.assert_called_once()
        assert [call.args[0] for call in chained.call_args_list] == [
            'locations_recalculate_all', 'locations_reindex']

    def test_after_the_import_before_the_recalculation(self, extract, replication, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = 'locations_land'
        with mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man')
        assert chained.call_args_list == [
            mock.call('locations_clip_borders_to_land', country='isle-of-man'),
            mock.call('locations_recalculate_all'),
            mock.call('locations_reindex', replace_all=False)]

    def test_without_the_recalculation_too(self, extract, replication, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = 'locations_land'
        with mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man', '--no-recalculate')
        assert [call.args[0] for call in chained.call_args_list] == [
            'locations_clip_borders_to_land', 'locations_reindex']

    def test_none_without_land(self, extract, replication, settings):
        settings.LOCATIONS_LAND_POLYGONS_TABLE = None
        with mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man')
        assert [call.args[0] for call in chained.call_args_list] == [
            'locations_recalculate_all', 'locations_reindex']


class TestAnUpdateThatStopped:
    """
    The extract is replaced before its import: killed in it, the update was
    "already up to date" run again, and the database stayed half imported,
    never recalculated nor indexed.
    """

    def unfinished(self, extract):
        return list(extract.parent.glob('isle-of-man.*.update-unfinished'))

    def test_one_killed_in_its_import_is_imported_again(self, extract, replication):
        server, utils = replication
        with mock.patch('{}.Command._reimport'.format(UPDATE), side_effect=MemoryError), \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            with pytest.raises(MemoryError):
                run('isle-of-man')
        chained.assert_not_called()
        assert self.unfinished(extract)
        # the extract says it is at the server's sequence now
        utils.get_replication_header.return_value = FakeHeader(sequence=118)
        with mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            output = run('isle-of-man')
        assert 'its last update did not finish: imported again' in output
        assert 'already up to date' not in output
        reimport.assert_called_once()
        assert server.apply_diffs_to_file.call_count == 1
        assert [call.args[0] for call in chained.call_args_list] == [
            'locations_recalculate_all', 'locations_reindex']
        assert not self.unfinished(extract)

    def test_a_recalculation_that_failed_leaves_it_unfinished(self, extract, replication):
        def chained(name, **kwargs):
            if name == 'locations_recalculate_all':
                raise CommandError('the disk is full')

        with mock.patch('{}.Command._reimport'.format(UPDATE)), \
                mock.patch('{}.call_command'.format(UPDATE), side_effect=chained):
            with pytest.raises(CommandError, match='the disk is full'):
                run('isle-of-man')
        assert self.unfinished(extract)

    def test_one_stopped_after_its_import_is_not_imported_again(self, extract, replication):
        """Its recalculation failed: run again, the clip and the recalculation, not hours of import."""
        _, utils = replication

        def chained(name, **kwargs):
            if name == 'locations_recalculate_all':
                raise CommandError('the disk is full')

        with mock.patch('{}.Command._reimport'.format(UPDATE)), \
                mock.patch('{}.call_command'.format(UPDATE), side_effect=chained):
            with pytest.raises(CommandError, match='the disk is full'):
                run('isle-of-man')
        utils.get_replication_header.return_value = FakeHeader(sequence=118)
        with mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            output = run('isle-of-man')
        assert 'stopped after its import: clipped and recalculated now' in output
        reimport.assert_not_called()
        assert [call.args[0] for call in chained.call_args_list] == [
            'locations_recalculate_all', 'locations_reindex']
        assert not self.unfinished(extract)

    def test_locations_import_as_told_moves_the_file_on(self, extract, replication):
        """
        Told to run it first, then the update again: that imported the
        country again, hours, for its file still saying "diffs".
        """
        marker = extract.parent / 'isle-of-man.{}.update-unfinished'.format(
            __import__('django.db').db.connection.settings_dict['NAME'])
        marker.write_text('diffs t from sequence 100\n')
        importer = mock.MagicMock()
        importer.registries = []
        with mock.patch('django_osm_locations.management.commands.locations_import.get_importer',
                        return_value=importer), \
                mock.patch('django_osm_locations.management.commands.locations_import.Command.ensure_country'), \
                mock.patch('django_osm_locations.management.commands.locations_import.Command._osm_file_to_read',
                           return_value=str(extract)), \
                mock.patch('django_osm_locations.management.commands.locations_import.Command._get_osm_file_path',
                           return_value=str(extract)), \
                mock.patch('django_osm_locations.management.commands.locations_import.Command._download_osm_file',
                           side_effect=AssertionError('downloaded')):
            from django.core.management import call_command

            call_command('locations_import', 'isle-of-man', stdout=io.StringIO())
        assert marker.read_text().split()[0] == 'imported'
        _, utils = replication
        utils.get_replication_header.return_value = FakeHeader(sequence=118)
        with mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)):
            run('isle-of-man')
        reimport.assert_not_called()
        assert not marker.exists()

    def test_what_is_left_needs_no_register(self, extract, replication):
        """The clip and the recalculation read none: a register's server down does not stop them."""
        _, utils = replication
        extract.parent.joinpath('isle-of-man.{}.update-unfinished'.format(
            __import__('django.db').db.connection.settings_dict['NAME'])).write_text('imported t\n')
        utils.get_replication_header.return_value = FakeHeader(sequence=118)
        with mock.patch('{}.Command._ensure_registers'.format(UPDATE),
                        side_effect=CommandError('the register is down')), \
                mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man')
        reimport.assert_not_called()
        assert chained.call_args_list[0].args[0] == 'locations_recalculate_all'
        assert not self.unfinished(extract)

    def test_a_ctrl_c_in_the_next_country_leaves_the_first_imported(self, extract, replication):
        (extract.parent / 'malta-latest.osm.pbf').write_bytes(b'not really a pbf')

        def reimport(country, path, show_progress=None):
            if country == 'malta':
                raise KeyboardInterrupt

        with mock.patch('{}.Command._reimport'.format(UPDATE), side_effect=reimport), \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            with pytest.raises(KeyboardInterrupt):
                run('isle-of-man', 'malta')
        chained.assert_not_called()
        phases = {path.name.split('.')[0]: path.read_text().split()[0]
                  for path in extract.parent.glob('*.update-unfinished')}
        assert phases == {'isle-of-man': 'imported', 'malta': 'diffs'}

    def test_a_reindex_that_stopped_does_not(self, extract, replication):
        """The update is done, as its message says, and the search is rebuilt on its own."""
        def chained(name, **kwargs):
            if name == 'locations_reindex':
                raise CommandError('This rebuild would take what is served out of search')

        with mock.patch('{}.Command._reimport'.format(UPDATE)), \
                mock.patch('{}.call_command'.format(UPDATE), side_effect=chained):
            with pytest.raises(CommandError, match='The update itself is done'):
                run('isle-of-man')
        assert not self.unfinished(extract)

    def test_a_dry_run_says_so(self, extract, replication):
        _, utils = replication
        utils.get_replication_header.return_value = FakeHeader(sequence=118)
        (extract.parent / 'isle-of-man.test.update-unfinished').write_text('')
        with mock.patch('django_osm_locations.management.commands.locations_update.connection') as db:
            db.settings_dict = {'NAME': 'test'}
            output = run('isle-of-man', '--dry-run')
        assert 'would reimport' in output

    def test_no_diffs_applied_and_nothing_unfinished_imports_nothing(self, extract, replication):
        server, _ = replication
        server.apply_diffs_to_file.side_effect = None
        server.apply_diffs_to_file.return_value = None
        with mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            assert 'no diffs applied' in run('isle-of-man')
        reimport.assert_not_called()
        chained.assert_not_called()


class TestWhatTheImportReads:
    """
    The update read the bare extract: Spain's Canary Islands were never
    updated, San Marino read the whole of Italy, a US state its own extract
    without the borders on the state line.
    """

    @pytest.fixture
    def data(self, tmp_path, settings):
        settings.LOCATIONS_DATA_DIR = str(tmp_path)
        return tmp_path

    @pytest.fixture
    def headers(self, replication):
        _, utils = replication
        utils.get_replication_header.side_effect = lambda path: FakeHeader(
            url='http://example.invalid/{}'.format(path.rsplit('/', 1)[-1]))
        return utils

    def test_every_extract_merged_gets_its_diffs(self, data, replication, headers):
        server, _ = replication
        (data / 'spain-latest.osm.pbf').write_bytes(b'')
        (data / 'canary-islands-latest.osm.pbf').write_bytes(b'')
        with mock.patch('{}.ImportCommand._osm_file_to_read'.format(UPDATE),
                        return_value='/merged.osm.pbf') as to_read, \
                mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)):
            run('spain')
        updated = [call.args[0] for call in server.apply_diffs_to_file.call_args_list]
        assert updated == [str(data / 'spain-latest.osm.pbf'), str(data / 'canary-islands-latest.osm.pbf')]
        to_read.assert_called_once_with('spain')
        assert reimport.call_args.args[:2] == ('spain', '/merged.osm.pbf')

    def test_one_of_them_missing_stops_before_anything(self, data, replication, headers):
        server, _ = replication
        (data / 'spain-latest.osm.pbf').write_bytes(b'')
        with pytest.raises(CommandError, match='canary-islands-latest.osm.pbf. Run locations_import spain'):
            run('spain')
        server.apply_diffs_to_file.assert_not_called()

    def test_a_country_cut_out_of_another_reads_the_cut(self, data, replication, headers):
        (data / 'italy-latest.osm.pbf').write_bytes(b'')
        with mock.patch('{}.ImportCommand._osm_file_to_read'.format(UPDATE),
                        return_value='/cut.osm.pbf'), \
                mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)):
            run('san-marino')
        assert reimport.call_args.args[:2] == ('san-marino', '/cut.osm.pbf')

    def test_borders_to_be_read_again_need_the_whole_country(self, data, replication, headers):
        """Older than a neighbour's extract, they are read again: out of the whole US, downloaded."""
        import os

        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_import import Command as Import

        server, _ = replication
        importer = Import()
        open(importer._get_osm_file_path('us-wyoming'), 'wb').close()
        whole, borders, fills = importer._borders_files(get_importer('us-wyoming'))
        assert fills, 'a state whose borders are filled from a neighbour'
        for path in [borders] + [fill for _, fill in fills]:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, 'wb').close()
        os.utime(borders, (0, 0))
        with pytest.raises(CommandError, match='us-latest.osm.pbf. Run locations_import us-wyoming'):
            run('us-wyoming')
        server.apply_diffs_to_file.assert_not_called()
        # read again of the whole country there: no download
        open(whole, 'wb').close()
        with mock.patch('{}.ImportCommand._osm_file_to_read'.format(UPDATE), return_value='/m.osm.pbf'), \
                mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)):
            run('us-wyoming')
        assert reimport.call_args.args[:2] == ('us-wyoming', '/m.osm.pbf')
        assert server.apply_diffs_to_file.call_count == 1

    def test_an_extract_two_countries_read_brings_both(self, data, replication):
        """Italy's is San Marino's and the Vatican's: the second was "already up to date"."""
        server, utils = replication
        (data / 'italy-latest.osm.pbf').write_bytes(b'')
        at = {'sequence': 100}
        utils.get_replication_header.side_effect = lambda path: FakeHeader(sequence=at['sequence'])

        def apply_diffs_to_file(infile, outfile, start_id, **kwargs):
            with open(outfile, 'wb') as handle:
                handle.write(b'updated extract')
            at['sequence'] = 118
            return (118, 0)

        server.apply_diffs_to_file.side_effect = apply_diffs_to_file
        with mock.patch('{}.ImportCommand._osm_file_to_read'.format(UPDATE),
                        side_effect=lambda country: '/{}-cut.osm.pbf'.format(country)), \
                mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)):
            run('san-marino', 'vatican')
        assert server.apply_diffs_to_file.call_count == 1
        assert [call.args[:2] for call in reimport.call_args_list] == [
            ('san-marino', '/san-marino-cut.osm.pbf'), ('vatican', '/vatican-cut.osm.pbf')]
        # and Italy, not updated here, is imported on its next update
        assert [path.name.split('.')[0] for path in data.glob('*.update-unfinished')] == ['italy']

    def test_borders_that_are_to_be_read_again_once_the_extract_is_newer(self, data, replication, headers):
        """A part's extract, newer, says it is sorted: its borders, which do not, are read again."""
        (data / 'isle-of-man-latest.osm.pbf').write_bytes(b'')
        with mock.patch('{}.ImportCommand._files_read'.format(UPDATE),
                        side_effect=[[], ['/data/north-america/us-latest.osm.pbf']]), \
                mock.patch('{}.ImportCommand._osm_file_to_read'.format(UPDATE)) as to_read, \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            with pytest.raises(CommandError, match='us-latest.osm.pbf, and the borders of isle-of-man'):
                run('isle-of-man')
        to_read.assert_not_called()
        chained.assert_not_called()
        assert list(data.glob('isle-of-man.*.update-unfinished'))

    def test_states_are_clipped_once_their_country(self, data, replication, headers, settings):
        """The clip of a state is of the whole United States: once for all of them."""
        settings.LOCATIONS_LAND_POLYGONS_TABLE = 'locations_land'
        from django_osm_locations.management.commands.locations_import import Command as Import

        for state in ('us-wyoming', 'us-colorado'):
            open(Import()._get_osm_file_path(state), 'wb').close()
        with mock.patch('{}.ImportCommand._files_read'.format(UPDATE), return_value=[]), \
                mock.patch('{}.ImportCommand._osm_file_to_read'.format(UPDATE), return_value='/m.osm.pbf'), \
                mock.patch('{}.Command._check_the_land'.format(UPDATE)), \
                mock.patch('{}.Command._reimport'.format(UPDATE)) as reimport, \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('us-wyoming', 'us-colorado')
        assert reimport.call_count == 2
        clips = [call for call in chained.call_args_list if call.args[0] == 'locations_clip_borders_to_land']
        assert len(clips) == 1

    def test_a_later_country_that_would_stop_does_so_before_any_download(self, data, replication, headers):
        """Not after the hours of the first one's import."""
        server, _ = replication
        (data / 'isle-of-man-latest.osm.pbf').write_bytes(b'')
        from django_osm_locations.management.commands.locations_import import Command as Import

        open(Import()._get_osm_file_path('us-wyoming'), 'wb').close()
        with pytest.raises(CommandError, match='us-borders-latest.osm.pbf. Run locations_import us-wyoming'):
            run('isle-of-man', 'us-wyoming')
        server.apply_diffs_to_file.assert_not_called()

    def test_a_dry_run_says_what_would_stop_it(self, data, replication, headers):
        """How far behind? is answered, not refused."""
        from django_osm_locations.management.commands.locations_import import Command as Import

        open(Import()._get_osm_file_path('us-wyoming'), 'wb').close()
        output = run('us-wyoming', '--dry-run')
        assert 'would download diffs and reimport' in output
        assert 'and would stop first: no ' in output and 'us-borders-latest.osm.pbf' in output

    def test_one_up_to_date_is_said_so_whatever_it_lacks(self, data, replication, headers):
        server, _ = replication
        server.get_state_info.return_value = FakeState(100)
        from django_osm_locations.management.commands.locations_import import Command as Import

        open(Import()._get_osm_file_path('us-wyoming'), 'wb').close()
        assert 'already up to date' in run('us-wyoming')

    def test_borders_the_update_would_make_stale_stop_it_before(self, data, replication):
        """
        Updated from Geofabrik, a part's extract says it is sorted; borders that
        do not are then read again, out of the whole country's: wanted before.
        """
        import os

        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_import import Command as Import

        server, utils = replication
        utils.get_replication_header.return_value = FakeHeader(
            url='https://download.geofabrik.de/north-america/us/wyoming-updates')
        importer = Import()
        main = importer._get_osm_file_path('us-wyoming')
        open(main, 'wb').close()
        whole, borders, fills = importer._borders_files(get_importer('us-wyoming'))
        for path in [fill for _, fill in fills] + [borders]:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, 'wb').close()
        os.utime(borders, (4102444800, 4102444800))   # newer than every fill
        # the fills say they are sorted, the borders and the part's extract do not, yet
        sorted_now = lambda path: path not in (borders, main)
        with mock.patch('django_osm_locations.management.commands.locations_import.is_sorted',
                        side_effect=sorted_now), \
                mock.patch('django_osm_locations.utils.extracts.is_sorted', side_effect=sorted_now):
            with pytest.raises(CommandError) as stopped:
                run('us-wyoming')
        server.apply_diffs_to_file.assert_not_called()
        # locations_import alone would not see it coming: --update downloads both
        assert 'us-latest.osm.pbf: the update makes the extract of us-wyoming say it is sorted' in str(stopped.value)
        assert 'Run locations_import --update us-wyoming first' in str(stopped.value)

    def test_those_imported_before_a_stop_are_finished(self, data, replication, headers):
        """Clipped and recalculated, and their files gone: not imported again for another's stop."""
        (data / 'isle-of-man-latest.osm.pbf').write_bytes(b'')
        (data / 'malta-latest.osm.pbf').write_bytes(b'')

        def reimport(country, path, show_progress=None):
            if country == 'malta':
                raise RuntimeError('the disk is full')

        with mock.patch('{}.Command._reimport'.format(UPDATE), side_effect=reimport), \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            with pytest.raises(CommandError) as stopped:
                run('isle-of-man', 'malta')
        message = str(stopped.value)
        assert message.startswith('the disk is full')
        assert 'isle-of-man is updated, clipped and recalculated, and the search was not rebuilt' in message
        assert [call.args[0] for call in chained.call_args_list] == ['locations_recalculate_all']
        assert [path.name.split('.')[0] for path in data.glob('*.update-unfinished')] == ['malta']

    def test_a_stop_before_a_failed_recalculation_is_said_too(self, data, replication, headers):
        """The first stop was lost behind the second."""
        (data / 'isle-of-man-latest.osm.pbf').write_bytes(b'')
        (data / 'malta-latest.osm.pbf').write_bytes(b'')

        def reimport(country, path, show_progress=None):
            if country == 'malta':
                raise RuntimeError('the disk is full')

        def chained(name, **kwargs):
            raise CommandError('the database went away')

        with mock.patch('{}.Command._reimport'.format(UPDATE), side_effect=reimport), \
                mock.patch('{}.call_command'.format(UPDATE), side_effect=chained):
            with pytest.raises(CommandError) as stopped:
                run('isle-of-man', 'malta')
        assert str(stopped.value) == ('the database went away\nAnd before that, the update stopped: '
                                      'the disk is full')

    @staticmethod
    def phases(data):
        return {path.name.split('.')[0]: path.read_text().split()[0] for path in data.glob('*.update-unfinished')}

    @pytest.fixture
    def states(self, data):
        """
        Wyoming's and Ohio's extracts, the whole country's, the borders and
        their fills; Wyoming's the borders are read again for, as _with_borders
        decides it, out of the reading and merging, which the test may stop.
        """
        import os

        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_import import Command as Import

        importer = Import()
        whole, borders, fills = importer._borders_files(get_importer('us-wyoming'))
        for path in [importer._get_osm_file_path(state) for state in ('us-wyoming', 'us-ohio')] + \
                [whole, borders] + [fill for _, fill in fills]:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, 'wb').close()
        imported = 'django_osm_locations.management.commands.locations_import'
        with mock.patch('{}.ImportCommand._files_read'.format(UPDATE), return_value=[]), \
                mock.patch('{}.ImportCommand._borders_stale'.format(UPDATE),
                           side_effect=lambda whole, borders, fills, main, sorted_main=False:
                           main.endswith('wyoming-latest.osm.pbf')), \
                mock.patch('{}.ImportCommand._download'.format(UPDATE), side_effect=AssertionError('downloaded')), \
                mock.patch('{}.relations_extract'.format(imported), return_value=(0, [])) as reading, \
                mock.patch('{}.merge_extracts'.format(imported), return_value=0), \
                mock.patch('{}.Command._reimport'.format(UPDATE)), \
                mock.patch('{}.call_command'.format(UPDATE)):
            yield reading

    def test_borders_read_again_put_every_state_behind(self, data, replication, headers, states):
        """
        Every state is merged with them: Colorado's line had the old relations,
        and was up to date. Said before they are written: a run killed in the
        reading of them said nothing, and the next saw them unchanged.
        """
        states.side_effect = RuntimeError('the disk is full')
        with pytest.raises(RuntimeError, match='the disk is full'):
            run('us-wyoming')
        phases = self.phases(data)
        assert phases['us-colorado'] == phases['us-wyoming'] == 'diffs'

    def test_one_behind_again_by_what_came_after_its_import_keeps_its_file(self, data, replication, headers,
                                                                             states):
        """Ohio imported, then Wyoming's borders read again: Ohio's rows are of the old ones."""
        output = run('us-ohio', 'us-wyoming')
        phases = self.phases(data)
        assert phases['us-ohio'] == 'diffs' and 'us-wyoming' not in phases
        assert 'us-ohio is behind again, by what this run brought after its turn: run this again for it' in output

    def test_one_up_to_date_when_weighed_and_behind_since_is_said(self, data, replication, headers, states):
        """Ohio had nothing to download, and was told nothing of the borders read for Wyoming."""
        _, utils = replication
        utils.get_replication_header.side_effect = lambda path: FakeHeader(
            sequence=118 if 'ohio' in str(path) else 100)
        output = run('us-ohio', 'us-wyoming')
        assert 'already up to date' in output
        assert self.phases(data)['us-ohio'] == 'diffs'
        assert 'us-ohio is behind again, by what this run brought after its turn' in output

    def test_locations_import_marks_the_others_reading_what_it_downloads_again(self, data):
        """locations_import --update san-marino, as an update said: Italy's and the Vatican's rows are of the old one."""
        from django_osm_locations.management.commands.locations_import import Command as Import

        importer = Import()
        italy = importer._get_osm_file_path('italy')
        with mock.patch.object(Import, '_download') as download:
            importer._replacing('https://example.invalid/italy', italy, 'san-marino')
            assert self.phases(data) == {}  # downloaded the first time: nobody read it here
            open(italy, 'wb').close()
            importer._replacing('https://example.invalid/italy', italy, 'san-marino')
        assert download.call_count == 2
        assert self.phases(data) == {'italy': 'diffs', 'vatican': 'diffs'}

    def test_locations_import_reading_the_borders_again_marks_the_other_parts(self, data, states):
        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_import import Command as Import

        importer = Import()
        main = importer._get_osm_file_path('us-wyoming')
        importer._with_borders('us-wyoming', get_importer('us-wyoming'), main)
        phases = self.phases(data)
        assert phases['us-ohio'] == 'diffs' and 'us-wyoming' not in phases

    def test_a_country_read_from_anothers_extract_gets_its_row(self, data):
        """The Vatican, marked by Italy's update, has no row in a database of Italy alone."""
        from django_osm_locations.management.commands.locations_update import Command as Update

        importer = mock.MagicMock()
        with mock.patch('{}.get_importer'.format(UPDATE), return_value=importer), \
                mock.patch('{}.ImportCommand.ensure_country'.format(UPDATE)) as ensure:
            Update(stdout=io.StringIO())._reimport('vatican', '/vatican-cut.osm.pbf')
        ensure.assert_called_once_with(importer)
        importer.return_value.do_import.assert_called_once_with()

    def test_a_state_without_the_borders_stops_before_anything(self, data, replication, headers):
        """Made, they are the whole country's extract: 11 GB downloaded in an update."""
        server, _ = replication
        from django_osm_locations.management.commands.locations_import import Command as Import

        main = Import()._get_osm_file_path('us-wyoming')
        open(main, 'wb').close()
        with pytest.raises(CommandError, match='us-borders-latest.osm.pbf. Run locations_import us-wyoming'):
            run('us-wyoming')
        server.apply_diffs_to_file.assert_not_called()


class TestImportRefusals:
    """
    locations_import used to print a line and exit 0 for an unknown country, so
    a typo reported success having done nothing -- easy to miss in a Makefile or
    a CI step, and easier still now that countries are positional arguments.
    """

    def test_unknown_country_is_an_error(self, db):
        out = io.StringIO()
        with pytest.raises(CommandError) as exc:
            call_command('locations_import', 'norwya', stdout=out)
        assert 'norwya' in str(exc.value)

    def test_the_error_lists_what_is_available(self, db):
        with pytest.raises(CommandError) as exc:
            call_command('locations_import', 'atlantis')
        message = str(exc.value)
        for known in ('poland', 'denmark', 'norway', 'finland', 'netherlands'):
            assert known in message

    def test_one_bad_name_stops_the_whole_run(self, db):
        """
        Rather than importing the good ones and quietly skipping the rest.
        Checked before anything is downloaded, so naming a real country
        alongside a bad one costs nothing.
        """
        with pytest.raises(CommandError):
            call_command('locations_import', 'poland', 'atlantis')


class TestCountryRows:
    """
    The Country row is created from what the importer declares, which is why
    adding a country needs no migration.
    """

    def test_a_missing_row_is_created_rather_than_failing(self, db):
        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_import import Command
        from django_osm_locations.models import Country

        Country.objects.filter(slug='polska').delete()
        Command.ensure_country(get_importer('poland'))

        poland = Country.objects.get(slug='polska')
        assert (poland.name, poland.iso2, poland.iso3, poland.un) == ('Polska', 'PL', 'POL', 616)

    def test_an_existing_row_is_left_alone(self, db):
        """It may already carry an imported border."""
        from django.contrib.gis.geos import MultiPolygon

        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_import import Command
        from django_osm_locations.models import Country

        from .conftest import square

        poland = Country.objects.get(slug='polska')
        poland.name = 'Renamed'
        poland.border = MultiPolygon(square(0, 0, 5))
        poland.save()

        Command.ensure_country(get_importer('poland'))

        poland.refresh_from_db()
        assert poland.name == 'Renamed'
        assert poland.border is not None
        assert Country.objects.filter(slug='polska').count() == 1

    def test_a_country_with_no_row_yet_gets_one(self, db):
        """A newly added importer needs no migration to become usable."""
        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_import import Command
        from django_osm_locations.models import Country

        Country.objects.filter(slug='nederland').delete()
        Command.ensure_country(get_importer('netherlands'))
        assert Country.objects.filter(slug='nederland').exists()


class TestAStoppedRebuild:
    def test_it_says_the_update_is_done(self, extract, replication):
        # run again, the update finds nothing to download and rebuilds nothing
        def chained(name, **kwargs):
            if name == 'locations_reindex':
                raise CommandError('This rebuild would take what is served out of search')

        with mock.patch('{}.Command._reimport'.format(UPDATE)), \
                mock.patch('{}.call_command'.format(UPDATE), side_effect=chained):
            with pytest.raises(CommandError, match='The update itself is done') as raised:
                run('isle-of-man')
        assert 'locations_reindex (make reindex)' in str(raised.value)


class TestTheRebuildIsChecked:
    """
    The rebuild at the end of an update is of everything, and in a database
    that serves packs that takes every country loaded out of search. It is
    checked before hours of download, not after.
    """

    @pytest.fixture
    def no_country_indexes(self):
        """The real check, here."""
        yield None

    @pytest.fixture
    def in_the_way(self):
        class Reindexer:
            prefix = 'locations'

            class index:
                name = 'streets'

            def by_name(self):
                return ['locations-streets-pl-20261217000000: a country index, which a rebuild of '
                        'everything does not bring back']

        with mock.patch('django_osm_locations.search.indexer.reindexers', return_value=[Reindexer()]):
            yield

    def test_it_stops_before_downloading(self, extract, replication, in_the_way):
        server, _ = replication
        with pytest.raises(CommandError, match='locations-streets-pl-20261217000000: a country index'):
            run('isle-of-man')
        server.apply_diffs_to_file.assert_not_called()

    def test_no_cluster_says_how_to_go_on(self, extract, replication):
        def unreachable(**kwargs):
            raise ConnectionError('localhost:59201')

        with mock.patch('django_osm_locations.search.indexer.reindexers', side_effect=unreachable):
            with pytest.raises(CommandError, match='--no-reindex'):
                run('isle-of-man')

    def test_nothing_to_download_is_not_checked(self, extract, replication, in_the_way):
        # nothing rebuilt, so nothing to stop: a daily update of a current
        # extract goes on saying so
        server, _ = replication
        server.get_state_info.return_value = FakeState(100)
        assert 'already up to date' in run('isle-of-man')

    def test_replace_all_goes_on(self, extract, replication, in_the_way):
        with mock.patch('{}.Command._reimport'.format(UPDATE)), \
                mock.patch('{}.call_command'.format(UPDATE)) as chained:
            run('isle-of-man', '--replace-all')
        assert chained.call_args_list[-1] == mock.call('locations_reindex', replace_all=True)

    def test_no_reindex_is_not_checked(self, extract, replication, in_the_way):
        with mock.patch('{}.Command._reimport'.format(UPDATE)), mock.patch('{}.call_command'.format(UPDATE)):
            run('isle-of-man', '--no-reindex')

    def test_a_dry_run_is_not_checked(self, extract, replication, in_the_way):
        run('isle-of-man', '--dry-run')
