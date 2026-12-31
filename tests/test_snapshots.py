"""
Publishing an index, and loading a published one.

Thirteen hours of importing, clipping, recalculating and indexing stand
between a fresh checkout and a working search. A published snapshot removes
all of it -- provided the two things the snapshot API does not do for us are
done, because either one leaves a consumer with a working index and an empty
API: a restore brings back index names but not aliases, and a second country
must join the first rather than evict it.
"""
from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest

from django_osm_locations.search import snapshots
from django_osm_locations.search.indexes import INDEXES


class FakeIndices:
    def __init__(self, aliases=None, existing=()):
        self._aliases = aliases or {}
        self._existing = set(existing)
        self.alias_actions = []
        self.deleted = []
        #: shared with FakeCluster.log by a test that cares about the order
        self.log = None

    def exists_alias(self, name):
        return name in self._aliases

    def get_alias(self, name):
        return {index: {} for index in self._aliases.get(name, [])}

    def exists(self, index):
        return index in self._existing

    def update_aliases(self, body):
        self.alias_actions.extend(body['actions'])
        if self.log is not None:
            self.log.append('alias')

    def delete(self, index):
        self.deleted.append(index)
        if self.log is not None:
            self.log.append('delete')

    #: indexes whose build says it never finished
    unfinished = ()

    def get_mapping(self, index, params=None):
        return {name: {'mappings': {'_meta': {'built': {'complete': False}} if name in self.unfinished else {}}}
                for name in index.split(',')}


class FakeSnapshot:
    def __init__(self, states=None):
        self.created = []
        self.restored = []
        self.repositories = []
        #: registrations and forgettings, in order
        self.ops = []
        self.fail_register = False
        #: states returned by successive get() calls, as a real snapshot
        #: reports IN_PROGRESS before it reports SUCCESS
        self.states = list(states or ['SUCCESS'])
        self.gets = 0
        #: what the snapshot holds: a pack's index, as the loader wants
        self.indices = ['locations-places-pl-20260101000000']
        #: shards of an index, as its own metadata in the snapshot says: 1 unless here
        self.shards = {}

    def get(self, repository, snapshot):
        self.gets += 1
        state = self.states[min(self.gets - 1, len(self.states) - 1)]
        return {'snapshots': [{'snapshot': snapshot, 'state': state,
                               'indices': self.indices, 'shards': {'successful': 1, 'total': 1}}]}

    def status(self, repository, snapshot, params=None):
        self.status_params = params
        self.status_retried_on_timeout = self.transport.retry_on_timeout
        found = self.get(repository, snapshot)['snapshots'][0]
        return {'snapshots': [{'snapshot': snapshot, 'indices': {
            index: {'shards_stats': {'total': self.shards.get(index, 1)}} for index in found.get('indices') or []}}]}

    def create_repository(self, repository, body):
        if self.fail_register:
            raise RuntimeError('access denied')
        self.repositories.append((repository, body))
        self.ops.append(('register', repository))

    def delete_repository(self, repository):
        if not any(name == repository for name, _ in self.repositories):
            error = RuntimeError('repository_missing_exception')
            error.status_code = 404
            raise error
        self.repositories = [(n, b) for n, b in self.repositories if n != repository]
        self.ops.append(('forget', repository))

    def get_repository(self):
        return {name: {'settings': body['settings']}
                for name, body in self.repositories}

    def create(self, repository, snapshot, body, params):
        self.created.append((snapshot, body, params))

    def restore(self, repository, snapshot, body, params):
        self.restored.append((snapshot, body, params))
        self.retried_on_timeout = self.transport.retry_on_timeout


class FakeTransport:
    retry_on_timeout = True


def health(status, active=0, initializing=0, unassigned=0, primaries=None):
    """
    A cluster health answer for the one index ``i``.

    ``primaries`` is (active, of); left out, a green or yellow answer has its
    one primary active and a red one does not, and ``()`` is an index the
    cluster has not created.
    """
    if primaries is None:
        primaries = (1, 1) if status in ('green', 'yellow') else (0, 1)
    indices = {'i': {'active_primary_shards': primaries[0],
                     'number_of_shards': primaries[1]}} if primaries else {}
    return {'status': status, 'active_shards': active,
            'initializing_shards': initializing, 'unassigned_shards': unassigned,
            'indices': indices}


class FakeCluster:
    """Successive health answers, as a restore goes from red to green."""

    def __init__(self, healths=None):
        self.healths = list(healths or [health('green', active=1)])
        self.polls = 0
        self.log = None
        self.explained = 0

    def health(self, index, params):
        self.polls += 1
        if self.log is not None:
            self.log.append('health')
        answer = dict(self.healths[min(self.polls - 1, len(self.healths) - 1)])
        # what is said of `i` is said of whatever index was asked about
        said = answer.get('indices') or {}
        if 'i' in said:
            answer['indices'] = dict({name: said['i'] for name in index.split(',')}, **said)
        return answer

    def allocation_explain(self):
        self.explained += 1
        return {'allocate_explanation': 'cannot allocate because allocation is not permitted',
                'node_allocation_decisions': [{'deciders': [
                    {'explanation': 'the node is above the high watermark'}]}]}


class FakeClient:
    def __init__(self, aliases=None, existing=(), healths=None):
        self.indices = FakeIndices(aliases, existing)
        self.indices.recovery = lambda index: {}
        self.transport = FakeTransport()
        self.snapshot = FakeSnapshot()
        self.snapshot.transport = self.transport
        self.cluster = FakeCluster(healths)

    def search(self, index, body):
        """Houses of no register: the export asks which it holds (registries.exported_registries)."""
        return {'aggregations': {'registries': {'buckets': []}}}


ALIASES = {
    'locations-streets': ['locations-streets-pl-20260101000000', 'locations-streets-dk-20260101000000'],
    'locations-places': ['locations-places-pl-20260101000000'],
}


class TestRepositoryRegistration:
    def test_a_cluster_without_path_repo_says_so(self):
        """
        OpenSearch reports this as access being denied, which reads like a
        filesystem permission problem and is not one.
        """
        client = FakeClient()
        client.snapshot.fail_register = True
        with pytest.raises(RuntimeError, match='path.repo'):
            snapshots.register_repository(client=client)

    def test_it_registers_a_filesystem_repository(self):
        client = FakeClient()
        snapshots.register_repository(client=client, location='/snapshots')
        _, body = client.snapshot.repositories[0]
        assert body['type'] == 'fs'
        assert body['settings']['location'] == '/snapshots'


class TestChoosingWhatToPackage:
    def test_one_country_only(self):
        found = snapshots.indexes_for(
            'pl', prefix='locations', client=FakeClient(ALIASES))
        assert found == ['locations-places-pl-20260101000000', 'locations-streets-pl-20260101000000']

    def test_everything_when_no_country_is_named(self):
        found = snapshots.indexes_for(
            None, prefix='locations', client=FakeClient(ALIASES))
        assert 'locations-streets-dk-20260101000000' in found
        assert len(found) == 3

    def test_it_packages_what_is_served_not_what_is_named(self):
        """
        Read from the aliases rather than recomputing names: a snapshot should
        hold what is being served, not what a convention says ought to exist.
        """
        client = FakeClient({'locations-streets': ['locations-streets-pl-19990101']})
        assert snapshots.indexes_for('pl', prefix='locations', client=client) == [
            'locations-streets-pl-19990101']

    def test_a_type_with_no_alias_is_skipped_rather_than_failing(self):
        client = FakeClient({'locations-streets': ['locations-streets-pl-20260101000000']})
        assert snapshots.indexes_for('pl', prefix='locations', client=client) == [
            'locations-streets-pl-20260101000000']

    def test_a_country_token_that_merely_starts_the_same_is_not_a_match(self):
        client = FakeClient({'locations-streets': ['locations-streets-plus-20260101000000']})
        assert snapshots.indexes_for('pl', prefix='locations', client=client) == []


class TestTheSnapshotItself:
    def test_it_polls_rather_than_holding_the_request_open(self):
        """
        `wait_for_completion` keeps one HTTP request open for the whole
        snapshot. At this size that outlives the client timeout, the client
        retries, and the retry is refused because a snapshot of that name is
        already running -- an error that reads as a naming conflict and is
        not one. Seen on the real cluster with a 4.3GB snapshot.
        """
        client = FakeClient()
        snapshots.create('pl-2026-09-24', ['locations-streets-pl-1'],
                         client=client, interval=0)
        _, _, params = client.snapshot.created[0]
        assert params['wait_for_completion'] == 'false'

    def test_it_still_waits_for_the_result(self):
        """Returning early would publish a snapshot that is not written yet."""
        client = FakeClient()
        client.snapshot.states = ['IN_PROGRESS', 'IN_PROGRESS', 'SUCCESS']
        state = snapshots.create('x', ['i'], client=client, interval=0)
        assert state == 'SUCCESS'
        assert client.snapshot.gets == 3

    def test_a_partial_snapshot_is_reported_not_swallowed(self):
        """
        OpenSearch does not treat PARTIAL as an error, so a snapshot missing
        shards would be published as though it were whole.
        """
        client = FakeClient()
        client.snapshot.states = ['PARTIAL']
        assert snapshots.create('x', ['i'], client=client, interval=0) == 'PARTIAL'

    def test_cluster_state_is_left_out(self):
        """It carries settings of the cluster that wrote it, not of the reader."""
        client = FakeClient()
        snapshots.create('x', ['i'], client=client)
        _, body, _ = client.snapshot.created[0]
        assert body['include_global_state'] is False


