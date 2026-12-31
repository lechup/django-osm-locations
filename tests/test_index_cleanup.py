"""
Which search indexes are old enough to go.

Retention is per location type and per country. Sorting names across countries
put Denmark before Poland, so "keep the newest superseded index" kept Poland's
rollback and removed Denmark's.
"""
from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from django_osm_locations.management.commands.locations_index_cleanup import (
    ALL, BUILDING, LIVE, PENDING, ROLLBACK, STALE, UNFINISHED, UNKNOWN, plan, swap,
)

STEM = 'locations-streets-'


def name(stamp, country=None):
    return STEM + ('{}-'.format(country) if country else '') + stamp


def statuses(names, live, keep=1, unfinished=()):
    return {row[0]: row[3] for row in plan(names, live, STEM, keep, unfinished)}


class TestPerCountry:
    def test_each_country_keeps_its_own_rollback(self):
        pl_old, pl_prev, pl_live = (name(s, 'pl') for s in (
            '20260928000000', '20260929000000', '20260930000000'))
        dk_prev, dk_live = (name(s, 'dk') for s in ('20260929000000', '20260930000000'))
        got = statuses([pl_old, pl_prev, pl_live, dk_prev, dk_live], [pl_live, dk_live])
        assert got == {
            pl_old: STALE, pl_prev: ROLLBACK, pl_live: LIVE,
            dk_prev: ROLLBACK, dk_live: LIVE,
        }

    def test_the_all_countries_generation_is_a_group_of_its_own(self):
        old, live = name('20260920000000'), name('20260923000000')
        pl_live = name('20260930000000', 'pl')
        rows = plan([old, live, pl_live], [live, pl_live], STEM, 0)
        assert {r[0]: (r[1], r[3]) for r in rows} == {
            old: (ALL, STALE), live: (ALL, LIVE), pl_live: ('pl', LIVE),
        }


class TestWhatIsNeverRemoved:
    def test_an_aliased_index_whatever_its_age(self):
        oldest = name('20260101000000', 'pl')
        newer = name('20260930000000', 'pl')
        assert statuses([oldest, newer], [oldest, newer], keep=0)[oldest] == LIVE

    def test_a_build_newer_than_the_live_one_awaiting_promotion(self):
        live, pending = name('20260929000000', 'pl'), name('20260930000000', 'pl')
        assert statuses([live, pending], [live], keep=0)[pending] == PENDING

    def test_a_name_that_does_not_parse(self):
        odd = STEM + 'pl-backup'
        assert statuses([odd], [], keep=0)[odd] == UNKNOWN

    def test_a_group_with_nothing_live_keeps_its_newest(self):
        """An unpromoted first build, or a country whose alias was removed."""
        a, b = name('20260929000000', 'se'), name('20260930000000', 'se')
        assert statuses([a, b], []) == {a: STALE, b: ROLLBACK}


class TestABuildThatNeverFinished:
    """
    A crashed, killed or short build: left in place, it was the newest
    superseded index of its country once the rerun was promoted -- the
    rollback, while the real one went as stale.
    """
    T1, T2, T3 = (name(s, 'pl') for s in ('20260928000000', '20260929000000', '20260930000000'))

    def test_it_is_no_rollback_and_the_real_one_stays(self):
        got = statuses([self.T1, self.T2, self.T3], [self.T3], unfinished=[self.T2])
        assert got == {self.T1: ROLLBACK, self.T2: UNFINISHED, self.T3: LIVE}

    def test_rollback_goes_past_it(self):
        rows = plan([self.T1, self.T2, self.T3], [self.T3], STEM, 1, [self.T2])
        assert swap(rows) == ([self.T3], self.T1)

    def test_forward_takes_the_whole_build_not_the_newer_broken_one(self):
        rows = plan([self.T1, self.T2, self.T3], [self.T1], STEM, 1, [self.T3])
        assert swap(rows, forward=True) == ([self.T1], self.T2)

    def test_newer_than_the_live_one_it_may_be_building_still(self):
        """Not pending, and never removed: a reindex may be writing it now."""
        assert statuses([self.T1, self.T3], [self.T1], unfinished=[self.T3])[self.T3] == BUILDING

    def test_with_none_live_too(self):
        """The first build of a country, crashed or running."""
        assert statuses([self.T1], [], unfinished=[self.T1])[self.T1] == BUILDING

    def test_one_under_the_alias_is_live_whatever_it_says(self):
        assert statuses([self.T1, self.T3], [self.T3], unfinished=[self.T3])[self.T3] == LIVE

    def test_an_index_built_before_builds_said_so_is_taken_as_done(self):
        assert statuses([self.T1, self.T2, self.T3], [self.T3]) == {
            self.T1: STALE, self.T2: ROLLBACK, self.T3: LIVE}


