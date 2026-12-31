"""
Package a country's live indexes for publication.

What stands between a fresh checkout and a working search today is about
thirteen hours: importing an extract, clipping borders to the coastline,
recalculating slugs and ancestry, and indexing. A published snapshot removes
all of it for anyone who only wants to search.
"""
from django.core.management.base import BaseCommand, CommandError

from ...registries import exported_registries
from ...search.client import get_client, get_index_prefix
from ...search.indexer import unfinished
from ...search.snapshots import (
    DEFAULT_REPOSITORY_PATH,
    _pack_shape,
    create,
    describe,
    indexes_for,
    merge,
    not_a_packs,
    not_of,
    pack_metadata,
    packed_under,
    parts_said,
    register_repository,
    repository_for,
    twice,
)


class Command(BaseCommand):
    help = (
        "Snapshot the live indexes for one country, ready to publish. The "
        "cluster must have been started with path.repo set; see "
        "docker-compose.local.yml."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            'country', nargs='?', default=None,
            help='ISO 3166-1 alpha-2 code of the country to package, lowercased '
                 '-- pl, gb, dk. Omit to snapshot everything the aliases point '
                 'at, which is what a single-country deployment wants.',
        )
        parser.add_argument(
            '--name', default=None,
            help='Snapshot name. Defaults to the country and the date, which '
                 'is what a consumer needs to see: how old the data is, not '
                 'when the snapshot was taken.',
        )
        parser.add_argument(
            '--root', default=DEFAULT_REPOSITORY_PATH,
            help='Directory the cluster writes snapshots under, as the cluster '
                 'sees it. Must match path.repo. Each country is written to a '
                 'directory of its own beneath it, which is what makes one '
                 'country a download of its own. Default {}.'.format(
                     DEFAULT_REPOSITORY_PATH),
        )

    @staticmethod
    def default_name(country):
        from datetime import date
        return '{}-{}'.format(country or 'all', date.today().isoformat())

    def handle(self, *args, **options):
        client = get_client()
        prefix = get_index_prefix()
        country = (options.get('country') or '').lower() or None

        indexes = indexes_for(country, prefix=prefix, client=client)
        if not indexes:
            raise CommandError(
                'Nothing is aliased for {}. Index it before packaging it.'.format(
                    country or 'any country'))

        repository, location = repository_for(country, root=options['root'])
        name = options['name'] or self.default_name(country)
        # what the loader would refuse, said now, not after the merge and
        # the snapshot: names it does not read as a pack's, of this prefix,
        # two of a type and part, and a pack named for a part holds that part alone
        odd = not_a_packs(indexes, prefix)
        if odd or packed_under(indexes) != prefix:
            raise CommandError(
                "The indexes of {} are not named as a pack's of the prefix {} -- {} -- so "
                'locations_import_snapshot would refuse it, or load it under another.'.format(
                    country or 'every country', prefix, ', '.join(odd or indexes)))
        # a build that never said it was done, packed, is unfinished in
        # every cluster it is loaded into: no rollback, and removable
        broken = sorted(unfinished(indexes, client))
        if broken:
            raise CommandError(
                '{} never said its build was done. Rebuild it, or, a whole build that could not say '
                'so, locations_index_cleanup --mark-built it once checked.'.format(', '.join(broken)))
        again = twice(indexes, prefix)
        if again:
            raise CommandError(
                'Two indexes of a type and part are under the aliases: {}. locations_import_snapshot '
                'would refuse it: point the alias at one (locations_build_group_country retires '
                'none it replaces), and delete the other.'.format(', '.join(again)))
        shape = _pack_shape(prefix)
        tokens = {shape.fullmatch(index).group('token') for index in indexes if shape.fullmatch(index)}
        for part in parts_said(name, location):
            other = not_of(part, tokens)
            if other:
                raise CommandError(
                    'Named {}, in {}, it would be a pack of {}, but it holds indexes of {}: '
                    'locations_import_snapshot would refuse it. Export the country alone '
                    '(locations_export_snapshot {}), or give it a name of your own, one no part '
                    'has (--name mine-2026-12-20).'.format(name, location, part, ', '.join(other), part))

        try:
            register_repository(client=client, name=repository, location=location)
        except RuntimeError as error:
            raise CommandError(str(error))

        self.stdout.write('packaging {} index(es) as {}'.format(len(indexes), name))
        for index in indexes:
            self.stdout.write('  {}'.format(index))

        # what is published is scored by its own term statistics: no
        # document written again may linger in them, deleted
        self.stdout.write('merging each into one segment')
        try:
            merge(indexes, client=client)
        except RuntimeError as error:
            raise CommandError(str(error))

        def report(state, done, total):
            self.stdout.write('  {} {}/{} shards'.format(state, done, total))

        # what built it travels inside it, for the loader to check
        metadata = pack_metadata()
        # and the registers its houses were added from, with the date of
        # their data as this database noted it, for the pack's NOTICE
        metadata['registries'] = exported_registries(indexes, client)
        state = create(
            name, indexes, client=client, repository=repository,
            on_progress=report if options.get('verbosity', 1) > 1 else None,
            metadata=metadata,
        )
        if state == 'PARTIAL':
            raise CommandError(
                'Snapshot {} came out PARTIAL: some shards did not make it. '
                'OpenSearch does not treat that as an error, so it would '
                'publish as though it were whole.'.format(name))
        if state != 'SUCCESS':
            # FAILED -- every shard, a full disk -- is no pack: OpenSearch will
            # not restore it, and country-db.sh would pack it and drop the database
            try:
                found = client.snapshot.get(repository=repository, snapshot=name)['snapshots'][0]
                why = found.get('reason') or found.get('failures') or 'no reason given'
            except Exception as error:
                why = 'its reason could not be read: {}'.format(error)
            raise CommandError('Snapshot {} came out {}: it cannot be restored, and is not a pack ({}).'.format(
                name, state, why))

        self.stdout.write('  {}'.format(describe(metadata)))
        self.stdout.write(
            'written to {} on the cluster. That directory is the unit of '
            'publication: `make pack {}` tars it, splits it under '
            'the 2GB a release asset may be, and writes the checksums.'.format(
                location, name)
        )