class TestRestoring:
    def test_aliases_are_not_taken_from_the_snapshot(self):
        """
        What the alias should cover depends on what else is already loaded,
        which the snapshot cannot know.
        """
        client = FakeClient()
        snapshots.restore('pl-2026-09-24', client=client)
        _, body, _ = client.snapshot.restored[0]
        assert body['include_aliases'] is False

    def test_nor_where_its_shards_may_go_its_blocks_or_its_replicas(self):
        # a foreign or crafted pack's would leave them unassigned, or unwritable, or yellow
        client = FakeClient()
        snapshots.restore('pl-2026-09-24', client=client)
        _, body, _ = client.snapshot.restored[0]
        ignored = body['ignore_index_settings'].split(',')
        assert {'index.routing.allocation.*', 'index.blocks.*'} <= set(ignored)
        assert body['index_settings'] == {'index.number_of_replicas': 0, 'index.auto_expand_replicas': 'false'}

    def test_it_does_not_hold_the_request_open_either(self):
        """A restore of this size outlives the timeout the same way."""
        client = FakeClient()
        snapshots.restore('x', client=client)
        _, _, params = client.snapshot.restored[0]
        assert params['wait_for_completion'] == 'false'

    def test_a_busy_cluster_is_given_time_to_take_it_on(self):
        """France's restore took longer than 30 s to be accepted, behind a disk writing out the pack."""
        client = FakeClient()
        snapshots.restore('x', client=client)
        _, _, params = client.snapshot.restored[0]
        assert params['request_timeout'] == snapshots.RESTORE_REQUEST_TIMEOUT >= 300

    def test_none_of_none_to_restore(self):
        # a body of no indices restores every name the snapshot holds
        client = FakeClient()
        with pytest.raises(ValueError, match='no index'):
            snapshots.restore('x', client=client, indices=[])
        assert client.snapshot.restored == []
        snapshots.restore('x', client=client, indices=['a'])
        assert client.snapshot.restored[0][1]['indices'] == 'a'

    def test_it_is_asked_once(self):
        client = FakeClient()
        snapshots.restore('x', client=client)
        assert client.snapshot.retried_on_timeout is False
        assert client.transport.retry_on_timeout is True

    def test_a_timeout_is_not_followed_by_a_refused_retry(self):
        """
        The retry of a restore already begun is refused as a clash -- "an open
        index with same name already exists" -- and that is what stopped FR.
        """
        opensearchpy = pytest.importorskip('opensearchpy')
        calls = []

        class TimingOut(opensearchpy.Urllib3HttpConnection):
            def perform_request(self, method, url, *args, **kwargs):
                calls.append((method, url, kwargs.get('timeout')))
                raise opensearchpy.ConnectionTimeout('TIMEOUT', 'timed out', None)

        client = opensearchpy.OpenSearch(
            hosts=['localhost:1'], connection_class=TimingOut,
            retry_on_timeout=True, max_retries=3)
        with pytest.raises(opensearchpy.ConnectionTimeout):
            snapshots.restore('fr-2026-10-31', client=client, repository='locations-fr')
        assert calls == [('POST', '/_snapshot/locations-fr/fr-2026-10-31/_restore',
                          snapshots.RESTORE_REQUEST_TIMEOUT)]
        assert client.transport.retry_on_timeout is True


class TestWaitingForTheRestore:
    """
    The restore call returns once the cluster accepts it; the shards come back
    afterwards, Germany's in about half an hour. Under an alias before then,
    an index fails every search through it -- the API answered 503 for that
    half hour.
    """

    def test_it_waits_until_every_primary_is_active(self):
        client = FakeClient(healths=[
            health('red', active=0, initializing=2, unassigned=4),
            health('red', active=4, initializing=2),
            health('green', active=6),
        ])
        assert snapshots.wait_for_restore(['i'], client=client, interval=0) == 'green'
        assert client.cluster.polls == 3

    def test_yellow_is_enough(self):
        """Every primary active is searchable; a single node never allocates replicas."""
        client = FakeClient(healths=[health('yellow', active=6, unassigned=6)])
        assert snapshots.wait_for_restore(['i'], client=client, interval=0) == 'yellow'

    def test_yellow_with_primaries_still_restoring_is_not_enough(self):
        """
        A primary being copied back from a snapshot counts as yellow, not red:
        Poland's pack read yellow with three of its six indexes initialising,
        and the API answered 503 from under the aliases.
        """
        client = FakeClient(healths=[
            health('yellow', active=0, initializing=1, primaries=(0, 1)),
            health('yellow', active=0, initializing=1, primaries=(0, 1)),
            health('green', active=1),
        ])
        assert snapshots.wait_for_restore(['i'], client=client, interval=0) == 'green'
        assert client.cluster.polls == 3

    def test_every_index_is_counted_not_the_total(self):
        """One index back and another not is not searchable through the aliases."""
        partly = health('yellow', active=1, initializing=1)
        partly['indices']['j'] = {'active_primary_shards': 0, 'number_of_shards': 1}
        done = health('green', active=2)
        done['indices']['j'] = {'active_primary_shards': 1, 'number_of_shards': 1}
        client = FakeClient(healths=[partly, done])
        snapshots.wait_for_restore(['i', 'j'], client=client, interval=0)
        assert client.cluster.polls == 2

    def test_shards_waiting_their_turn_are_not_a_stall(self):
        """Behind the limit on concurrent recoveries, the rest wait unassigned."""
        waiting = [health('red', active=n, initializing=2, unassigned=40 - n) for n in range(30)]
        client = FakeClient(healths=waiting + [health('green', active=42)])
        assert snapshots.wait_for_restore(['i'], client=client, interval=0, stall_polls=3) == 'green'

    def test_a_stall_stops_it_with_the_clusters_reason(self):
        """A disk past its watermark refuses the shards; waiting does not bring them."""
        client = FakeClient(healths=[health('red', active=2, unassigned=4)])
        with pytest.raises(RuntimeError, match='high watermark'):
            snapshots.wait_for_restore(['i'], client=client, interval=0, stall_polls=3)
        assert client.cluster.polls == 3

    def test_an_index_never_created_is_a_stall_too(self):
        """The cluster answers red with no shard at all, and would forever."""
        client = FakeClient(healths=[health('red', primaries=())])
        with pytest.raises(RuntimeError, match='stalled with 0 shard'):
            snapshots.wait_for_restore(['i'], client=client, interval=0, stall_polls=3)

    def test_progress_is_reported_with_the_bytes_copied(self):
        client = FakeClient(healths=[health('red', active=1, initializing=1), health('green', active=2)])
        client.indices.recovery = lambda index: {'i': {'shards': [
            {'index': {'size': {'recovered_in_bytes': 30, 'total_in_bytes': 100}}},
            {'index': {'size': {'recovered_in_bytes': 100, 'total_in_bytes': 100}}}]}}
        seen = []
        snapshots.wait_for_restore(['i'], client=client, interval=0,
                                   on_progress=lambda *a: seen.append(a))
        assert seen == [(1, 2, 130, 200), (2, 2, 130, 200)]


class TestPointingTheAliases:
    def test_a_restored_index_is_given_its_alias(self):
        """Without this the index is there and every query returns nothing."""
        client = FakeClient()
        snapshots.point_aliases(['locations-streets-pl-20260924'],
                                client=client, prefix='locations')
        assert client.indices.alias_actions == [
            {'add': {'index': 'locations-streets-pl-20260924',
                     'alias': 'locations-streets'}}
        ]

    def test_nothing_is_removed(self):
        """
        Adding rather than replacing is what lets Denmark join Poland instead
        of hiding it.
        """
        client = FakeClient(ALIASES)
        snapshots.point_aliases(['locations-streets-dk-20260924'],
                                client=client, prefix='locations')
        assert all('remove' not in action for action in client.indices.alias_actions)

    def test_each_type_finds_its_own_alias(self):
        client = FakeClient()
        snapshots.point_aliases(
            ['locations-streets-pl-1', 'locations-place-subareas-pl-1'],
            client=client, prefix='locations')
        assert {a['add']['alias'] for a in client.indices.alias_actions} == {
            'locations-streets', 'locations-place-subareas'}

    def test_the_longest_matching_type_wins(self):
        """
        `place-subareas` and `places` both begin the same way; matching the
        shorter one first would file a subarea under places.
        """
        assert snapshots._alias_for(
            'locations-place-subareas-pl-1', 'locations') == 'locations-place-subareas'

    def test_something_unrecognised_is_left_alone(self):
        client = FakeClient()
        snapshots.point_aliases(['some-other-index'], client=client, prefix='locations')
        assert client.indices.alias_actions == []


class TestEveryTypeCanBeRoundTripped:
    @pytest.mark.parametrize('name', sorted(INDEXES))
    def test_an_index_of_each_type_finds_its_alias(self, name):
        index = '{}-{}-pl-20260924'.format('locations', name)
        assert snapshots._alias_for(index, 'locations') == INDEXES[name].alias('locations')


class TestOneCountryPerRepository:
    """
    A filesystem repository keeps one manifest at its root naming every
    snapshot in it, so two countries in one repository are not two downloads:
    no subset of that directory restores either one on its own.
    """

    def test_each_country_gets_its_own_directory(self):
        assert snapshots.repository_for('pl') == ('locations-pl', '/snapshots/pl')
        assert snapshots.repository_for('dk') == ('locations-dk', '/snapshots/dk')

    def test_countries_do_not_share_a_directory(self):
        _, polish = snapshots.repository_for('pl')
        _, danish = snapshots.repository_for('dk')
        assert polish != danish

    def test_no_country_is_still_a_directory_of_its_own(self):
        """A single-country deployment snapshots everything; it still packs."""
        assert snapshots.repository_for(None) == ('locations-all', '/snapshots/all')

    def test_the_root_is_where_path_repo_points(self):
        name, location = snapshots.repository_for('pl', root='/var/snapshots/')
        assert location == '/var/snapshots/pl'
        assert name == 'locations-pl'