class TestKeep:
    @pytest.mark.parametrize('keep,stale', [(0, 3), (1, 2), (2, 1), (5, 0)])
    def test_how_many_superseded_survive(self, keep, stale):
        stamps = ['2026092{}000000'.format(d) for d in range(1, 5)]
        names = [name(s, 'pl') for s in stamps]
        got = statuses(names, [names[-1]], keep=keep)
        assert list(got.values()).count(STALE) == stale


class FakeIndices:
    def __init__(self, existing, live, unfinished=()):
        self.existing, self.live, self.deleted = existing, live, []
        self.unfinished = set(unfinished)

    def delete(self, index):
        self.deleted.append(index)

    def get_mapping(self, index, params=None):
        built = lambda name: {'built': {'complete': False}} if name in self.unfinished else {}
        # ignore_unavailable: one deleted since it was listed is left out
        return {name: {'mappings': {'_meta': built(name)}} for name in index.split(',')
                if name in self.existing}

    def put_mapping(self, index, body, params=None):
        self.put = getattr(self, 'put', []) + [(index, body)]
        if body['_meta'].get('built', {}).get('complete'):
            self.unfinished.discard(index)


class FakeReindexer:
    prefix = 'locations'

    def __init__(self, existing, live, unfinished=()):
        self.index = mock.Mock()
        self.index.name = 'streets'
        self.index.index_name = lambda prefix, suffix: '{}-streets-{}'.format(prefix, suffix)
        self.client = mock.Mock()
        self.client.indices = FakeIndices(existing, live, unfinished)
        self.client.cat.indices.return_value = [
            {'index': n, 'store.size': '2048'} for n in existing]
        self.client.count.return_value = {'count': 10}

    def existing_indexes(self):
        return self.client.indices.existing

    def aliased_indexes(self):
        return self.client.indices.live

    def indexed_count(self, name=None):
        return 10


