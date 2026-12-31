import contextlib
import os
from datetime import datetime, timezone

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from ... import registries
from ...utils.download import is_geofabrik
from ...utils.extracts import SORTED, is_sorted
from .importers import get_importer, registry
from .locations_clip_borders_to_land import land_polygons_table
from .locations_import import Command as ImportCommand

#: Where an update stopped, as the file it leaves says: before the import of
#: a country, or after it, with the clip and the recalculation still to do.
DIFFS, IMPORTED = 'diffs', 'imported'


def _load_replication():
    try:
        from osmium.replication import utils
        from osmium.replication.server import ReplicationServer
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ImportError(
            "Updating from OSM diffs needs pyosmium. "
            "Install it with: pip install 'django-osm-locations[importers]'"
        ) from exc
    return utils, ReplicationServer



def _stays_sorted(path, url):
    """
    Whether the updated extract is to say it is sorted, as the import wants to
    read the addresses on multipolygons (see import_addresses). The diffs are
    merged in order, so a sorted extract stays so, but pyosmium writes a new
    header, with the replication keys alone: one an update before 0.4.28
    wrote has lost the word. Geofabrik's are sorted, so one updated from
    their server is too.
    """
    if is_sorted(path):
        return True
    return is_geofabrik(url)

class Command(BaseCommand):
    """
    Bring everything up to date from OSM change files.

    A ``.pbf`` extract is a snapshot, not a changelog: re-downloading the whole
    file is the only way to refresh it from the extract alone, and even then a
    feature deleted upstream just quietly disappears from the file. The
    replication server the extract came from publishes the diffs instead, and
    the extract's own header records which sequence it was cut at, so an update
    only has to fetch what changed since.
    """

    help = (
        "Update an existing extract from the OSM replication server, import the "
        "changes into PostGIS and rebuild the search index. Downloads only the "
        "diffs since the extract was last updated, not the whole file."
    )

    def add_arguments(self, parser):
        parser.add_argument('country', nargs='+')
        parser.add_argument(
            '-n', '--dry-run',
            action='store_true',
            help='Report how far behind each extract is without downloading '
                 'anything or touching the database.',
        )
        parser.add_argument(
            '--max-size',
            type=int,
            default=102400,
            help='Maximum diff data to buffer, in kB. Default 102400 (100MB). '
                 'An extract far behind is caught up over several runs.',
        )
        parser.add_argument(
            '--no-progress',
            action='store_true',
            help='Never draw progress bars.',
        )
        parser.add_argument(
            '--no-recalculate',
            action='store_true',
            help='Skip recalculating slugs, ancestry and derived geometry.',
        )
        parser.add_argument(
            '--no-reindex',
            action='store_true',
            help='Skip rebuilding the search index. The database is still '
                 'updated; the index keeps serving the previous data.',
        )
        parser.add_argument(
            '--replace-all',
            action='store_true',
            help='Rebuild the index of everything even where that takes out of search '
                 'what this database does not hold (see locations_reindex --replace-all). '
                 'Without it the update stops before downloading anything where '
                 'the names under the aliases say so: country indexes, or more than '
                 'one index of everything.',
        )

    def handle(self, *args, **options):
        utils, ReplicationServer = _load_replication()
        importer_command = ImportCommand()
        # once each: named twice, it was imported twice, and its file removed twice
        countries = list(dict.fromkeys(country.lower() for country in options['country']))
        for country in countries:
            if not ImportCommand.is_country_defined(country):
                raise CommandError("'{}' is not a known country".format(country))

        # how far behind each is, and what its import will read, of every
        # country before anything is downloaded: one that would stop does so
        # before the hours of another's import
        plans = []
        for country in countries:
            behind = self._behind(importer_command, utils, ReplicationServer, country)
            phase = self._phase(importer_command, country)
            if not behind and phase is None:
                self.stdout.write('  already up to date')
                continue
            if phase == IMPORTED:
                self.stdout.write('  its last update stopped after its import: clipped and recalculated now')
            elif phase is not None:
                self.stdout.write('  its last update did not finish: imported again')
            importing = bool(behind) or phase == DIFFS
            missing = self._missing(importer_command, country, behind) if importing else []
            if options['dry_run']:
                self.stdout.write('  would download diffs and reimport' if behind else
                                  '  would reimport' if importing else '  would clip and recalculate')
                for path in missing:
                    self.stdout.write('  and would stop first: no {}'.format(path))
                continue
            if missing:
                if missing[0] in self._missing(importer_command, country, ()):
                    raise CommandError("No extract at {}. Run locations_import {} first.".format(missing[0], country))
                # wanted only as the update leaves the part's extract, which the
                # import does not foresee: what makes both is a fresh download
                raise CommandError(
                    "No extract at {}: the update makes the extract of {} say it is sorted, and its borders, "
                    "which do not, are then read again out of it. Run locations_import --update {} first: it "
                    "downloads both afresh, and imports them.".format(missing[0], country, country))
            plans.append((country, behind, importing))
        if not plans:
            return

        # an update with nothing to download rebuilds nothing, and needs no
        # search cluster to say so; one that does is checked before the hours
        if not options['no_reindex'] and not options['replace_all']:
            self._check_the_rebuild()
        # the clip after the import needs its table
        self._check_the_land()
        # the registers, had and opened: one that cannot be stops the update
        # here, not after its import
        # (one only to be clipped and recalculated reads none)
        ensured = [country for country, _, importing in plans if importing]
        for country in ensured:
            self._ensure_registers(country)
        ensured = set(ensured)

        updated, stopped, brought = [], None, set()
        try:
            for country, behind, _ in plans:
                for path, header in behind:
                    if path in brought:
                        # Italy's, for San Marino, then the Vatican: once, from where it was
                        continue
                    brought.add(path)
                    server = ReplicationServer(header.url)
                    try:
                        self._apply_diffs(importer_command, country, path, header, server, options)
                    finally:
                        server.close()
                phase = self._phase(importer_command, country)
                if phase is None:
                    # every extract behind, and the server had no diffs
                    continue
                if phase == IMPORTED:
                    # imported by a run that stopped after it: what is left of it
                    updated.append(country)
                    continue
                # again, the extracts newer: what the borders need is said by them now
                missing = self._missing(importer_command, country, ())
                if missing:
                    raise CommandError(
                        'No extract at {}, and the borders of {} are to be read again out of it now '
                        'that its extract is newer: the diffs are in, and run again once it is there '
                        '(locations_import {} downloads it) this imports it.'.format(missing[0], country, country))
                if country not in ensured:
                    # behind since it was weighed: another's diffs brought its extract
                    self._ensure_registers(country)
                    ensured.add(country)
                # a part's borders, read again, are every part's: those are
                # behind from then, and said before they are written
                if self._borders_read_again(importer_command, country):
                    for part in self._parts_reading(country):
                        self._mark(importer_command, part, DIFFS,
                                   'the borders read again by the update of {}'.format(country))
                # what the import reads: the cut, or the merge, made again of
                # the newer extracts
                to_read = importer_command._osm_file_to_read(country)
                self._reimport(country, to_read, show_progress=ImportCommand.show_progress(options))
                # stopped from here, a run does the clip and the recalculation alone
                self._mark(importer_command, country, IMPORTED, 'imported')
                updated.append(country)
        except Exception as error:
            if not updated:
                raise
            # those imported are finished below, and the stop said after
            stopped = error

        if not updated:
            return

        try:
            # the import writes OSM's borders, the sea and all, over the clipped
            # ones: the clip again, as after locations_import
            if land_polygons_table():
                # once a country: the clip of a US state is of the whole United States
                for country in {get_importer(country).country_slug: country for country in updated}.values():
                    self.stdout.write('Clipping {} to the land ...'.format(country))
                    call_command('locations_clip_borders_to_land', country=country)

            if not options['no_recalculate']:
                self.stdout.write('Recalculating derived fields ...')
                call_command('locations_recalculate_all')
        except Exception as error:
            if stopped is None:
                raise
            # the stop before, said too: not lost behind this one
            raise CommandError('{}\nAnd before that, the update stopped: {}'.format(error, stopped)) from stopped

        # the database holds the update, whole: run again, it is up to date --
        # unless it is behind again since, by another's diffs or borders
        for country in updated:
            if self._phase(importer_command, country) == IMPORTED:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self._unfinished(importer_command, country))
            else:
                self.stdout.write('{} is behind again, by what came after its import: run this again for it'.format(
                    country))
        if stopped is not None:
            raise CommandError(
                '{}\n{} {} updated, clipped and recalculated, and the search was not rebuilt: run this '
                'again for the rest, then rebuild it (locations_reindex).'.format(
                    stopped, ', '.join(updated), 'is' if len(updated) == 1 else 'are')) from stopped

        if not options['no_reindex']:
            self.stdout.write('Rebuilding the search index ...')
            try:
                call_command('locations_reindex', replace_all=options['replace_all'])
            except CommandError as stopped:
                # what to rebuild with is the rebuild's to say, above
                raise CommandError(
                    '{}\nThe update itself is done: the extracts and the database hold the new '
                    'data, and run again it finds nothing to download. Rebuild the search on its '
                    'own, with locations_reindex (make reindex).'.format(stopped))

    def _behind(self, importer_command, utils, ReplicationServer, country):
        """``[(path, header)]``: the extracts the import of ``country`` reads that the server is ahead of."""
        main = importer_command._get_osm_file_path(country)
        # every extract the import reads gets its diffs: Spain's Canary
        # Islands are an extract of their own
        behind = []
        for path in [main] + [path for _, path in importer_command._extra_extracts(country)]:
            if not os.path.exists(path):
                raise CommandError("No extract at {}. Run locations_import {} first.".format(path, country))
            header = utils.get_replication_header(path)
            if not header.url or header.sequence is None:
                raise CommandError(
                    "{} carries no replication header, so there is nothing to "
                    "update from. Re-download it with: locations_import "
                    "--update {}".format(path, country)
                )
            self.stdout.write('{}: {} at sequence {} ({})'.format(
                country, os.path.basename(path), header.sequence, header.timestamp))
            server = ReplicationServer(header.url)
            try:
                state = server.get_state_info()
            finally:
                server.close()
            if state is not None:
                self.stdout.write('  server is at sequence {} ({} behind)'.format(
                    state.sequence, state.sequence - header.sequence))
                if state.sequence <= header.sequence:
                    continue
            behind.append((path, header))
        return behind

    @staticmethod
    def _missing(importer_command, country, behind):
        """
        What the import of ``country`` reads besides its extracts, and is not
        there: a part's borders and their fills, and the whole country's
        extract where the borders are to be read again -- as they will be
        once the extract ``behind`` says it is sorted, which an update from
        Geofabrik's makes it.
        """
        main = importer_command._get_osm_file_path(country)
        sorted_main = any(path == main and _stays_sorted(path, header.url) for path, header in behind)
        return [path for path in importer_command._files_read(country, sorted_main=sorted_main)
                if not os.path.exists(path)]

    @classmethod
    def _phase(cls, importer_command, country):
        """
        Where an unfinished update of ``country`` stopped: None, there is
        none; IMPORTED, after its import; DIFFS, before it -- or unsaid.
        """
        try:
            with open(cls._unfinished(importer_command, country)) as handle:
                said = handle.read().split(None, 1)
        except FileNotFoundError:
            return None
        return IMPORTED if said and said[0] == IMPORTED else DIFFS

    @classmethod
    def imported(cls, importer_command, country):
        """
        ``country`` imported by locations_import: an update of it that stopped
        before its import has only its clip and recalculation left, done by
        the next update -- not hours of import again.
        """
        if cls._phase(importer_command, country) == DIFFS:
            cls._mark(importer_command, country, IMPORTED, 'imported by locations_import')

    @classmethod
    def _mark(cls, importer_command, country, phase, note):
        with open(cls._unfinished(importer_command, country), 'w') as handle:
            handle.write('{} {} {}\n'.format(phase, datetime.now(timezone.utc).isoformat(timespec='seconds'), note))

    @staticmethod
    def _borders_read_again(importer_command, country):
        """Whether the import of ``country`` reads its part's borders again, as _with_borders decides it."""
        importer = get_importer(country)
        if not importer.borders_from:
            return False
        whole, borders, fills = importer_command._borders_files(importer)
        return not os.path.exists(borders) or importer_command._borders_stale(
            whole, borders, [local for _, local in fills], importer_command._get_osm_file_path(country))

    @staticmethod
    def _parts_reading(country):
        """The other parts merged with ``country``'s borders: every US state with one."""
        borders_from = get_importer(country).borders_from
        return [name for name, importer in registry().items()
                if name != country and importer.borders_from == borders_from]

    @staticmethod
    def _readers(importer_command, path, country):
        """``country`` and every other one whose import reads the extract ``path``."""
        found = [country]
        for name in registry():
            if name == country:
                continue
            paths = [importer_command._get_osm_file_path(name, create=False)]
            paths += [extra for _, extra in importer_command._extra_extracts(name)]
            if path in paths:
                found.append(name)
        return found

    @staticmethod
    def _check_the_land():
        """Stop before the import where the clip after it would: its table named, and not there."""
        table = land_polygons_table()
        if not table:
            return
        with connection.cursor() as cursor:
            cursor.execute('SELECT to_regclass(%s)', [table])
            if cursor.fetchone()[0] is None:
                raise CommandError(
                    'No such table: {}, which LOCATIONS_LAND_POLYGONS_TABLE names and the clip after '
                    'the import reads. Load it (locations_load_land_polygons), or unset the '
                    'setting.'.format(table))

    @staticmethod
    def _unfinished(importer_command, country):
        """
        The file that says an update of ``country`` into this database began
        and did not finish: DIFFS before its first extract is replaced,
        IMPORTED once it is imported, and removed once the clip and the
        recalculation (unless --no-recalculate) are done. The extract's header
        says how far the file is, not how far the database: without it, an
        update killed in its import was "already up to date".
        """
        return os.path.join(importer_command.data_dir, '{}.{}.update-unfinished'.format(
            country, connection.settings_dict['NAME']))

    def _apply_diffs(self, importer_command, country, path, header, server, options):
        """The diffs since ``header`` into the extract ``path``, and the file that says ``country`` is behind."""
        # libosmium picks the output format from the extension, so the
        # temporary name has to keep a recognisable one
        outfile = '{}.updating.osm.pbf'.format(path)
        if os.path.exists(outfile):
            os.remove(outfile)

        self.stdout.write('  downloading diffs from {}'.format(header.url))
        result = server.apply_diffs_to_file(
            path, outfile, header.sequence + 1,
            max_size=options['max_size'],
            outformat='pbf',
            extra_headers={'sorting': SORTED} if _stays_sorted(path, header.url) else None,
        )
        if result is None:
            self.stdout.write('  no diffs applied')
            if os.path.exists(outfile):
                os.remove(outfile)
            return

        sequence = result[0] if isinstance(result, (tuple, list)) else result
        # said before the extract is newer than the database, of every country
        # read from it: Italy's is San Marino's and the Vatican's too. One
        # imported before is behind again
        for reader in self._readers(importer_command, path, country):
            self._mark(importer_command, reader, DIFFS, 'from sequence {} of {}, by the update of {}'.format(
                header.sequence, os.path.basename(path), country))
        # replace only once the new file is complete
        os.replace(outfile, path)
        self.stdout.write('  {} now at sequence {}'.format(os.path.basename(path), sequence))

    @staticmethod
    def _check_the_rebuild():
        """
        Stop before hours of download and import where the rebuild of
        everything at the end of them would take countries out of search.
        """
        from ...search.indexer import evictions_message, reindexers

        # by name only: the counts are of the database before the update
        found = {}
        try:
            for reindexer in reindexers(show_progress=False):
                why = reindexer.by_name()
                if why:
                    found[reindexer.index.name] = why
        except Exception as error:
            # the update itself needs no search; its rebuild at the end does
            raise CommandError(
                'Could not check what the rebuild at the end would replace ({}: {}). Start the '
                'search cluster, or update without it, --no-reindex, and rebuild it later.'.format(
                    type(error).__name__, error))
        if found:
            raise CommandError(evictions_message(
                found, 'pass --replace-all (or --no-reindex, and rebuild by country)'))

    @staticmethod
    def _ensure_registers(country):
        if not registries.enabled():
            return
        for registry in get_importer(country).registries:
            try:
                registry.ensure()
            except registries.RegistryError as exc:
                raise CommandError(str(exc)) from exc

    def _reimport(self, country, path, show_progress=None):
        """
        Run the country's importer over the updated extract.

        The import upserts on OSM id, so re-running it over a newer extract
        updates the rows that changed and adds the ones that appeared. Nothing
        is deleted -- neither here nor by the merge step, which only flags
        duplicates.
        """
        self.stdout.write('  importing {} ...'.format(os.path.basename(path)))
        importer_class = get_importer(country)
        # as locations_import: a country read from another's extract -- the
        # Vatican, from Italy's -- may have no row yet
        ImportCommand.ensure_country(importer_class)
        importer = importer_class(
            importer_class.country_slug, path, show_progress=show_progress,
        )
        importer.do_import()
        importer.do_merge()