class TestTheLoadCommand:
    """
    Listing what a repository holds has to work before you know a name, and
    asking for nothing in particular has to say so rather than restore
    something arbitrary.
    """

    @staticmethod
    def _patch(monkeypatch, client):
        from django_osm_locations.management.commands import locations_import_snapshot as command

        monkeypatch.setattr(command, 'get_client', lambda: client)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: 'locations')
        return command

    def test_listing_needs_no_snapshot_name(self, monkeypatch):
        from django.core.management import call_command

        client = FakeClient()
        self._patch(monkeypatch, client)
        call_command('locations_import_snapshot', list_only=True)
        assert client.snapshot.gets == 0  # nothing registered, nothing to ask

    def test_listing_a_named_directory_registers_it_first(self, monkeypatch):
        """
        A consumer who has just unpacked a download has a directory, not a
        repository, and no API can find it for them.
        """
        from django.core.management import call_command

        client = FakeClient()
        self._patch(monkeypatch, client)
        call_command('locations_import_snapshot', '--list', '--in', 'pl')
        assert client.snapshot.repositories[0][0] == 'locations-pl'
        assert client.snapshot.repositories[0][1]['settings']['location'] == '/snapshots/pl'

    def test_restoring_without_a_name_says_which(self, monkeypatch):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        self._patch(monkeypatch, FakeClient())
        with pytest.raises(CommandError, match='Which snapshot'):
            call_command('locations_import_snapshot')

    def test_the_directory_comes_from_the_snapshot_name(self, monkeypatch):
        """`pl-2026-09-24` was published from `pl`, and says so."""
        from django.core.management import call_command

        client = FakeClient()
        self._patch(monkeypatch, client)
        call_command('locations_import_snapshot', 'pl-2026-09-24')
        assert client.snapshot.repositories[0][0] == 'locations-pl'
        assert client.snapshot.restored[0][0] == 'pl-2026-09-24'

    def test_an_unpacked_elsewhere_snapshot_can_say_where(self, monkeypatch):
        from django.core.management import call_command

        client = FakeClient()
        self._patch(monkeypatch, client)
        call_command('locations_import_snapshot', 'pl-2026-09-24', '--in', 'poland-old')
        assert client.snapshot.repositories[0][1]['settings']['location'] == (
            '/snapshots/poland-old')


class TestAPackUnpackedAgain:
    """
    Every state packed here loaded as "nothing to load": deleting the snapshot
    after packing left the cluster remembering an emptied repository, and the
    pack unpacked into the same directory was read through that memory.
    """

    @staticmethod
    def _patch(monkeypatch, client):
        from django_osm_locations.management.commands import locations_import_snapshot as command

        monkeypatch.setattr(command, 'get_client', lambda: client)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: 'locations')

    def test_the_cluster_forgets_the_directory_before_reading_it(self, monkeypatch):
        from django.core.management import call_command

        client = FakeClient()
        client.snapshot.create_repository('locations-pl', {'settings': {'location': '/snapshots/pl'}})
        self._patch(monkeypatch, client)
        call_command('locations_import_snapshot', 'pl-2026-09-24')
        assert client.snapshot.ops[-2:] == [('forget', 'locations-pl'), ('register', 'locations-pl')]

    def test_a_repository_never_registered_is_no_error(self, monkeypatch):
        from django.core.management import call_command

        client = FakeClient()
        self._patch(monkeypatch, client)
        call_command('locations_import_snapshot', 'pl-2026-09-24')
        assert client.snapshot.restored[0][0] == 'pl-2026-09-24'

    def test_a_directory_with_snapshot_files_and_none_listed_says_why(self, monkeypatch, tmp_path):
        """A newer, emptied index-N left beside the pack's is read first."""
        from io import StringIO

        from django.core.management import call_command

        (tmp_path / 'be').mkdir()
        (tmp_path / 'be' / 'snap-x.dat').write_bytes(b'')
        client = FakeClient()
        client.snapshot.get = lambda repository, snapshot: {'snapshots': []}
        self._patch(monkeypatch, client)
        out = StringIO()
        call_command('locations_import_snapshot', 'be', '--host-root', str(tmp_path), stdout=out)
        assert 'nothing to load' in out.getvalue()
        assert 'unpack the pack again' in out.getvalue()


class TestThePackageCommand:
    @staticmethod
    def _patch(monkeypatch, client):
        from django_osm_locations.management.commands import locations_export_snapshot as command

        monkeypatch.setattr(command, 'get_client', lambda: client)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: 'locations')
        # what was merged, and how many snapshots had been taken by then
        client.merged = []
        monkeypatch.setattr(command, 'merge', lambda indexes, client: client.merged.append(
            (indexes, len(client.snapshot.created))))
        return command

    def test_a_country_is_written_to_its_own_directory(self, monkeypatch):
        from django.core.management import call_command

        client = FakeClient(ALIASES)
        self._patch(monkeypatch, client)
        call_command('locations_export_snapshot', 'pl', '--name', 'pl-2026-09-24')

        assert client.snapshot.repositories[0][0] == 'locations-pl'
        assert client.snapshot.repositories[0][1]['settings']['location'] == '/snapshots/pl'
        name, body, _ = client.snapshot.created[0]
        assert name == 'pl-2026-09-24'
        assert body['indices'] == (
            'locations-places-pl-20260101000000,locations-streets-pl-20260101000000')

    def test_what_it_packages_is_merged_before_the_snapshot(self, monkeypatch):
        from django.core.management import call_command

        client = FakeClient(ALIASES)
        self._patch(monkeypatch, client)
        call_command('locations_export_snapshot', 'pl', '--name', 'pl-2026-09-24')
        assert client.merged == [
            (['locations-places-pl-20260101000000', 'locations-streets-pl-20260101000000'], 0)]

    def test_a_merge_that_fails_is_not_published(self, monkeypatch):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        client = FakeClient(ALIASES)
        command = self._patch(monkeypatch, client)

        def fails(indexes, client):
            raise RuntimeError('4 deleted documents are left after the merge')
        monkeypatch.setattr(command, 'merge', fails)
        with pytest.raises(CommandError, match='4 deleted documents'):
            call_command('locations_export_snapshot', 'pl')
        assert client.snapshot.created == []

    @pytest.mark.parametrize('args,aliases', [
        # a site of one country indexed whole, named for the country: the loader would refuse it
        (['--name', 'pl-2026-12-20'], {'locations-places': ['locations-places-20261220000000']}),
        # one country's, named for another
        (['pl', '--name', 'de-2026-12-20'], {'locations-places': ['locations-places-pl-20261220000000']}),
    ])
    def test_one_the_loader_would_refuse_is_refused_before_the_merge(self, monkeypatch, args, aliases):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        client = FakeClient(aliases)
        self._patch(monkeypatch, client)
        with pytest.raises(CommandError, match='would refuse it'):
            call_command('locations_export_snapshot', *args)
        assert client.merged == [] and client.snapshot.created == []

    @pytest.mark.parametrize('aliases,said', [
        # a group country built twice: the second retires none
        ({'locations-countries': ['locations-countries-us-20261220000000', 'locations-countries-us-20261230000000']},
         'Two indexes of a type and part'),
        # names no pack has: of no stamp new_index_suffix writes
        ({'locations-places': ['locations-places-pl-2026']}, 'not named as a pack'),
    ])
    def test_and_what_else_it_would_refuse(self, monkeypatch, aliases, said):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        client = FakeClient(aliases)
        self._patch(monkeypatch, client)
        with pytest.raises(CommandError, match=said):
            call_command('locations_export_snapshot')
        assert client.merged == [] and client.snapshot.created == []

    def test_but_one_of_a_name_of_its_own_is_packed(self, monkeypatch):
        from django.core.management import call_command

        client = FakeClient({'locations-places': ['locations-places-20261220000000']})
        self._patch(monkeypatch, client)
        call_command('locations_export_snapshot', '--name', 'poland-2026-12-20')
        assert client.snapshot.created

    def test_it_refuses_a_country_that_is_not_indexed(self, monkeypatch):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        self._patch(monkeypatch, FakeClient(ALIASES))
        with pytest.raises(CommandError, match='Nothing is aliased'):
            call_command('locations_export_snapshot', 'fr')

    def test_a_partial_snapshot_is_not_published_quietly(self, monkeypatch):
        """
        OpenSearch does not treat PARTIAL as an error, so a snapshot missing
        shards would go out looking whole.
        """
        from django.core.management import call_command
        from django.core.management.base import CommandError

        client = FakeClient(ALIASES)
        client.snapshot.states = ['PARTIAL']
        self._patch(monkeypatch, client)
        with pytest.raises(CommandError, match='PARTIAL'):
            call_command('locations_export_snapshot', 'pl')

    def test_a_build_that_never_said_it_was_done_is_no_pack(self, monkeypatch):
        """Loaded, it would be unfinished in every cluster: no rollback, and removable."""
        from django.core.management import call_command
        from django.core.management.base import CommandError

        client = FakeClient(ALIASES)
        broken = sorted({index for indexes in ALIASES.values() for index in indexes if '-pl-' in index})[0]
        client.indices.unfinished = {broken}
        self._patch(monkeypatch, client)
        with pytest.raises(CommandError, match='{} never said its build was done'.format(broken)):
            call_command('locations_export_snapshot', 'pl')
        assert client.snapshot.created == []

    def test_a_failed_snapshot_is_no_pack(self, monkeypatch):
        """
        Every shard failed -- the repository's disk full: OpenSearch will not
        restore it, and country-db.sh would pack it and drop the database.
        """
        from django.core.management import call_command
        from django.core.management.base import CommandError

        client = FakeClient(ALIASES)
        client.snapshot.states = ['FAILED']
        self._patch(monkeypatch, client)
        with pytest.raises(CommandError, match='came out FAILED: it cannot be restored'):
            call_command('locations_export_snapshot', 'pl')