class TestCommand:
    def run(self, *args, unfinished=()):
        old, prev, live = (name(s, 'pl') for s in (
            '20260928000000', '20260929000000', '20260930000000'))
        fake = FakeReindexer([old, prev, live], [live], [prev] if unfinished else ())
        out = StringIO()
        with mock.patch(
                'django_osm_locations.management.commands.locations_index_cleanup.reindexers',
                return_value=[fake]):
            call_command('locations_index_cleanup', *args, stdout=out)
        return fake.client.indices.deleted, out.getvalue(), old

    def test_it_only_reports_by_default(self):
        deleted, out, old = self.run()
        assert deleted == []
        assert 'would remove 1 indexes' in out and old in out

    def test_list_removes_nothing(self):
        deleted, out, _ = self.run('--list')
        assert deleted == [] and 'would remove' not in out

    def test_delete_removes_only_the_stale(self):
        deleted, out, old = self.run('--delete')
        assert deleted == [old]
        assert 'removed 1 indexes' in out

    def test_a_country_filter(self):
        deleted, out, _ = self.run('--country', 'dk', '--delete')
        assert deleted == [] and 'nothing to remove' in out

    def test_delete_leaves_an_unfinished_build_and_says_so(self):
        deleted, out, old = self.run('--delete', unfinished=True)
        # the real rollback, oldest, is kept now; the broken one is not stale
        assert deleted == []
        assert '1 unfinished kept: --delete --delete-unfinished' in out

    def test_delete_unfinished_removes_it(self):
        deleted, out, old = self.run('--delete', '--delete-unfinished', unfinished=True)
        assert deleted == [name('20260929000000', 'pl')]
        assert 'removed 1 indexes' in out

    def test_delete_unfinished_leaves_one_that_may_be_building(self):
        old, prev, live = (name(s, 'pl') for s in ('20260928000000', '20260929000000', '20260930000000'))
        building = name('20261001000000', 'pl')
        fake = FakeReindexer([old, prev, live, building], [live], [building])
        out = StringIO()
        with mock.patch(
                'django_osm_locations.management.commands.locations_index_cleanup.reindexers',
                return_value=[fake]):
            call_command('locations_index_cleanup', '--delete', '--delete-unfinished', stdout=out)
        assert fake.client.indices.deleted == [old]
        assert '1 building, never removed' in out.getvalue()

    def test_an_index_deleted_since_it_was_listed_is_passed_over(self):
        old, prev, live = (name(s, 'pl') for s in ('20260928000000', '20260929000000', '20260930000000'))
        fake = FakeReindexer([old, prev, live], [live])
        listed = fake.client.indices.existing + [name('20261001000000', 'pl')]
        fake.existing_indexes = lambda: listed
        out = StringIO()
        with mock.patch(
                'django_osm_locations.management.commands.locations_index_cleanup.reindexers',
                return_value=[fake]):
            call_command('locations_index_cleanup', '--list', stdout=out)
        assert 'pending' in out.getvalue()

    def test_delete_on_a_cluster_that_will_not_say_removes_nothing(self):
        old, prev, live = (name(s, 'pl') for s in ('20260928000000', '20260929000000', '20260930000000'))
        fake = FakeReindexer([old, prev, live], [live], [prev])
        fake.client.indices.get_mapping = TestRollback.slow
        with mock.patch(
                'django_osm_locations.management.commands.locations_index_cleanup.reindexers',
                return_value=[fake]):
            with pytest.raises(CommandError, match='nothing is removed or switched'):
                call_command('locations_index_cleanup', '--delete', stdout=StringIO())
        assert fake.client.indices.deleted == []

    def test_delete_unfinished_alone_is_refused(self):
        with pytest.raises(CommandError, match='--delete-unfinished goes with --delete'):
            self.run('--delete-unfinished')

    def test_delete_and_list_together_is_refused(self):
        with pytest.raises(CommandError):
            self.run('--delete', '--list')


class TestMarkBuilt:
    """A whole build that could not say so -- the cluster too busy to answer, days in."""

    BUILT = name('20261001000000', 'pl')

    def run(self, *args, unfinished=True):
        live = name('20260930000000', 'pl')
        fake = FakeReindexer([live, self.BUILT], [live], [self.BUILT] if unfinished else ())
        out = StringIO()
        with mock.patch(
                'django_osm_locations.management.commands.locations_index_cleanup.reindexers',
                return_value=[fake]):
            call_command('locations_index_cleanup', *args, stdout=out)
        return fake, out.getvalue()

    def test_it_says_so_with_its_documents_counted(self):
        fake, out = self.run('--mark-built', self.BUILT)
        assert fake.client.indices.put == [(self.BUILT, {'_meta': {'built': {'complete': True,
                                                                             'documents': 10}}})]
        assert '{}: built, 10 documents'.format(self.BUILT) in out

    def test_then_forward_takes_it(self):
        fake, _ = self.run('--mark-built', self.BUILT)
        rows = plan(fake.client.indices.existing, fake.client.indices.live, STEM, 1,
                    fake.client.indices.unfinished)
        assert swap(rows, forward=True)[1] == self.BUILT

    def test_one_that_does_not_say_it_is_unfinished_is_left(self):
        fake, out = self.run('--mark-built', self.BUILT, unfinished=False)
        assert not getattr(fake.client.indices, 'put', [])
        assert 'nothing to do' in out

    def test_an_index_not_of_the_types(self):
        with pytest.raises(CommandError, match='is no index of streets'):
            self.run('--mark-built', 'locations-places-pl-20261001000000')

    @pytest.mark.parametrize('other', ['--delete', '--dry-run', '--list'])
    def test_it_goes_alone(self, other):
        """A dry run of it wrote the marker all the same."""
        with pytest.raises(CommandError, match='--mark-built goes alone'):
            self.run('--mark-built', self.BUILT, other)


