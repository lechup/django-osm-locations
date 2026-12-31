from django.core.management.base import BaseCommand, CommandError

from ...search.indexer import (
    BULK_THREADS, evictions, evictions_message, new_index_suffix, only_uncounted, reindexers,
)


class Command(BaseCommand):
    help = (
        "Rebuild the search indexes from PostGIS. Builds a new index per location "
        "type, checks its document count against the database, then swaps the "
        "alias over. The previously live index is kept so the swap can be undone."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            'types',
            nargs='*',
            help='Location types to rebuild. Defaults to all of them.',
        )
        parser.add_argument(
            '--country',
            default=None,
            help='Rebuild only this country, named as the importer is: '
                 'poland, united-kingdom. Its index is kept apart from the '
                 'others and the alias covers them all, so countries can be '
                 'built, published and replaced one at a time.',
        )
        parser.add_argument(
            '--replace-all',
            action='store_true',
            help='Promote even where that takes out of search what this database does '
                 'not hold: country indexes under the aliases, for a rebuild of '
                 'everything (packs loaded, countries built with --country), or an index '
                 'with more than twice the documents of the build replacing it. Without '
                 'it the rebuild stops, before building where the database already says '
                 'so, and leaves what it built out of search otherwise.',
        )
        parser.add_argument(
            '-n', '--dry-run',
            action='store_true',
            help='Report what would be rebuilt, and how it compares to what is '
                 'live, without writing anything.',
        )
        parser.add_argument(
            '--no-promote',
            action='store_true',
            help='Build and populate the new index but leave the alias alone. '
                 'Use to inspect the result before switching traffic to it.',
        )
        parser.add_argument(
            '--tolerance',
            type=int,
            default=0,
            help='How many documents the new index may be short of the database '
                 'row count before the swap is refused. Default 0.',
        )
        parser.add_argument(
            '--no-progress',
            action='store_true',
            help='Never draw progress bars. They are drawn only on an '
                 'interactive terminal anyway, so this is for forcing them off '
                 'when one is attached.',
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=500,
            help='Documents per bulk request. Default 500.',
        )
        parser.add_argument(
            '--bulk-threads',
            type=int,
            default=BULK_THREADS,
            help='Threads sending the bulk requests while the next documents are built; '
                 '0 sends between batches, as before 0.4.23. Default {}.'.format(BULK_THREADS),
        )
        parser.add_argument(
            '--former-slugs',
            action='append',
            default=[],
            metavar='FILE',
            help='The slugs of the pack this build replaces, as '
                 'locations_dump_slugs wrote them: each location keeps those '
                 'it had, and earlier packs gave it, in former_slugs, which '
                 'old links are followed by. Can be given more than once.',
        )

    @staticmethod
    def _resolve_country(name):
        """
        The Country row for an importer's name, or None for everything.

        Named the way the importers are -- poland, united-kingdom -- because
        that is the vocabulary the rest of the commands use.
        """
        if not name:
            return None
        from ...models import Country
        from .importers import registry

        importers = registry()
        importer = importers.get(name)
        if importer is None:
            raise CommandError('Unknown country: {}. Known: {}.'.format(
                name, ', '.join(sorted(importers))))
        try:
            return Country.objects.get(slug=importer.country_slug)
        except Country.DoesNotExist:
            raise CommandError(
                'No row for {} yet; import it before indexing it.'.format(name))

    @staticmethod
    def _show_progress(options):
        """False when asked to be quiet, otherwise leave it to detection."""
        if options.get('no_progress') or not options.get('verbosity', 1):
            return False
        return None

    def handle(self, *args, **options):
        # one suffix for the whole run, so a rebuild is identifiable as a set
        suffix = new_index_suffix()
        selected = options['types'] or None
        country = self._resolve_country(options.get('country'))
        token = None
        if options.get('country'):
            from .importers import registry

            importer = registry()[options['country']]
            token = importer.index_token_for()
            if importer.group and not selected:
                # A part of a country leaves the country out: 53 packs each
                # carrying "United States" with its own state's border would
                # be 53 countries once loaded together. The group's country
                # document is built once, from all of them.
                from ...search.indexes import INDEXES

                selected = [name for name in INDEXES if name != 'countries']
        former = None
        if options.get('former_slugs') and not options['dry_run']:
            from ...search.former_slugs import FormerSlugs

            former = FormerSlugs(options['former_slugs'])
            self.stdout.write('former slugs: {} read from {}'.format(
                former.load(), ', '.join(options['former_slugs'])))
        try:
            targets = reindexers(
                selected,
                suffix=suffix,
                country=country,
                token=token,
                batch_size=options['batch_size'],
                bulk_threads=options['bulk_threads'],
                show_progress=self._show_progress(options),
                former_slugs=former,
            )
        except ValueError as exc:
            raise CommandError(str(exc))

        guarded = not options.get('replace_all') and not options['no_promote']
        rows = {}
        if guarded:
            # before hours of building, where the database says it already
            rows = {reindexer.index.name: reindexer.database_count() for reindexer in targets}
            found = evictions(targets, rows=rows)
            if found:
                if options['dry_run']:
                    self.stdout.write(evictions_message(found, 'pass --replace-all'))
                else:
                    raise CommandError(evictions_message(found, 'pass --replace-all'))

        if options['dry_run']:
            return self._report(targets)

        failures = []
        promoted = []
        unmarked = []
        for position, reindexer in enumerate(targets):
            name = reindexer.index.name
            # counted again: an hour's build of places may see rows merged away
            expected = reindexer.database_count()
            self.stdout.write('{}: {} rows in the database'.format(name, expected))

            reindexer.create()
            self.stdout.write('  building {}'.format(reindexer.index_name))
            try:
                reindexer.populate(total=expected)
            except BaseException:
                # what it built is no build: left, it would be the newest of its
                # country, which a rollback or --forward could put under the alias.
                # A run killed outright leaves it saying it never finished, and
                # so is one whose senders still write: deleted, a late bulk
                # would make it again, a mapping of its own and no marker
                try:
                    if reindexer.still_sending():
                        self.stderr.write('  {} left, saying it never finished: its bulk senders '
                                          'still write to it'.format(reindexer.index_name))
                    else:
                        reindexer.delete()
                except Exception as error:
                    self.stderr.write('  {} not deleted: {}'.format(reindexer.index_name, error))
                raise
            if reindexer.without_geometry:
                self.stdout.write('  {} indexed without the geometry OpenSearch refused:'.format(
                    len(reindexer.without_geometry)))
                for pk, label, reason in reindexer.without_geometry:
                    self.stdout.write('    {} {}: {}'.format(pk, label, reason))

            actual = reindexer.indexed_count()
            self.stdout.write('  indexed {} of {}'.format(actual, expected))

            shortfall = expected - actual
            if shortfall > options['tolerance']:
                failures.append(
                    '{}: indexed {} of {} rows ({} missing, tolerance {})'.format(
                        name, actual, expected, shortfall, options['tolerance']
                    )
                )
                self.stderr.write(
                    '  NOT promoting {}: {} documents short'.format(
                        reindexer.index_name, shortfall
                    )
                )
                continue

            # whole, and counted: a rollback may come back to it
            try:
                reindexer.mark_built(actual)
            except Exception as error:
                # days of building are not lost for a timeout: promoted all the
                # same, and the run fails at its end, so nothing exports it
                # before it says so
                unmarked.append('{} is whole, and could not say so in its mapping ({}: {}); once the '
                                'cluster answers: locations_index_cleanup --mark-built {}'.format(
                                    reindexer.index_name, type(error).__name__, error, reindexer.index_name))
                self.stderr.write('  ' + unmarked[-1])
            if options['no_promote']:
                self.stdout.write('  built but not promoted (--no-promote)')
                continue

            # once more with what was built, and what is served now: a pack
            # may have been loaded meanwhile. Each type as it is built, as
            # before: a run that fails in addresses, days in, keeps the rest.
            # And the types still to build, by the rows they will have: the
            # countries, seeded in every database, pass on their own, and
            # promoted would take a pack's country out before its streets stopped
            found = {}
            if guarded:
                try:
                    found = evictions([reindexer], built=True)
                except Exception as error:
                    self._unchecked(reindexer, error, promoted, failures)
                try:
                    found.update(evictions(targets[position + 1:], rows=rows))
                except Exception as error:
                    # what this type's own check found stands: refused
                    # below, deleted; with nothing found, kept
                    if not found or only_uncounted(found):
                        self._unchecked(reindexer, error, promoted, failures)
            if found and only_uncounted(found):
                # nothing found wrong with the build, only not looked for:
                # kept, as days of addresses are not deleted for a timeout
                raise CommandError(evictions_message(
                    found, 'run it again with --replace-all', promoted=promoted,
                    kept=[reindexer.index_name]) + self._short(failures))
            if found:
                reindexer.delete()
                raise CommandError(evictions_message(
                    found, 'run it again with --replace-all', [reindexer.index_name], promoted)
                    + self._short(failures))
            replaced = reindexer.promote()
            promoted.append(reindexer.index_name)
            self.stdout.write('  alias {} -> {}'.format(reindexer.alias, reindexer.index_name))
            for old in replaced:
                if old != reindexer.index_name:
                    self.stdout.write('  previous index kept: {}'.format(old))

        if failures or unmarked:
            raise CommandError(
                'Reindex incomplete:\n  ' + '\n  '.join(failures + unmarked)
            )

    def _unchecked(self, reindexer, error, promoted, failures):
        """Stop where the check itself failed: the build kept, nothing found wrong with it."""
        # it is the newest of its kind, and --forward would promote it unchecked
        raise CommandError(
            'Could not check what promoting {} would replace ({}: {}). {}It is kept, '
            'under no alias; locations_index_cleanup --forward would promote it '
            'without this check. Run the rebuild again once the cluster answers.{}'.format(
                reindexer.index_name, type(error).__name__, error,
                'Promoted before that: {}. '.format(', '.join(promoted)) if promoted else '',
                self._short(failures)))

    @staticmethod
    def _short(failures):
        """The types refused before a stop for being short, which the stop would leave unsaid."""
        return ''.join('\nNot promoted either, short: ' + failure for failure in failures)

    def _report(self, targets):
        for reindexer in targets:
            database = reindexer.database_count()
            live = reindexer.live_count()
            self.stdout.write(
                '{}: {} rows in the database, {} currently indexed ({:+d})'.format(
                    reindexer.index.name, database, live, database - live
                )
            )
            self.stdout.write('  would build {}'.format(reindexer.index_name))