class TestLoadingNeedsNoDatabase:
    """
    A consumer of the published packs runs OpenSearch and the API, and no
    PostgreSQL: the import side is the only one that needs it. Loading a pack
    must therefore never open a database connection.
    """

    def test_a_pack_loads_with_the_database_unreachable(self, monkeypatch):
        from io import StringIO
        from unittest import mock

        from django.core.management import call_command
        from django.db.backends.base.base import BaseDatabaseWrapper

        def refuse(*args, **kwargs):
            raise AssertionError('loading a pack opened a database connection')

        monkeypatch.setattr(BaseDatabaseWrapper, 'ensure_connection', refuse)

        from django_osm_locations.search.client import get_index_prefix

        prefix = get_index_prefix()
        client = FakeClient()
        indexes = ['{}-streets-pl-20261002000000'.format(prefix), '{}-addresses-pl-20261002000000'.format(prefix)]
        client.snapshot.get = lambda repository, snapshot: {'snapshots': [{
            'snapshot': snapshot, 'state': 'SUCCESS', 'indices': indexes,
            'shards': {'successful': 2, 'total': 2}}]}

        out = StringIO()
        with mock.patch(
                'django_osm_locations.management.commands.locations_import_snapshot.get_client',
                return_value=client), \
                mock.patch('django_osm_locations.search.snapshots.get_client', return_value=client):
            call_command('locations_import_snapshot', 'pl-2026-10-02', stdout=out)

        assert client.snapshot.restored, 'nothing was restored'
        assert {a['add']['alias'] for a in client.indices.alias_actions} == {
            '{}-streets'.format(prefix), '{}-addresses'.format(prefix)}


class TestTheLoadWaitsForTheShards:
    """
    Loading a newer pack of a country already served must not leave a gap:
    the old version answers until the new one can, and a restore that never
    gets there changes nothing that answers.
    """

    NEW = ['locations-places-pl-20261120000000', 'locations-streets-pl-20261120000000']
    OLDER = 'locations-streets-pl-20261017000000'

    def _load(self, monkeypatch, client):
        from io import StringIO

        from django.core.management import call_command
        from django_osm_locations.management.commands import locations_import_snapshot as command

        monkeypatch.setattr(command, 'get_client', lambda: client)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: 'locations')
        monkeypatch.setattr('time.sleep', lambda seconds: None)
        new = self.NEW
        client.snapshot.get = lambda repository, snapshot: {'snapshots': [{
            'snapshot': snapshot, 'state': 'SUCCESS', 'indices': new,
            'shards': {'successful': 2, 'total': 2}}]}
        out = StringIO()
        call_command('locations_import_snapshot', 'pl-2026-11-20', stdout=out)
        return out.getvalue()

    def test_nothing_is_aliased_or_retired_before_the_shards_are_back(self, monkeypatch):
        client = FakeClient(aliases={'locations-streets': [self.OLDER]}, healths=[
            health('red', initializing=2), health('red', active=1, initializing=1),
            health('green', active=2)])
        client.cluster.log = client.indices.log = log = []
        out = self._load(monkeypatch, client)
        assert log == ['health', 'health', 'health', 'alias', 'alias', 'delete']
        assert client.indices.deleted == [self.OLDER]
        assert 'of 2 shard(s) active' in out

    def test_a_restore_that_stalls_changes_nothing_that_answers(self, monkeypatch):
        from django.core.management.base import CommandError

        client = FakeClient(aliases={'locations-streets': [self.OLDER]},
                            healths=[health('red', active=1, unassigned=1)])
        with pytest.raises(CommandError, match='still answers.*high watermark'):
            self._load(monkeypatch, client)
        assert client.indices.alias_actions == []
        assert client.indices.deleted == []


class TestADirectoryPerStateToo:
    def test_the_directory_is_everything_before_the_date(self):
        from django_osm_locations.management.commands.locations_import_snapshot import Command

        assert Command.directory_for({'snapshot': 'us-ca-2026-10-18'}) == 'us-ca'
        assert Command.directory_for({'snapshot': 'pl-2026-10-02'}) == 'pl'


class AliasClient:
    """Just enough of a cluster for aliases: which index is under which, and deletes."""

    def __init__(self, aliases):
        self.aliases = {a: set(i) for a, i in aliases.items()}
        self.deleted = []
        client = self

        class Indices:
            def exists_alias(self, name):
                return name in client.aliases

            def get_alias(self, name):
                return {i: {} for i in client.aliases.get(name, ())}

            def update_aliases(self, body):
                for action in body['actions']:
                    if 'remove' in action:
                        client.aliases[action['remove']['alias']].discard(action['remove']['index'])

            def delete(self, index):
                client.deleted.append(index)

        self.indices = Indices()


class TestANewerVersionReplacesTheOlder:
    """Two versions of one part under an alias would answer every search twice."""

    def test_the_older_one_leaves_and_is_deleted(self):
        from django_osm_locations.search.snapshots import retire_older

        client = AliasClient({'locations-streets': {
            'locations-streets-us-ca-20261001000000', 'locations-streets-us-ca-20261018000000'}})
        retired = retire_older(['locations-streets-us-ca-20261018000000'], client=client,
                               prefix='locations')
        assert retired == ['locations-streets-us-ca-20261001000000']
        assert client.aliases['locations-streets'] == {'locations-streets-us-ca-20261018000000'}

    def test_another_state_and_a_country_are_left_alone(self):
        from django_osm_locations.search.snapshots import retire_older

        kept = {'locations-streets-us-tx-20261001000000', 'locations-streets-pl-20261001000000',
                'locations-streets-us-20261001000000'}
        client = AliasClient({'locations-streets': kept | {'locations-streets-us-ca-20261018000000'}})
        assert retire_older(['locations-streets-us-ca-20261018000000'], client=client,
                            prefix='locations') == []
        assert client.deleted == []

    def test_the_country_document_does_not_take_the_states(self):
        """us is a token of its own: its newer version replaces only us."""
        from django_osm_locations.search.snapshots import retire_older

        client = AliasClient({'locations-countries': {
            'locations-countries-us-20261001000000', 'locations-countries-us-ca-20261001000000'}})
        retired = retire_older(['locations-countries-us-20261018000000'], client=client,
                               prefix='locations')
        assert retired == ['locations-countries-us-20261001000000']


class TestWhatAnUndatedNameLoads:
    def test_a_country_is_its_own_directory(self, tmp_path):
        from django_osm_locations.management.commands.locations_import_snapshot import Command

        for name in ('pl', 'us', 'us-ca', 'us-tx', 'usx'):
            (tmp_path / name).mkdir()
        assert Command.group_directories('pl', str(tmp_path)) == ['pl']
        assert Command.group_directories('us', str(tmp_path)) == ['us', 'us-ca', 'us-tx']


class MergeIndices:
    """A cluster whose retention leases lag ``behind`` look-ups before they catch up."""

    def __init__(self, behind=0, shards=None, deleted=0):
        self.behind = behind
        self.shards = shards or {'total': 2, 'successful': 2, 'failed': 0}
        self.deleted = deleted
        self.calls = []

    def stats(self, index, metric=None, params=None):
        if metric == 'docs':
            self.calls.append('docs')
            return {'_all': {'primaries': {'docs': {'count': 3, 'deleted': self.deleted}}}}
        self.calls.append('leases')
        retaining = 2 if self.behind > 0 else 3
        self.behind -= 1
        return {'indices': {index: {'shards': {'0': [{
            'seq_no': {'max_seq_no': 2},
            'retention_leases': {'leases': [{'retaining_seq_no': retaining}]}}]}}}}

    def forcemerge(self, index, params):
        self.calls.append(('forcemerge', index, params))
        #: whether the client would have asked again on a timeout
        self.retried_on_timeout = self.transport.retry_on_timeout
        return {'task': 'node:1'}

    def refresh(self, index):
        self.calls.append('refresh')


class MergeTasks:
    def __init__(self, indices, polls=1, lost=False):
        self.indices, self.polls, self.gets, self.lost = indices, polls, 0, lost

    def get(self, task_id):
        from opensearchpy.exceptions import NotFoundError

        self.gets += 1
        if self.lost:
            raise NotFoundError(404, 'resource_not_found_exception', 'task [node:1] isn\'t running')
        if self.gets < self.polls:
            return {'completed': False}
        return {'completed': True, 'response': {'_shards': self.indices.shards}}


class MergeClient:
    def __init__(self, polls=1, lost=False, **kwargs):
        self.transport = FakeTransport()
        self.indices = MergeIndices(**kwargs)
        self.indices.transport = self.transport
        self.tasks = MergeTasks(self.indices, polls, lost)


