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
