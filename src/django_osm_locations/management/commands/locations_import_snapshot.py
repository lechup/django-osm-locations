"""
Load a published index, and put it where the API can see it.

The restore itself is one API call. What this adds is the four things that
call does not do, any of which leaves a consumer with a working index and an
empty or failing API: the repository has to be found first, the restore has
to be waited for -- the call returns long before the shards are back --
aliases are not restored, and a second country must join the first rather
than replace it.
"""
import re

from django.core.management.base import BaseCommand, CommandError

from ... import __version__
from ...search.client import get_client, get_index_prefix
from ...search.snapshots import (
    DATED,
    DEFAULT_REPOSITORY,
    DEFAULT_REPOSITORY_PATH,
    PACK_TOKENS,
    RESTORE_REQUEST_TIMEOUT,
    _asked_once,
    describe,
    forget_repository,
    not_a_packs,
    not_of,
    of_types_unknown,
    pack_tokens,
    packed_under,
    parts_said,
    point_aliases,
    register_repository,
    renamed,
    repository_for,
    restore,
    retire_older,
    said,
    twice,
    version_tuple,
    wait_for_restore,
)


class Command(BaseCommand):
    help = (
        "Restore a published snapshot and point the aliases at it. Several "
        "countries can be loaded one after another; each joins the aliases "
        "rather than replacing what is already there."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            'snapshot', nargs='?', default=None,
            help='Name of the snapshot in the repository, e.g. pl-2026-09-24. '
                 'Not needed with --list.',
        )
        parser.add_argument(
            '--in', dest='directory', default=None,
            help='Directory the snapshot was extracted into, named relative to '
                 'the snapshots root -- pl, gb, all. Defaults to the first '
                 'part of the snapshot name, which is what publishing produces.',
        )
        parser.add_argument(
            '--root', default=DEFAULT_REPOSITORY_PATH,
            help='Directory the cluster reads snapshots under, as the cluster '
                 'sees it. Must match path.repo. Default {}.'.format(
                     DEFAULT_REPOSITORY_PATH),
        )
        parser.add_argument(
            '--group', default=None,
            help='Load every part of a country imported a part at a time: '
                 '--group us restores each unpacked us-* directory -- us-ca, '
                 'us-tx, and us, the country itself -- and they search as one.',
        )
        parser.add_argument(
            '--host-root', default='local/snapshots',
            help='Where those directories are on this machine, for --group: '
                 'the directory the cluster sees as --root. Default '
                 'local/snapshots, as docker-compose.local.yml mounts it.',
        )
        parser.add_argument(
            '--ignore-version', action='store_true',
            help='Load a pack even though it says it needs a newer version of '
                 'this package than the one installed, leaving out its indexes '
                 'of a type this one does not know. What an older reader '
                 'makes of a newer index is not known.',
        )
        parser.add_argument(
            '--any-part', action='store_true',
            help='Load a pack whatever part its name or directory says -- one '
                 'named pl-<date> of an index of everything, say. What it '
                 'holds replaces what is loaded of each of its tokens, and an '
                 'index of everything is replaced by no pack of a part.',
        )
        parser.add_argument(
            '--list', action='store_true', dest='list_only',
            help='List what is loadable. With --in, what that directory holds; '
                 'without it, every repository already registered.',
        )

    @staticmethod
    def directory_for(options):
        """
        Which directory to read, from what the caller said or the name implies.

        A published snapshot is named `<country>-<date>` and lives in a
        directory named for that country, so the name gives the directory
        away. It is a convention rather than a rule, which is why `--in` is
        there: someone who extracted the tarball elsewhere is not stuck.
        """
        if options.get('directory'):
            return options['directory']
        name = options.get('snapshot') or ''
        # everything before the date: pl-2026-09-24 is in pl, a state's
        # us-ca-2026-10-18 in us-ca
        return re.sub(r'-\d{4}-\d{2}-\d{2}$', '', name) or None

    @staticmethod
    def group_directories(group, host_root):
        """The unpacked parts of a group under ``host_root``: ``us`` and every ``us-*``."""
        import os

        if not os.path.isdir(host_root):
            return []
        return sorted(
            name for name in os.listdir(host_root)
            if (name == group or name.startswith(group + '-'))
            and os.path.isdir(os.path.join(host_root, name))
        )

    DATED = DATED

    def handle(self, *args, **options):
        client = get_client()
        prefix = get_index_prefix()

        if options['list_only']:
            directory = self.directory_for(options)
            if not directory:
                return self._list_registered(client)
            repository, location = self._register(client, directory, options)
            return self._list(client, repository, location)

        target = options.get('group') or options.get('snapshot')
        if not target:
            raise CommandError(
                'Which snapshot? Pass its name, or --list to see what is '
                'already registered.')

        # A dated name is that version. An undated one is the newest of it:
        # pl is Poland's latest pack, and us -- which has no directory of its
        # own but parts, us-ca, us-tx -- the latest of every part.
        if self.DATED.search(target) and not options.get('group'):
            return self._load(client, prefix, self.directory_for(options), target, options)
        if options.get('directory'):
            return self._load(client, prefix, options['directory'], None, options)
        directories = self.group_directories(target, options['host_root'])
        if not directories:
            # not unpacked here, or unpacked where only the cluster can see
            directories = [target]
        # a part loaded and out of search does not stop the rest: said at the end
        unsearched = []
        for directory in directories:
            try:
                self._load(client, prefix, directory, None, options)
            except self.NotSearched as error:
                if len(directories) == 1:
                    raise
                unsearched.append(str(error))
        if unsearched:
            raise CommandError('\n'.join(unsearched))

    @staticmethod
    def _within_bounds(client, repository, name, indexes, packed):
        """
        Refuse a pack bigger than this package makes one: every index of one
        shard (indexes.SETTINGS), one of each type and token, and no more of
        them than this version's types of its every country and of
        everything. A restore takes its shards from the cluster's limit,
        which every other application shares.

        The shards of each index as the restore reads them, from the index's
        own metadata (the snapshot's status), not the count the snapshot
        says of itself: a crafted pack writes both.
        """
        from ...search.indexes import INDEXES, SETTINGS

        # the cheap first: the status reads every index's metadata
        most = len(INDEXES) * (len(PACK_TOKENS) + 1)
        if len(indexes) > most:
            raise CommandError(
                'Snapshot {} holds {} indexes, more than this version\'s {} types of its every country '
                'could be ({}): it is not loaded.'.format(said(name), len(indexes), len(INDEXES), most))
        again = twice(indexes, packed)
        if again:
            raise CommandError(
                'Snapshot {} holds two of a type and part: {}. It is not loaded: both would answer '
                'every search.'.format(said(name), ', '.join(again)))
        each = SETTINGS['index']['number_of_shards']
        try:
            # it reads every shard's files, of a pack maybe still being written
            # out to the disk: given the restore's seconds, asked once
            with _asked_once(client):
                status = client.snapshot.status(repository=repository, snapshot=name,
                                                params={'request_timeout': RESTORE_REQUEST_TIMEOUT})
        except Exception as error:
            raise CommandError('The shards of snapshot {} cannot be read: {}. It is not loaded.'.format(
                said(name), said(error)))
        held = ((status.get('snapshots') or [{}])[0].get('indices')) or {}
        shards = {index: ((held.get(index) or {}).get('shards_stats') or {}).get('total') for index in indexes}
        over = sorted(index for index, count in shards.items() if not isinstance(count, int) or count > each)
        if over:
            raise CommandError(
                'Snapshot {} holds indexes of more shards than {}, every pack index\'s, or of none said: {}. '
                'It is not loaded: a restore takes them from the cluster\'s limit.'.format(
                    said(name), each, ', '.join('{} ({})'.format(index, said(shards[index])) for index in over)))

    class NotSearched(CommandError):
        """A pack in the cluster with indexes under no alias."""

    def _register(self, client, directory, options):
        repository, location = repository_for(directory, root=options['root'])
        # what is in the directory now, not what the cluster last saw there:
        # a pack unpacked over it since is read through that memory as empty
        forget_repository(client=client, name=repository)
        try:
            register_repository(client=client, name=repository, location=location)
        except RuntimeError as error:
            raise CommandError(said(error))
        return repository, location

    def _load(self, client, prefix, directory, name, options):
        """
        Restore one snapshot -- the given one, or the newest in the directory
        -- and put it under the aliases in place of an older version of the
        same part, if one is loaded: two versions of a state under one alias
        would answer every search twice.
        """
        repository, location = self._register(client, directory, options)
        if name is None:
            found = client.snapshot.get(repository=repository, snapshot='_all')
            names = sorted(s['snapshot'] for s in found.get('snapshots') or [])
            if not names:
                self.stdout.write('{}: nothing to load{}'.format(
                    said(location), self._why_empty(directory, options)))
                return
            name = names[-1]
            # what the directory says, not the operator: printed again and again
            if not name.isprintable():
                raise CommandError('{}: the newest snapshot is named {!r}, which no pack is. It is not '
                                   'loaded.'.format(said(location), name))
        snapshot = self._snapshot(client, repository, location, name)
        # a snapshot whose taking failed, or did not finish, is no pack
        if snapshot.get('state') != 'SUCCESS':
            raise CommandError('Snapshot {} is {!r}, not SUCCESS: it is not loaded. Unpack the pack '
                               'again, or download it again.'.format(name, snapshot.get('state')))
        indexes = sorted(snapshot.get('indices') or [])
        if not indexes:
            raise CommandError('Snapshot {} holds no indexes.'.format(name))
        self._check_version(name, snapshot.get('metadata') or {}, options)
        # a restore makes an index of every name it holds: only a pack's
        packed = packed_under(indexes)
        ignoring = options.get('ignore_version')
        odd = not_a_packs(indexes, packed) if packed else indexes
        newer = of_types_unknown(odd, packed)
        if ignoring and newer:
            # a newer version's: what this one does not search, left out
            self.stdout.write('  leaves out {}: of a type {} does not know (--ignore-version)'.format(
                ', '.join(newer), __version__))
            odd = [index for index in odd if index not in newer]
            indexes = [index for index in indexes if index not in newer]
        if odd:
            raise CommandError(
                'Snapshot {} holds indexes no pack of this version has: {}. It is not loaded: a '
                'restore would make them in the cluster, beside whatever else is there.{}'.format(
                    said(name), ', '.join(repr(index) for index in odd),
                    ' Those of a type a newer version has are left out with --ignore-version.'
                    if newer and not ignoring else ''))
        if not indexes:
            # all of a type this version does not know: nothing to load, and
            # nothing loaded -- not "already loaded"
            raise CommandError('Snapshot {} holds no index of a type {} knows: nothing is loaded.'.format(
                said(name), __version__))
        self._within_bounds(client, repository, name, indexes, packed)
        tokens = pack_tokens(indexes, packed)
        # of a country no importer of this version makes: a newer version's,
        # which the next pack of it replaces as any -- said, not refused
        unknown = sorted(token for token in tokens if token and token not in PACK_TOKENS)
        if unknown:
            self.stdout.write('  holds indexes of {}, which no importer of {} makes: of a newer version\'s '
                              'country, or of no pack'.format(', '.join(unknown), __version__))
        # of the part its name says, and its directory -- the snapshot's name
        # is the pack's own -- and of their states: a de pack of Poland's
        # indexes would replace Poland as it loads (retire_older), and an
        # index of everything in it, or of a part it is not, would not be
        # replaced by the next de pack, and answer beside it. A pack of all,
        # or of a name of the operator's own, holds what was exported
        for part in [] if options.get('any_part') else parts_said(name, directory):
            other = not_of(part, tokens)
            if other:
                raise CommandError(
                    'Snapshot {} holds indexes of {}, not of {}: it is not loaded, so that it replaces '
                    'nothing it is not, and what it holds is replaced by the next pack of {}. A pack '
                    'of your own loads with --any-part.'.format(said(name), ', '.join(other), part, part))
        # under this site's prefix, not the one it was packed under: another
        # site sharing the cluster reads the aliases of that one
        checked = indexes
        indexes, rename = renamed(indexes, packed, prefix)
        if rename:
            self.stdout.write('  restored under {}-, not {}- as packed'.format(prefix, packed))
        if all(client.indices.exists(index=i) for i in indexes):
            return self._already_loaded(client, prefix, name, indexes)
        clashes = [i for i in indexes if client.indices.exists(index=i)]
        if clashes:
            raise CommandError(
                'Partly loaded: {}. Delete those indexes first.'.format(', '.join(clashes)))

        self.stdout.write('restoring {} index(es) from {}'.format(len(indexes), name))
        try:
            restore(name, client=client, repository=repository, rename_to=rename, indices=checked)
        except Exception as error:
            # what the cluster says of a pack quotes the pack
            raise CommandError('The cluster did not take the restore of {} on: {}. Nothing is loaded.'.format(
                said(name), said(error)))
        # Nothing goes under an alias, and nothing older is retired, until
        # every primary is active: until then what is loaded keeps answering.
        try:
            wait_for_restore(indexes, client=client, on_progress=self._progress())
        except RuntimeError as error:
            raise CommandError(
                '{} did not finish restoring, so nothing was put under the aliases and '
                'whatever was loaded before still answers: {}. Delete {} and load it '
                'again.'.format(said(name), said(error), ', '.join(indexes)))
        aliased = point_aliases(indexes, client=client, prefix=prefix)
        if len(aliased) < len(indexes):
            raise CommandError(
                '{} restored, but only {} of its {} indexes went under an alias, so it is not searched: '
                '{}. Delete them, and load it with the version that made it.'.format(
                    name, len(aliased), len(indexes), ', '.join(indexes)))
        for index in indexes:
            self.stdout.write('  {}'.format(index))
        for index in retire_older(indexes, client=client, prefix=prefix):
            self.stdout.write('  replaces {}'.format(index))
        self.stdout.write('aliases now serving: {}'.format(', '.join(sorted(set(aliased)))))

    def _already_loaded(self, client, prefix, name, indexes):
        """
        A pack restored before: said so, and which of its indexes are under
        no alias -- taken out of search since, by a rebuild of everything, a
        rollback, or a newer pack. Nothing is put back: what answers instead
        was chosen, or an index of everything that holds this country too.
        """
        from ...search.snapshots import _alias_for

        def token(index, alias):
            # us-ca of <alias>-us-ca-<stamp>; '' of an index of everything
            rest = index[len(alias) + 1:]
            return rest.rsplit('-', 1)[0] if '-' in rest else ''

        away, replaced, beside, overlapping = [], set(), set(), set()
        for index in indexes:
            alias = _alias_for(index, prefix)
            served = set(client.indices.get_alias(name=alias)) if alias and \
                client.indices.exists_alias(name=alias) else set()
            if not alias or index in served:
                continue
            away.append(index)
            for other in served:
                if not token(index, alias):
                    # an index of everything retires nothing when loaded
                    # (retire_older matches a token), and holds every country
                    overlapping.add(other)
                elif token(other, alias) == token(index, alias):
                    replaced.add(other)
                elif not token(other, alias):
                    beside.add(other)
        if not away:
            self.stdout.write('{}: already loaded'.format(name))
            return
        # what loading it again does to what answers now, which is the
        # person's to weigh: the same part is retired, deleted; an index of
        # everything stays, and holds the country too
        then = ''
        if replaced:
            then += (' Loaded again, it replaces what answers for it now, which is then deleted: '
                     '{}.'.format(', '.join(sorted(replaced))))
        if beside:
            then += (' It would answer beside an index of everything, which holds its country '
                     'too, so twice: {}.'.format(', '.join(sorted(beside))))
        if overlapping:
            then += (' It is an index of everything, and would answer beside what answers now, '
                     'replacing none of it, so what both hold twice: {}.'.format(
                         ', '.join(sorted(overlapping))))
        # every index of it: one left in the cluster stops the load as partial
        raise self.NotSearched(
            '{} is in the cluster, but under no alias, so not searched: {}. Something took it out '
            'of search -- a rebuild of everything, a rollback, a newer pack -- and loading it '
            'again changes nothing while it is there. To serve it again, delete every index of it '
            '(DELETE /{}) and load it again.{}'.format(name, ', '.join(away), ','.join(indexes), then))

    #: Seconds between progress lines while a restore is copied back.
    PROGRESS_EVERY = 60

    def _progress(self):
        """A reporter for wait_for_restore: a line a minute, not one a poll."""
        import time

        last = [None]

        def report(active, total, recovered, size):
            now = time.monotonic()
            if last[0] is not None and now - last[0] < self.PROGRESS_EVERY:
                return
            last[0] = now
            copied = ', {:.0%} of {:.1f} GB copied so far'.format(
                recovered / size, size / 1e9) if size else ''
            self.stdout.write('  {} of {} shard(s) active{}'.format(active, total, copied))
        return report

    @staticmethod
    def _why_empty(directory, options):
        """
        Why a directory holding a snapshot lists none, when it does.

        The repository's manifest is its highest index-N. A pack unpacked over
        a directory that once held a newer, emptied one -- its snapshot
        deleted after packing -- brings its own index-N back beside that one,
        and the newer, empty manifest is the one read.
        """
        import glob
        import os

        here = os.path.join(options['host_root'], directory)
        if not glob.glob(os.path.join(here, 'snap-*.dat')):
            return ''
        return (' -- yet {} holds snapshot files: an emptier index-N from an '
                'older repository there is read first. Remove the directory and '
                'unpack the pack again.'.format(said(here)))

    def _list_registered(self, client):
        """
        What the cluster already knows about.

        Nothing on a fresh machine, which is the common case and worth saying
        plainly: a consumer who has just unpacked a download has a directory,
        not a repository, and no API can find it for them.
        """
        found = client.snapshot.get_repository() or {}
        ours = sorted(n for n in found if n.startswith(DEFAULT_REPOSITORY))
        if not ours:
            return self.stdout.write(
                'No snapshot repository registered yet. Say which directory to '
                'look in: --list --in pl, naming the directory you unpacked.')
        for repository in ours:
            self._list(client, repository,
                       (found[repository].get('settings') or {}).get('location', ''))

    def _list(self, client, repository, location):
        found = client.snapshot.get(repository=repository, snapshot='_all')
        snapshots = found.get('snapshots') or []
        if not snapshots:
            return self.stdout.write('{}: empty'.format(said(location or repository)))
        self.stdout.write('{}:'.format(said(location or repository)))
        # what a directory holds, which anyone may have made: said as printable
        for snapshot in snapshots:
            self.stdout.write('  {}  {} index(es)  {}  {}'.format(
                said(snapshot.get('snapshot')),
                len(snapshot.get('indices') or []),
                said(snapshot.get('state', '')),
                describe(snapshot.get('metadata')),
            ))

    @staticmethod
    def _snapshot(client, repository, location, name):
        try:
            found = client.snapshot.get(repository=repository, snapshot=name)
        except Exception as error:
            raise CommandError(
                'No snapshot {} in {}: {}. If you unpacked it somewhere else, '
                'pass --in <directory>.'.format(said(name), said(location), said(error)))
        return (found.get('snapshots') or [{}])[0]

    def _check_version(self, name, metadata, options):
        """
        Say what built the pack, and refuse one that needs a newer reader.

        A pack made before packs carried this says nothing, and loads as it
        always did: every one of them loads with 0.2.0 or later.
        """
        self.stdout.write('{}: {}'.format(name, describe(metadata)))
        needs = metadata.get('loads_with')
        # one it cannot read ('latest', 'v0.9') is no less than this version:
        # it is a reader it does not know, newer or not
        if not needs or (version_tuple(needs) and version_tuple(needs) <= version_tuple(__version__)):
            return
        if options.get('ignore_version'):
            self.stdout.write('  loading it anyway with {} (--ignore-version)'.format(__version__))
            return
        raise CommandError(
            '{} needs django-osm-locations {} or later to load; this is {}. Upgrade, '
            'or pass --ignore-version to load it regardless.'.format(name, said(needs), __version__))