class TestMergingBeforeTheSnapshot:
    """
    No document written again may linger, deleted, in the term statistics a
    published index is scored by: Croatia's addresses kept 98,663 after their
    repairs, and "Ulica 5 Karlovac" fell from first to fourth.
    """

    def test_it_waits_for_the_leases_first(self):
        """A merge keeps what a lease still covers, and a lease lags the last write by ~30 s."""
        client = MergeClient(behind=2)
        snapshots.merge(['i'], client=client, interval=0)
        assert client.indices.calls[:4] == ['leases', 'leases', 'leases',
                                            ('forcemerge', 'i', {'max_num_segments': 1,
                                                                 'wait_for_completion': 'false'})]

    def test_it_merges_as_a_task_and_polls_it(self):
        """A country's addresses take longer to merge than the client waits for an answer."""
        client = MergeClient(polls=3)
        snapshots.merge(['a', 'b'], client=client, interval=0)
        assert client.tasks.gets == 3
        assert ('forcemerge', 'a,b', {'max_num_segments': 1, 'wait_for_completion': 'false'}) \
            in client.indices.calls

    def test_leases_that_do_not_catch_up_stop_it_before_any_merge(self):
        """Merged then, a country's addresses would take hours to keep what this is for."""
        client = MergeClient(behind=10 ** 6)
        with pytest.raises(RuntimeError, match='retention leases'):
            snapshots.merge(['i'], client=client, interval=0, lease_timeout=0)
        assert not any(isinstance(call, tuple) for call in client.indices.calls)

    def test_the_merge_is_asked_for_once(self):
        """A retry after a timeout would start a second merge beside the first."""
        client = MergeClient()
        snapshots.merge(['i'], client=client, interval=0)
        assert client.indices.retried_on_timeout is False
        assert client.transport.retry_on_timeout is True

    def test_a_copy_with_no_lease_holds_nothing_back(self):
        """filter_path leaves out retention_leases when a copy has none."""
        client = MergeClient()
        client.indices.stats = lambda index, metric=None, params=None: (
            {'_all': {'primaries': {'docs': {'count': 3, 'deleted': 0}}}} if metric == 'docs'
            else {'indices': {index: {'shards': {'0': [{'seq_no': {'max_seq_no': 2}}]}}}})
        snapshots.merge(['i'], client=client, interval=0, lease_timeout=0)
        assert any(isinstance(call, tuple) for call in client.indices.calls)

    def test_a_task_the_cluster_forgot_stops_it_as_an_error(self):
        """Restarted under the merge, the cluster no longer knows the task."""
        client = MergeClient(lost=True)
        with pytest.raises(RuntimeError, match='followed to its end'):
            snapshots.merge(['i'], client=client, interval=0)

    def test_a_shard_that_failed_to_merge_stops_it(self):
        """OpenSearch reports it inside an answer that is a success."""
        client = MergeClient(shards={'total': 2, 'successful': 1, 'failed': 1})
        with pytest.raises(RuntimeError, match='every shard'):
            snapshots.merge(['i'], client=client, interval=0)

    def test_no_shard_at_all_stops_it(self):
        client = MergeClient(shards={'total': 0, 'successful': 0, 'failed': 0})
        with pytest.raises(RuntimeError, match='every shard'):
            snapshots.merge(['i'], client=client, interval=0)

    def test_a_deleted_document_left_stops_it(self):
        client = MergeClient(deleted=4)
        with pytest.raises(RuntimeError, match='4 deleted documents'):
            snapshots.merge(['i'], client=client, interval=0)
        assert client.indices.calls[-2:] == ['refresh', 'docs']


class TestWhatBuiltThePack:
    """
    A pack used to say only how old its data was: which version built it,
    and which can load it, lived in the release notes beside the download.
    Now the snapshot carries both, and the loader checks the second.
    """

    def test_the_export_stores_it_in_the_snapshot(self, monkeypatch):
        from django.core.management import call_command

        from django_osm_locations import PACKS_LOAD_WITH, __version__

        client = FakeClient(ALIASES)
        TestThePackageCommand._patch(monkeypatch, client)
        call_command('locations_export_snapshot', 'pl', '--name', 'pl-2026-09-24')
        _, body, _ = client.snapshot.created[0]
        assert body['metadata']['package'] == 'django-osm-locations'
        assert body['metadata']['version'] == __version__
        assert body['metadata']['loads_with'] == PACKS_LOAD_WITH
        # and the registers its houses come from: of these, none
        assert body['metadata']['registries'] == {}

    def test_a_snapshot_without_metadata_asks_for_none(self):
        client = FakeClient()
        snapshots.create('x', ['i'], client=client, interval=0)
        _, body, _ = client.snapshot.created[0]
        assert 'metadata' not in body

    def test_the_commit_is_named_when_there_is_one(self, monkeypatch):
        import subprocess

        answers = iter(['0123456789abcdef0123456789abcdef01234567\n', ' M src/x.py\n'])
        monkeypatch.setattr(subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(
            a, 0, stdout=next(answers), stderr=''))
        assert snapshots._source_commit() == {
            'commit': '0123456789abcdef0123456789abcdef01234567', 'modified': True}

    def test_outside_a_checkout_there_is_no_commit(self, monkeypatch):
        import subprocess

        def no_git(*args, **kwargs):
            raise subprocess.CalledProcessError(128, 'git')

        monkeypatch.setattr(subprocess, 'run', no_git)
        assert snapshots._source_commit() == {}

    def test_versions_compare_as_numbers(self):
        assert snapshots.version_tuple('0.2.10') > snapshots.version_tuple('0.2.9')
        assert snapshots.version_tuple('0.3.0.dev1') == (0, 3, 0)
        assert snapshots.version_tuple(None) == ()

    def test_a_pack_from_before_says_so(self):
        assert 'made before' in snapshots.describe({})
        assert snapshots.describe({'version': '0.2.4', 'commit': 'abcdef0123', 'loads_with': '0.2.0'}) == (
            'built with django-osm-locations 0.2.4 (abcdef0), loads with 0.2.0 or later')


class TestTheLoaderChecksTheVersion:
    NEW = ['locations-places-pl-20261120000000']

    def _load(self, monkeypatch, metadata, *args):
        from io import StringIO

        from django.core.management import call_command
        from django_osm_locations.management.commands import locations_import_snapshot as command

        client = FakeClient()
        monkeypatch.setattr(command, 'get_client', lambda: client)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: 'locations')
        new = self.NEW
        client.snapshot.get = lambda repository, snapshot: {'snapshots': [{
            'snapshot': snapshot, 'state': 'SUCCESS', 'indices': new, 'metadata': metadata,
            'shards': {'successful': 1, 'total': 1}}]}
        out = StringIO()
        call_command('locations_import_snapshot', 'pl-2026-11-20', *args, stdout=out)
        return client, out.getvalue()

    def test_it_says_what_built_the_pack(self, monkeypatch):
        client, out = self._load(monkeypatch, {'version': '0.2.4', 'loads_with': '0.2.0'})
        assert 'pl-2026-11-20: built with django-osm-locations 0.2.4, loads with 0.2.0 or later' in out
        assert client.snapshot.restored

    def test_a_pack_that_needs_a_newer_reader_is_refused(self, monkeypatch):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match='needs django-osm-locations 9.0.0 or later'):
            self._load(monkeypatch, {'version': '9.1.0', 'loads_with': '9.0.0'})

    def test_it_can_be_loaded_regardless(self, monkeypatch):
        client, out = self._load(monkeypatch, {'version': '9.1.0', 'loads_with': '9.0.0'},
                                 '--ignore-version')
        assert '--ignore-version' in out
        assert client.snapshot.restored

    def test_a_pack_from_before_loads_as_it_always_did(self, monkeypatch):
        client, out = self._load(monkeypatch, None)
        assert 'made before packs said what built them' in out
        assert client.snapshot.restored