class FakeAliasIndices(FakeIndices):
    """Alias updates applied to the fake's state, so a swap can be run twice."""

    def __init__(self, existing, live, unfinished=()):
        super().__init__(existing, live, unfinished)
        self.calls = []

    def update_aliases(self, body):
        self.calls.append(body['actions'])
        for action in body['actions']:
            if 'remove' in action:
                self.live.remove(action['remove']['index'])
            else:
                self.live.append(action['add']['index'])


class TestRollback:
    PL = [name(s, 'pl') for s in ('20260928000000', '20260929000000', '20260930000000')]
    DK = [name(s, 'dk') for s in ('20260929000000', '20260930000000')]

    def fake(self, unfinished=()):
        fake = FakeReindexer(self.PL + self.DK, [self.PL[-1], self.DK[-1]])
        fake.alias = 'locations-streets'
        fake.client.indices = FakeAliasIndices(self.PL + self.DK, [self.PL[-1], self.DK[-1]], unfinished)
        return fake

    @staticmethod
    def slow(index, params=None):
        raise ConnectionError('Read timed out')

    def test_a_cluster_that_will_not_say_switches_nothing(self):
        """Taken as done, a crashed build is the rollback: switched to, it empties the search."""
        fake = self.fake(unfinished=[self.PL[1]])
        fake.client.indices.get_mapping = self.slow
        for args in (('--rollback',), ('--forward',)):
            with pytest.raises(CommandError, match='nothing is removed or switched'):
                self.run(fake, *args, '--country', 'pl', '--apply')
        assert fake.client.indices.calls == []

    def test_its_report_shows_what_it_would_do(self):
        fake = self.fake(unfinished=[self.PL[1]])
        fake.client.indices.get_mapping = self.slow
        err = StringIO()
        with mock.patch(
                'django_osm_locations.management.commands.locations_index_cleanup.reindexers',
                return_value=[fake]):
            call_command('locations_index_cleanup', '--rollback', '--country', 'pl',
                         stdout=StringIO(), stderr=err)
        assert 'each is taken as done here' in err.getvalue()
        assert fake.client.indices.calls == []

    def test_a_rollback_passes_over_an_unfinished_build(self):
        fake = self.fake(unfinished=[self.PL[1]])
        self.run(fake, '--rollback', '--country', 'pl', '--apply')
        assert sorted(fake.client.indices.live) == sorted([self.PL[0], self.DK[-1]])

    def run(self, fake, *args):
        out = StringIO()
        with mock.patch(
                'django_osm_locations.management.commands.locations_index_cleanup.reindexers',
                return_value=[fake]):
            call_command('locations_index_cleanup', *args, stdout=out)
        return out.getvalue()

    def test_it_only_reports_without_apply(self):
        fake = self.fake()
        out = self.run(fake, '--rollback', '--country', 'pl')
        assert fake.client.indices.calls == []
        assert 'on   ' + self.PL[1] in out and 'off  ' + self.PL[2] in out

    def test_apply_swaps_that_country_only(self):
        fake = self.fake()
        self.run(fake, '--rollback', '--country', 'pl', '--apply')
        assert sorted(fake.client.indices.live) == sorted([self.PL[1], self.DK[-1]])

    def test_forward_undoes_it(self):
        fake = self.fake()
        self.run(fake, '--rollback', '--country', 'pl', '--apply')
        self.run(fake, '--forward', '--country', 'pl', '--apply')
        assert sorted(fake.client.indices.live) == sorted([self.PL[2], self.DK[-1]])

    def test_rollback_again_steps_further_back(self):
        fake = self.fake()
        self.run(fake, '--rollback', '--country', 'pl', '--apply')
        self.run(fake, '--rollback', '--country', 'pl', '--apply')
        assert sorted(fake.client.indices.live) == sorted([self.PL[0], self.DK[-1]])

    def test_forward_with_nothing_newer_changes_nothing(self):
        fake = self.fake()
        out = self.run(fake, '--forward', '--country', 'pl', '--apply')
        assert fake.client.indices.calls == [] and 'nothing to switch' in out

    def test_every_type_goes_in_one_alias_update(self):
        fake = self.fake()
        self.run(fake, '--rollback', '--country', 'pl', '--apply')
        assert len(fake.client.indices.calls) == 1

    def test_a_country_is_required(self):
        with pytest.raises(CommandError, match='--country'):
            self.run(self.fake(), '--rollback')

    def test_apply_alone_is_refused(self):
        with pytest.raises(CommandError, match='--apply goes with'):
            self.run(self.fake(), '--apply', '--country', 'pl')

    def test_nothing_to_roll_back_to(self):
        fake = self.fake()
        out = self.run(fake, '--rollback', '--country', 'se', '--apply')
        assert fake.client.indices.calls == [] and 'nothing to switch' in out