class TestASiteOfItsOwnPrefix:
    """
    A pack is written under ``locations``; a second site sharing the cluster
    reads only the aliases of its own prefix, so the pack is restored under
    that one, and every name after the restore is the name it came back as.
    """

    PACKED = ['locations-place-subareas-de-20261214000000', 'locations-places-de-20261214000000',
              'locations-streets-de-20261214000000']
    LOADED = ['locations-de-place-subareas-de-20261214000000',
              'locations-de-places-de-20261214000000', 'locations-de-streets-de-20261214000000']
    POLAND = {'locations-streets': ['locations-streets-pl-20261217000000'],
              'locations-places': ['locations-places-pl-20261217000000']}

    def test_the_prefix_a_pack_was_written_under(self):
        assert snapshots.packed_under(self.PACKED) == 'locations'
        assert snapshots.packed_under(self.LOADED) == 'locations-de'
        assert snapshots.packed_under(['locations-countries-us-1', 'locations-country-subareas-us-1']) \
            == 'locations'

    def test_names_that_say_nothing_or_disagree_give_none(self):
        assert snapshots.packed_under(['i']) is None

    def test_a_prefix_holding_a_types_name_is_the_whole_of_it(self):
        assert snapshots.packed_under(['myapp-places-places-pl-20261120000000',
                                       'myapp-places-streets-pl-20261120000000']) == 'myapp-places'
        assert snapshots.packed_under(['dev-streets-countries-pl-20261120000000']) == 'dev-streets'
        assert snapshots.packed_under(['a-places-pl-1', 'b-places-pl-1']) is None
        # of two sites, one prefix beginning the other's: the other's are, under it, of a
        # type no version has (de-places), so the pack is refused -- left out with --ignore-version,
        # as a newer type ending in a known one's name is (postal-addresses)
        assert snapshots.packed_under(self.PACKED + self.LOADED) == 'locations'
        assert snapshots.not_a_packs(self.PACKED + self.LOADED, 'locations') == self.LOADED

    def test_under_its_own_prefix_nothing_is_renamed(self):
        assert snapshots.renamed(self.PACKED, 'locations', 'locations') == (self.PACKED, None)

    def test_under_another_the_restore_is_told_the_new_names(self):
        names, rename = snapshots.renamed(self.PACKED, 'locations', 'locations-de')
        assert names == self.LOADED
        assert rename == {'rename_pattern': '^locations-(.+)$',
                          'rename_replacement': 'locations-de-$1'}

    def _load(self, monkeypatch, client, prefix='locations-de'):
        from io import StringIO

        from django.core.management import call_command
        from django_osm_locations.management.commands import locations_import_snapshot as command

        monkeypatch.setattr(command, 'get_client', lambda: client)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: prefix)
        packed = self.PACKED
        client.snapshot.get = lambda repository, snapshot: {'snapshots': [{
            'snapshot': snapshot, 'state': 'SUCCESS', 'indices': packed,
            'shards': {'successful': len(packed), 'total': len(packed)}}]}
        out = StringIO()
        call_command('locations_import_snapshot', self.NAME, stdout=out)
        return out.getvalue()

    NAME = 'de-2026-12-14'

    def test_the_pack_joins_only_its_own_sites_aliases(self, monkeypatch):
        client = FakeClient(aliases=self.POLAND)
        out = self._load(monkeypatch, client)
        _, body, _ = client.snapshot.restored[0]
        assert body['rename_pattern'] == '^locations-(.+)$'
        assert body['rename_replacement'] == 'locations-de-$1'
        assert client.indices.alias_actions == [
            {'add': {'index': index, 'alias': alias}} for index, alias in zip(
                self.LOADED, ['locations-de-place-subareas', 'locations-de-places',
                              'locations-de-streets'])]
        assert client.indices.deleted == []
        assert 'restored under locations-de-, not locations- as packed' in out

    def test_the_default_prefix_restores_it_as_packed(self, monkeypatch):
        client = FakeClient()
        self._load(monkeypatch, client, prefix='locations')
        _, body, _ = client.snapshot.restored[0]
        assert 'rename_pattern' not in body
        assert {a['add']['index'] for a in client.indices.alias_actions} == set(self.PACKED)

    def test_already_loaded_is_asked_of_the_new_names(self, monkeypatch):
        aliases = {'locations-de-place-subareas': [self.LOADED[0]], 'locations-de-places': [self.LOADED[1]],
                   'locations-de-streets': [self.LOADED[2]]}
        client = FakeClient(aliases=aliases, existing=self.LOADED)
        out = self._load(monkeypatch, client)
        assert 'de-2026-12-14: already loaded' in out
        assert client.snapshot.restored == []
        assert client.indices.alias_actions == []

    def test_restored_but_out_of_search_says_so(self, monkeypatch):
        # a rebuild of everything took the pack's indexes off the aliases and
        # left them in the cluster: "already loaded" was all it said
        from django.core.management.base import CommandError

        client = FakeClient(aliases={'locations-de-places': [self.LOADED[1]]}, existing=self.LOADED)
        with pytest.raises(CommandError) as stopped:
            self._load(monkeypatch, client)
        message = str(stopped.value)
        assert 'under no alias, so not searched: {}, {}'.format(self.LOADED[0], self.LOADED[2]) in message
        # all of it: one left behind stops the next load as partly loaded
        assert 'DELETE /{}'.format(','.join(self.LOADED)) in message
        # nothing about what answers now: nothing else is under those aliases
        assert 'replaces what answers' not in message and 'beside an index' not in message
        # nothing put back: what answers instead was chosen
        assert client.snapshot.restored == []
        assert client.indices.alias_actions == []
        assert client.indices.deleted == []

    def test_a_clash_is_found_among_the_new_names(self, monkeypatch):
        from django.core.management.base import CommandError

        client = FakeClient(existing=self.LOADED[:1] + self.PACKED)
        with pytest.raises(CommandError, match='Partly loaded: locations-de-place-subareas'):
            self._load(monkeypatch, client)
        assert client.snapshot.restored == []


class TestWhatLoadingAgainDoes:
    """The stop for a pack off its aliases says what loading it again would do to what answers now."""

    LOADED, PACKED = TestASiteOfItsOwnPrefix.LOADED, TestASiteOfItsOwnPrefix.PACKED
    NAME = TestASiteOfItsOwnPrefix.NAME
    _load = TestASiteOfItsOwnPrefix._load

    def stop(self, monkeypatch, aliases):
        from django.core.management.base import CommandError

        client = FakeClient(aliases=aliases, existing=self.LOADED + sorted(
            {index for served in aliases.values() for index in served}))
        with pytest.raises(CommandError) as stopped:
            self._load(monkeypatch, client)
        return str(stopped.value)

    def test_a_newer_build_of_it_is_replaced_and_deleted(self, monkeypatch):
        newer = 'locations-de-places-de-20261222000000'
        message = self.stop(monkeypatch, {'locations-de-places': [newer]})
        assert 'replaces what answers for it now, which is then deleted: {}'.format(newer) in message

    def test_an_index_of_everything_answers_twice(self, monkeypatch):
        everything = 'locations-de-places-20261224000000'
        message = self.stop(monkeypatch, {'locations-de-places': [everything]})
        assert 'beside an index of everything, which holds its country too, so twice: {}'.format(
            everything) in message


class TestAnIndexOfEverythingLoadedAgain:
    """A pack with no country in its names retires nothing when loaded, and holds every country."""

    def test_it_says_it_would_answer_beside_what_answers(self, monkeypatch):
        from django.core.management.base import CommandError

        pack = ['locations-places-20261201000000']
        now = ['locations-places-20261224000000', 'locations-places-pl-20261217000000']
        client = FakeClient(aliases={'locations-places': now}, existing=pack + now)
        with pytest.raises(CommandError) as stopped:
            self._load(monkeypatch, client, prefix='locations')
        message = str(stopped.value)
        assert 'replaces what answers' not in message
        assert 'replacing none of it, so what both hold twice: {}'.format(', '.join(now)) in message

    PACKED = ['locations-places-20261201000000']
    NAME = 'all-2026-12-01'
    _load = TestASiteOfItsOwnPrefix._load


class TestAGroupWithAPartOutOfSearch:
    """One state loaded and out of search does not keep the next from loading."""

    def test_the_rest_are_loaded_and_it_is_said_at_the_end(self, monkeypatch):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from django_osm_locations.management.commands import locations_import_snapshot as command

        loaded = []

        def load(self, client, prefix, directory, name, options):
            if directory == 'us-al':
                raise command.Command.NotSearched('us-al-2026-10-18 is in the cluster, but under no alias')
            loaded.append(directory)

        monkeypatch.setattr(command, 'get_client', lambda: None)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: 'locations')
        monkeypatch.setattr(command.Command, '_load', load)
        monkeypatch.setattr(command.Command, 'group_directories',
                            staticmethod(lambda group, host_root: ['us-al', 'us-wy']))
        with pytest.raises(CommandError, match='us-al-2026-10-18 is in the cluster, but under no alias'):
            call_command('locations_import_snapshot', '--group', 'us')
        assert loaded == ['us-wy']


class TestALoadedPackIsAPack:
    """
    A restore makes an index of every name a snapshot holds: a pack's alone
    is loaded, of a snapshot taken whole, by a reader that knows it can.
    """

    def _load(self, monkeypatch, indices, state='SUCCESS', metadata=None, *args, client=None, prefix='locations',
              name='pl-2026-11-20'):
        from io import StringIO

        from django.core.management import call_command
        from django_osm_locations.management.commands import locations_import_snapshot as command

        client = client or FakeClient()
        monkeypatch.setattr(command, 'get_client', lambda: client)
        monkeypatch.setattr(command, 'get_index_prefix', lambda: prefix)
        client.snapshot.get = lambda repository, snapshot: {'snapshots': [{
            'snapshot': snapshot, 'state': state, 'indices': indices, 'metadata': metadata,
            'shards': {'successful': 1, 'total': 1}}]}
        out = StringIO()
        call_command('locations_import_snapshot', name, *args, stdout=out)
        return client, out.getvalue()

    @pytest.mark.parametrize('indices', [
        ['locations-places-pl-20261120000000', 'evil'],
        ['other-application-index'],
        ['locations-places-pl-20261120000000', 'locations-gardens-pl-20261120000000'],
        ['locations-places-pl-20261120000000', 'locations-places-pl-20261120000000x'],
        # a stamp retire_older would never read, so nothing newer replaced it
        ['locations-places-pl-1'],
        ['locations-places-pl-202611200000001'],
        # another site's, of a prefix holding a type's name, under this one's
        ['myapp-places-places-pl-29991231235959', 'myapp-streets-pl-20261120000000'],
        # a token no country's or state's: it would not be replaced, nor cleaned up
        ['locations-places-pl-x1-20261120000000'],
        ['P-places-us-places-29991231235959', 'P-streets-pl-20261120000000'],
        # a stamp that is no time, or one to come: the cleanup would keep it as the newest
        ['locations-places-pl-20261399000000'],
        ['locations-places-pl-29991231235959'],
        # a prefix no index can have, a terminal's escapes in it
        ['\x1b[2K\x1b[1Aall good-places-pl-20261120000000'],
        ['Locations-places-pl-20261120000000'],
        # what $ and \\d would let by
        ['locations-places-pl-20261120000000\n'],
        ['locations-places-pl-\u0662\u0660\u0662\u0666\u0661\u0661\u0662\u0660\u0660\u0660\u0660\u0660\u0660\u0660'],
    ])
    def test_one_holding_other_indexes_is_refused_before_anything_is_restored(self, monkeypatch, indices):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='no pack of this version has'):
            self._load(monkeypatch, indices, client=client)
        assert client.snapshot.restored == []

    @pytest.mark.parametrize('name,indices', [
        ('pl-2026-11-20', ['locations-places-pl-20261120000000', 'locations-place-subareas-pl-20261120000000']),
        ('us-ca-2026-11-20', ['locations-streets-us-ca-20261120000000']),
        ('all-2026-11-20', ['locations-places-20261120000000']),
        # a name of the operator's own (--name) says no part
        ('poland-before-the-fix', ['locations-places-pl-20261120000000']),
        ('poland-2026-12-22', ['locations-places-pl-20261120000000']),
        # all of a cluster with countries built a country at a time, and the
        # United States with their states
        ('all-2026-12-30', ['locations-places-pl-20261120000000', 'locations-places-de-20261120000000',
                            'locations-places-20261120000000']),
        ('us-2026-12-30', ['locations-countries-us-20261120000000', 'locations-places-us-ca-20261120000000']),
        # a name of the operator's own that only looks like a token: no importer's
        ('eu-2026-12-20', ['locations-places-pl-20261220000000', 'locations-places-de-20261220000000']),
    ])
    def test_a_packs_own_are_loaded(self, monkeypatch, name, indices):
        client, out = self._load(monkeypatch, indices, name=name)
        assert client.snapshot.restored

    @pytest.mark.parametrize('name,indices', [
        # a de pack of Poland's indexes would replace Poland as it loads
        ('de-2026-12-20', ['locations-places-pl-20261220000000']),
        ('pl-2026-12-20', ['locations-places-pl-20261220000000', 'locations-streets-de-20261220000000']),
        ('us-ca-2026-12-20', ['locations-places-us-tx-20261220000000']),
        # an index of everything: the next pl pack would not replace it (retire_older
        # matches a token), and both would answer
        ('pl-2026-12-20', ['locations-places-20261220000000']),
        ('us-ca-2026-12-20', ['locations-places-us-20261220000000']),
    ])
    def test_one_of_other_parts_than_its_name_says_is_refused(self, monkeypatch, name, indices):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='replaces nothing it is not'):
            self._load(monkeypatch, indices, name=name, client=client)
        assert client.snapshot.restored == []

    @pytest.mark.parametrize('directory,name,indices', [
        # the snapshot's name is the pack's own: its directory says the part too
        ('de', 'all-2026-12-20', ['locations-places-pl-20261220000000']),
        ('us-ca', 'us-2026-12-20', ['locations-places-us-tx-20261220000000']),
        ('local/snapshots/de', 'europe-2026-12-20', ['locations-places-pl-20261220000000']),
    ])
    def test_nor_one_of_other_parts_than_its_directory_says(self, monkeypatch, directory, name, indices):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='replaces nothing it is not'):
            self._load(monkeypatch, indices, 'SUCCESS', None, '--in', directory, name=name, client=client)
        assert client.snapshot.restored == []

    @pytest.mark.parametrize('name,indices', [
        # a part's pack holds its own states alone: the next pl pack would not replace pl-xx
        ('pl-2026-12-20', ['locations-places-pl-20261220000000', 'locations-places-pl-xx-20261220000000']),
        ('us-2026-12-20', ['locations-places-us-zz-20261220000000']),
    ])
    def test_a_parts_pack_of_a_state_no_importer_makes_is_refused(self, monkeypatch, name, indices):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='replaces nothing it is not'):
            self._load(monkeypatch, indices, name=name, client=client)
        assert client.snapshot.restored == []

    @pytest.mark.parametrize('name', ['qz-2026-12-20', 'all-2026-12-20'])
    def test_a_newer_versions_country_is_said_and_loaded(self, monkeypatch, name):
        # its loads_with says this version reads it; the next pack of it replaces it as any
        assert 'qz' not in snapshots.PACK_TOKENS
        client, out = self._load(monkeypatch, ['locations-places-qz-20261220000000'], name=name)
        assert client.snapshot.restored
        assert 'holds indexes of qz, which no importer of' in out

    def test_the_tokens_packs_have_are_the_importers(self):
        from django_osm_locations.management.commands.importers import registry

        made = {importer.index_token_for() for importer in registry().values()}
        groups = {importer.iso2.lower() for importer in registry().values() if importer.group}
        assert snapshots.PACK_TOKENS == made | groups

    def test_loading_imports_no_importer(self, monkeypatch):
        # loading needs OpenSearch alone: not what importing does (a time zone's data, osmium)
        from django_osm_locations.management.commands import importers

        def imported(*args, **kwargs):
            raise AssertionError('the importers were asked')

        monkeypatch.setattr(importers, 'registry', imported)
        monkeypatch.setattr(importers, 'get_importer', imported)
        client, _ = self._load(monkeypatch, ['locations-places-pl-20261220000000'], name='pl-2026-12-20')
        assert client.snapshot.restored

    NEWER_TYPE = ['locations-places-pl-20261220000000', 'locations-postcodes-pl-20261220000000']

    def test_one_of_a_newer_versions_type_is_refused_saying_how_to_load_it(self, monkeypatch):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='left out with --ignore-version'):
            self._load(monkeypatch, self.NEWER_TYPE, name='pl-2026-12-20', client=client)
        assert client.snapshot.restored == []

    def test_which_leaves_those_out(self, monkeypatch):
        # what this version does not search, as before packs were checked; the rest is loaded
        client, out = self._load(monkeypatch, self.NEWER_TYPE, 'SUCCESS', {'loads_with': '9.0.0'},
                                 '--ignore-version', name='pl-2026-12-20')
        _, body, _ = client.snapshot.restored[0]
        assert body['indices'] == 'locations-places-pl-20261220000000'
        assert 'leaves out locations-postcodes-pl-20261220000000: of a type' in out

    @pytest.mark.parametrize('indices,loaded', [
        # a newer type ending in a known one's name: locations-postal could be a prefix
        (['locations-places-pl-20261220000000', 'locations-postal-addresses-pl-20261220000000'],
         'locations-places-pl-20261220000000'),
        # a site's prefix holding a type's name, beside a newer type
        (['myapp-places-places-pl-20261220000000', 'myapp-places-postcodes-pl-20261220000000'],
         'myapp-places-places-pl-20261220000000'),
    ])
    def test_whatever_the_newer_types_are_named(self, monkeypatch, indices, loaded):
        client, out = self._load(monkeypatch, indices, 'SUCCESS', None, '--ignore-version',
                                 name='pl-2026-12-20', prefix='locations')
        _, body, _ = client.snapshot.restored[0]
        assert body['indices'] == loaded

    def test_a_pack_of_ones_own_loads_whatever_part_it_says(self, monkeypatch):
        client, _ = self._load(monkeypatch, ['locations-places-20261220000000'], 'SUCCESS', None,
                               '--any-part', name='pl-2026-12-20')
        assert client.snapshot.restored

    def test_a_newer_type_named_as_a_known_one_after_another(self, monkeypatch):
        # places-streets: of locations-places it would be streets, and replace Poland's. Of
        # locations, places and a newer type; of locations-places, a stray and streets: no telling
        from django.core.management.base import CommandError

        indices = ['locations-places-pl-20261220000000', 'locations-places-streets-pl-20261220000000']
        assert snapshots.packed_under(indices) is None
        client = FakeClient()
        with pytest.raises(CommandError, match='no pack of this version has'):
            self._load(monkeypatch, indices, 'SUCCESS', None, '--ignore-version', name='pl-2026-12-20',
                       client=client)
        assert client.snapshot.restored == []

    @pytest.mark.parametrize('ahead,loaded', [(timedelta(minutes=30), True), (timedelta(hours=2), False)])
    def test_a_stamp_ahead_of_the_clock_by_a_little_alone(self, monkeypatch, ahead, loaded):
        from django.core.management.base import CommandError

        stamp = (datetime.now(timezone.utc) + ahead).strftime('%Y%m%d%H%M%S')
        client = FakeClient()
        if loaded:
            self._load(monkeypatch, ['locations-places-pl-' + stamp], client=client, name='pl-2026-12-20')
        else:
            with pytest.raises(CommandError, match='no pack of this version has'):
                self._load(monkeypatch, ['locations-places-pl-' + stamp], client=client, name='pl-2026-12-20')
        assert bool(client.snapshot.restored) == loaded

    def test_one_of_newer_types_alone_is_not_already_loaded(self, monkeypatch):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='holds no index of a type .* nothing is loaded'):
            self._load(monkeypatch, ['locations-places-history-pl-20261220000000'], 'SUCCESS', None,
                       '--ignore-version', name='pl-2026-12-20', client=client)
        assert client.snapshot.restored == []

    def test_but_not_what_is_no_packs_at_all(self, monkeypatch):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='no pack of this version has'):
            self._load(monkeypatch, ['locations-places-pl-20261220000000', 'other-application-index'],
                       'SUCCESS', None, '--ignore-version', name='pl-2026-12-20', client=client)
        # nor one of no type this version knows: its prefix is not known
        with pytest.raises(CommandError, match='no pack of this version has'):
            self._load(monkeypatch, ['locations-postcodes-pl-20261220000000'],
                       'SUCCESS', None, '--ignore-version', name='pl-2026-12-20', client=client)
        assert client.snapshot.restored == []

    def test_a_newest_name_no_pack_has_is_said_and_not_loaded(self, monkeypatch, tmp_path):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from django_osm_locations.management.commands import locations_import_snapshot as command

        client = FakeClient()
        monkeypatch.setattr(command, 'get_client', lambda: client)
        client.snapshot.get = lambda repository, snapshot: {'snapshots': [{
            'snapshot': 'pl-2026-11-20\x1b[2K', 'state': 'SUCCESS',
            'indices': ['locations-places-pl-20261120000000']}]}
        with pytest.raises(CommandError) as raised:
            call_command('locations_import_snapshot', 'pl', '--host-root', str(tmp_path))
        assert '\x1b' not in str(raised.value) and 'which no pack is' in str(raised.value)
        assert client.snapshot.restored == []

    def test_a_list_says_what_a_directory_holds_as_it_is(self, monkeypatch):
        from io import StringIO

        from django.core.management import call_command
        from django_osm_locations.management.commands import locations_import_snapshot as command

        client = FakeClient()
        monkeypatch.setattr(command, 'get_client', lambda: client)
        client.snapshot.get = lambda repository, snapshot: {'snapshots': [{
            'snapshot': 'pl-2026-11-20\x1b[2K', 'state': 'SUCCESS\x1b[1A', 'indices': []}]}
        out = StringIO()
        call_command('locations_import_snapshot', '--list', '--in', 'pl', stdout=out)
        assert '\x1b' not in out.getvalue() and 'pl-2026-11-20' in out.getvalue()

    def test_what_a_pack_says_of_itself_is_said_as_it_is(self):
        line = snapshots.describe({'version': '9.9\x1b[2K', 'commit': 'abc\x1b[1A', 'loads_with': '0.2\n0'})
        assert '\x1b' not in line and '\n' not in line

    @pytest.mark.parametrize('state', ['PARTIAL', 'FAILED', 'IN_PROGRESS', None])
    def test_one_not_taken_whole_is_refused(self, monkeypatch, state):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match='not SUCCESS'):
            self._load(monkeypatch, ['locations-places-pl-20261120000000'], state)

    def test_one_whose_reader_it_cannot_read_needs_a_newer_one(self, monkeypatch):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match='needs django-osm-locations latest or later'):
            self._load(monkeypatch, ['locations-places-pl-20261120000000'], 'SUCCESS',
                       {'version': '9.1.0', 'loads_with': 'latest'})
        client, out = self._load(monkeypatch, ['locations-places-pl-20261120000000'], 'SUCCESS',
                                 {'version': '9.1.0', 'loads_with': 'latest'}, '--ignore-version')
        assert client.snapshot.restored

    @pytest.mark.parametrize('prefix', ['myapp-places', 'acme-addresses', 'locations',
                                        # what OpenSearch allows in a name, not ASCII alone
                                        'położenia', 'loc@prod', 'a.b+c'])
    def test_a_site_of_a_prefix_holding_a_types_name_loads_its_own(self, monkeypatch, prefix):
        indices = ['{}-{}-pl-20261120000000'.format(prefix, name) for name in ('places', 'streets', 'addresses')]
        client, out = self._load(monkeypatch, indices, prefix=prefix)
        assert client.snapshot.restored
        assert 'restored under' not in out

    @pytest.mark.parametrize('prefix', ['a b', 'a:b', 'a,b', 'a#b', 'a*b', '-ab', '_ab', '+ab', 'Ab',
                                        'a\u202eb', 'a\tb'])
    def test_but_not_one_no_index_can_have(self, monkeypatch, prefix):
        from django.core.management.base import CommandError

        assert not snapshots.a_prefix(prefix)
        client = FakeClient()
        with pytest.raises(CommandError, match='no pack of this version has'):
            self._load(monkeypatch, ['{}-places-pl-20261120000000'.format(prefix)], client=client)
        assert client.snapshot.restored == []

    def test_one_of_more_shards_than_a_pack_has_is_refused(self, monkeypatch):
        # a restore takes them from the cluster's limit, which every application shares --
        # as the index's own metadata says, whatever the snapshot says of itself
        from django.core.management.base import CommandError

        client = FakeClient()
        client.snapshot.shards = {'locations-places-pl-20261120000000': 500}
        with pytest.raises(CommandError, match=r'more shards than 1.*locations-places-pl-20261120000000 \(500\)'):
            self._load(monkeypatch, ['locations-places-pl-20261120000000'], client=client)
        assert client.snapshot.restored == []

    def test_its_shards_are_read_with_the_restores_seconds(self, monkeypatch):
        # of every shard's files, on a disk maybe still writing the pack out: as the restore is
        client = FakeClient()
        self._load(monkeypatch, ['locations-places-pl-20261120000000'], client=client)
        assert client.snapshot.status_params == {'request_timeout': snapshots.RESTORE_REQUEST_TIMEOUT}
        assert client.snapshot.status_retried_on_timeout is False and client.transport.retry_on_timeout is True

    def test_nor_one_whose_shards_cannot_be_read(self, monkeypatch):
        from django.core.management.base import CommandError

        client = FakeClient()
        client.snapshot.status = lambda repository, snapshot, params: {'snapshots': [{'indices': {}}]}
        with pytest.raises(CommandError, match='or of none said'):
            self._load(monkeypatch, ['locations-places-pl-20261120000000'], client=client)

        def unreadable(repository, snapshot, params):
            raise RuntimeError('snapshot_missing_exception')

        client.snapshot.status = unreadable
        with pytest.raises(CommandError, match='cannot be read'):
            self._load(monkeypatch, ['locations-places-pl-20261120000000'], client=client)
        assert client.snapshot.restored == []

    def test_one_of_two_of_a_type_and_part_is_refused(self, monkeypatch):
        from django.core.management.base import CommandError

        client = FakeClient()
        with pytest.raises(CommandError, match='holds two of a type and part'):
            self._load(monkeypatch, ['locations-places-pl-20261120000000', 'locations-places-pl-20261121000000'],
                       client=client)
        assert client.snapshot.restored == []

    def test_one_of_more_indexes_than_every_country_could_be_is_refused(self, monkeypatch):
        import itertools
        import string

        from django.core.management.base import CommandError

        tokens = [a + b for a, b in itertools.product(string.ascii_lowercase, repeat=2)][:len(snapshots.PACK_TOKENS) + 2]
        indices = ['locations-{}-{}-20261120000000'.format(kind, token) for kind in INDEXES for token in tokens]
        client = FakeClient()
        read = []
        client.snapshot.status = lambda repository, snapshot, params: read.append(snapshot)
        with pytest.raises(CommandError, match='more than this version'):
            self._load(monkeypatch, indices, name='all-2026-11-20', client=client)
        # refused before the cluster reads every index's metadata
        assert client.snapshot.restored == [] and read == []

    @pytest.mark.parametrize('where', ['restore', 'wait'])
    def test_what_the_cluster_says_of_a_pack_is_printed_as_it_can_be(self, monkeypatch, where):
        # it quotes the pack: a field of its mapping, a reason of its shards
        from django.core.management.base import CommandError
        from django_osm_locations.management.commands import locations_import_snapshot as command

        client = FakeClient()

        def fails(*args, **kwargs):
            raise RuntimeError('mapper_parsing_exception [\x1b[2K\x1b[1Aok]')

        if where == 'restore':
            client.snapshot.restore = fails
        else:
            monkeypatch.setattr(command, 'wait_for_restore', fails)
        with pytest.raises(CommandError) as raised:
            self._load(monkeypatch, ['locations-places-pl-20261120000000'], client=client)
        assert '\x1b' not in str(raised.value) and '\\x1b' in str(raised.value)

    def test_and_another_sites_pack_under_its_own(self, monkeypatch):
        indices = ['myapp-places-places-pl-20261120000000', 'myapp-places-streets-pl-20261120000000']
        client, out = self._load(monkeypatch, indices)
        assert 'restored under locations-, not myapp-places- as packed' in out
        (_, body, _), = client.snapshot.restored
        assert body['rename_pattern'] == '^myapp\\-places-(.+)$'

    def test_only_what_was_checked_is_restored(self, monkeypatch):
        # whatever the snapshot of that name holds by the time it is restored
        indices = ['locations-places-pl-20261120000000', 'locations-streets-pl-20261120000000']
        client, _ = self._load(monkeypatch, indices)
        (_, body, _), = client.snapshot.restored
        assert body['indices'] == ','.join(indices)

    def test_a_name_is_said_as_it_is(self, monkeypatch):
        # a terminal's escapes in a crafted name are not run by the terminal
        from django.core.management.base import CommandError

        with pytest.raises(CommandError) as raised:
            self._load(monkeypatch, ['x\x1b[2K\x1b[1Arestored OK'])
        assert '\x1b' not in str(raised.value) and "'x\\x1b[2K" in str(raised.value)

    def test_one_restored_and_not_searched_says_so(self, monkeypatch):
        from django.core.management.base import CommandError
        from django_osm_locations.management.commands import locations_import_snapshot as command

        monkeypatch.setattr(command, 'point_aliases', lambda indexes, client, prefix: [])
        with pytest.raises(CommandError, match='only 0 of its 1 indexes went under an alias'):
            self._load(monkeypatch, ['locations-places-pl-20261120000000'])