def test_a_state_of_the_united_states_is_read_from_the_name():
    from django_osm_locations.management.commands.locations_index_cleanup import TAIL

    match = TAIL.match('us-ca-20261018064512')
    assert match.group('country') == 'us-ca'
    assert TAIL.match('pl-20261002020418').group('country') == 'pl'


class TestWhatABuildSaysOfItself:
    """The marker in an index's _meta that plan() is fed from: begun, then done."""

    class Indices:
        def __init__(self, metas):
            self.metas, self.put = metas, []

        def get_mapping(self, index, params=None):
            return {name: {'mappings': {'_meta': self.metas[name]} if self.metas[name] is not None else {}}
                    for name in index.split(',')}

        def put_mapping(self, index, body, params=None):
            self.put.append((index, body))
            self.metas[index] = body['_meta']

    def client(self, metas):
        return type('Client', (), {'indices': self.Indices(metas)})()

    def test_only_one_that_began_and_never_said_it_was_done(self):
        from django_osm_locations.search.indexer import unfinished

        client = self.client({'begun': {'built': {'complete': False}},
                              'done': {'built': {'complete': True, 'documents': 5}},
                              'older': None, 'other': {'registries': {}}})
        assert unfinished(['begun', 'done', 'older', 'other'], client) == {'begun'}
        assert unfinished([], client) == set()

    def test_done_keeps_what_else_its_meta_says(self):
        """put_mapping replaces the whole _meta: the registers' dates, for the NOTICE, stay."""
        from django_osm_locations.search.indexer import mark_built

        registries = {'RYHTI': {'data_date': '2026-12-29'}}
        client = self.client({'i': {'registries': registries, 'built': {'complete': False}}})
        mark_built('i', 7, client)
        assert client.indices.put == [('i', {'_meta': {'registries': registries,
                                                       'built': {'complete': True, 'documents': 7}}})]

    def test_an_index_is_made_saying_it_began(self):
        from django_osm_locations.search.indexer import Reindexer
        from django_osm_locations.search.indexes import INDEXES

        created = []
        indices = type('Indices', (), {'create': staticmethod(lambda index, body: created.append(body))})
        client = type('Client', (), {'indices': indices})()
        with mock.patch('django_osm_locations.search.indexer.registry_editions', return_value={}):
            Reindexer(INDEXES['streets'], client=client, prefix='locations', suffix='1', token='pl').create()
        assert created[0]['mappings']['_meta'] == {'built': {'complete': False}}
        # the shared body is not changed for the next index
        assert '_meta' not in INDEXES['streets'].body()['mappings']


@pytest.mark.search
@pytest.mark.django_db
class TestOnARealCluster:
    """put_mapping of _meta alone, as OpenSearch takes it, and what get_mapping gives back."""

    def test_begun_then_done(self):
        import uuid

        from django_osm_locations.search.client import get_client
        from django_osm_locations.search.indexer import Reindexer, unfinished
        from django_osm_locations.search.indexes import INDEXES

        client = get_client()
        prefix = 'test-built-{}'.format(uuid.uuid4().hex[:8])
        editions = {'RYHTI': {'data_date': '2026-12-29'}}
        reindexer = Reindexer(INDEXES['countries'], client=client, prefix=prefix, suffix='20261231000000',
                              token='pl')
        with mock.patch('django_osm_locations.search.indexer.registry_editions', return_value=editions):
            name = reindexer.create()
        try:
            assert unfinished([name], client) == {name}
            reindexer.mark_built(0)
            assert unfinished([name], client) == set()
            meta = client.indices.get_mapping(index=name)[name]['mappings']['_meta']
            assert meta == {'registries': editions, 'built': {'complete': True, 'documents': 0}}
            # the fields are the code's still
            assert 'name' in client.indices.get_mapping(index=name)[name]['mappings']['properties']
        finally:
            client.indices.delete(index=name)
