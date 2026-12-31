"""
One index per country, one alias over all of them.

An alias in OpenSearch can point at several indexes, and that is the whole
mechanism by which countries published separately are searched as one. What it
costs is care in promote(): rebuilding Poland must leave Denmark under the
alias, or each import would silently evict the last.
"""
import io

import pytest

from django_osm_locations.models import Country
from django_osm_locations.search.indexer import Reindexer
from django_osm_locations.search.indexes import INDEXES

pytestmark = pytest.mark.django_db


class FakeClient:
    """Enough of the client to exercise naming and alias arithmetic."""

    def __init__(self):
        self.actions = []

    def indices(self):  # pragma: no cover - placeholder
        raise NotImplementedError


def reindexer(country=None, index='streets', suffix='20260924', prefix='locations'):
    return Reindexer(INDEXES[index], client=FakeClient(), prefix=prefix,
                     suffix=suffix, country=country, show_progress=False)


@pytest.fixture
def poland():
    return Country.objects.get(slug='polska')


@pytest.fixture
def denmark():
    return Country.objects.get(slug='danmark')


class TestNaming:
    def test_a_country_build_carries_its_iso_code(self, poland):
        assert reindexer(poland).index_name == 'locations-streets-pl-20260924'

    def test_a_full_build_is_named_as_before(self):
        assert reindexer().index_name == 'locations-streets-20260924'

    def test_two_countries_get_distinct_indexes(self, poland, denmark):
        assert reindexer(poland).index_name != reindexer(denmark).index_name

    def test_they_share_one_alias(self, poland, denmark):
        assert reindexer(poland).alias == reindexer(denmark).alias == 'locations-streets'


class TestWhichIndexesAreReplaced:
    """
    The part that makes merging possible. A country rebuild supersedes only
    that country; a full rebuild supersedes everything.
    """

    def test_a_country_replaces_its_own_earlier_index(self, poland):
        assert reindexer(poland).replaces('locations-streets-pl-20260101') is True

    def test_a_country_leaves_another_country_alone(self, poland, denmark):
        assert reindexer(poland).replaces('locations-streets-dk-20260101') is False

    def test_a_country_leaves_a_full_index_alone(self, poland):
        """
        It covers rows this build does not, so evicting it would lose them.
        """
        assert reindexer(poland).replaces('locations-streets-20260101') is False

    def test_it_never_replaces_itself(self, poland):
        r = reindexer(poland)
        assert r.replaces(r.index_name) is False

    def test_another_type_is_never_touched(self, poland):
        assert reindexer(poland).replaces('locations-places-pl-20260101') is False

    def test_a_full_rebuild_replaces_everything(self):
        r = reindexer()
        assert r.replaces('locations-streets-20260101') is True
        assert r.replaces('locations-streets-pl-20260101') is True
        assert r.replaces('locations-streets-dk-20260101') is True

    def test_a_prefix_that_merely_starts_the_same_is_not_a_match(self, poland):
        """locations-streets-plus-... is not Poland."""
        assert reindexer(poland).replaces('locations-streets-plus-20260101') is False


class TestWhichRowsAreIndexed:
    def test_a_country_build_filters_by_the_denormalised_country(self, poland):
        sql = str(reindexer(poland).queryset().query)
        assert 'country' in sql.lower()

    def test_a_full_build_does_not_filter(self):
        from django_osm_locations.search.indexes import INDEXES as I
        assert str(reindexer().queryset().query) == str(I['streets'].queryset().query)

    def test_the_countries_index_matches_on_its_own_row(self, poland):
        """
        Country carries no denormalised country array -- it is what the arrays
        point at -- so it is matched on the primary key instead.
        """
        qs = reindexer(poland, index='countries').queryset()
        assert list(qs.values_list('pk', flat=True)) == [poland.pk]

    def test_the_count_follows_the_same_filter(self, poland):
        r = reindexer(poland, index='countries')
        assert r.database_count() == 1


class TestAStateReplacesOnlyItself:
    """One state's rebuild must leave the other 52 under the alias."""

    def reindexer(self, token):
        from django_osm_locations.search.indexer import Reindexer
        from django_osm_locations.search.indexes import INDEXES

        class US:
            iso2 = 'US'

        return Reindexer(INDEXES['streets'], client=object(), prefix='locations',
                         suffix='20261018000000', country=US(), token=token)

    def test_the_index_is_named_for_the_state(self):
        assert self.reindexer('us-ca').index_name == 'locations-streets-us-ca-20261018000000'

    def test_it_replaces_its_own_state(self):
        assert self.reindexer('us-ca').replaces('locations-streets-us-ca-20261001000000')

    def test_it_leaves_the_others(self):
        r = self.reindexer('us-ca')
        assert not r.replaces('locations-streets-us-tx-20261001000000')
        assert not r.replaces('locations-streets-pl-20261001000000')


class TestTheCountryOfItsParts:
    """The United States' document, built from the states it is packed in."""

    def parts(self):
        def square(x0, y0, x1, y1):
            return {'type': 'Polygon',
                    'coordinates': [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}

        return [{'name': 'Wyoming', 'geometry': square(0, 0, 2, 1), 'area': 2.0},
                {'name': 'Colorado', 'geometry': square(2, 0, 4, 1), 'area': 2.0}]

    def test_one_border_from_every_part(self):
        from django_osm_locations.management.commands.importers import get_importer
        from django_osm_locations.management.commands.locations_build_group_country import (
            country_document,
        )

        doc = country_document(get_importer('us-wyoming'), self.parts())
        assert (doc['name'], doc['slug'], doc['type']) == ('United States', 'united-states', 'countries')
        assert doc['bbox'] == [0.0, 0.0, 4.0, 1.0]
        assert doc['geometry']['type'] == 'Polygon', 'adjacent states are one shape'
        assert doc['area'] == 4.0
        assert doc['ancestry'] == []


class TestARebuildStopsBeforeItEmptiesTheSearch:
    """
    A rebuild replaces the indexes under the alias and brings back only what
    the database holds: in a database that serves packs, nothing. So it stops
    where that would take what is served out of search, unless --replace-all:
    by name, a rebuild of everything and the country indexes; by content, any
    rebuild whose build has fewer than half the documents of what it replaces.
    """

    class Indices:
        def __init__(self, aliases, counts):
            self.aliases, self.counts = aliases, counts

        def exists_alias(self, name):
            return name in self.aliases

        def get_alias(self, name):
            return {index: {} for index in self.aliases.get(name, [])}

        def exists(self, index):
            return index in self.counts

        def refresh(self, index):
            pass

    class Client:
        def __init__(self, aliases, counts):
            self.indices = TestARebuildStopsBeforeItEmptiesTheSearch.Indices(aliases, counts)

        def count(self, index):
            return {'count': self.indices.counts[index]}

    ALIASES = {'locations-streets': ['locations-streets-20261201000000',
                                     'locations-streets-pl-20261217000000',
                                     'locations-streets-us-ca-20261018000000'],
               'locations-places': ['locations-places-20261201000000']}
    COUNTS = {'locations-streets-20261201000000': 10, 'locations-streets-pl-20261217000000': 1000,
              'locations-streets-us-ca-20261018000000': 500, 'locations-places-20261201000000': 40}

    def reindexer(self, country=None, index='streets', aliases=None, counts=None):
        return Reindexer(INDEXES[index], client=self.Client(aliases or self.ALIASES, counts or self.COUNTS),
                         prefix='locations', suffix='20261224000000', country=country, show_progress=False)

    def test_the_country_indexes_under_the_alias(self):
        assert self.reindexer().country_indexes_under_alias() == [
            'locations-streets-pl-20261217000000', 'locations-streets-us-ca-20261018000000']

    def test_none_for_a_country_rebuild(self, poland):
        assert self.reindexer(poland).country_indexes_under_alias() == []

    def test_by_name_for_a_rebuild_of_everything(self):
        why = self.reindexer().evictions(10 ** 6)
        assert why == [
            'locations-streets-pl-20261217000000: a country index, which a rebuild of everything '
            'does not bring back',
            'locations-streets-us-ca-20261018000000: a country index, which a rebuild of everything '
            'does not bring back']

    def test_by_content_for_a_country_with_none_of_its_data(self, poland):
        # the migrations seed Polska in every database, so --country poland
        # resolves where nothing of Poland was imported
        assert self.reindexer(poland).evictions(0) == [
            'locations-streets-pl-20261217000000: 1000 documents served, 0 from this database']

    def test_a_country_with_its_data_goes_on(self, poland):
        assert self.reindexer(poland).evictions(960) == []

    def test_by_content_for_an_index_of_everything_from_a_pack(self):
        # a pack with no country in its names, loaded into a fresh database
        aliases = {'locations-places': ['locations-places-20261201000000']}
        counts = {'locations-places-20261201000000': 40000}
        assert self.reindexer(index='places', aliases=aliases, counts=counts).evictions(3) == [
            'locations-places-20261201000000: 40000 documents served, 3 from this database']

    def test_two_indexes_of_everything(self):
        # the database's own and a pack's: summed, a pack smaller than the
        # database's own index passed the content rule
        aliases = {'locations-places': ['locations-places-20261201000000', 'locations-places-20261224000000']}
        counts = {'locations-places-20261201000000': 20000, 'locations-places-20261224000000': 50000}
        why = self.reindexer(index='places', aliases=aliases, counts=counts).evictions(50000)
        assert why == ['locations-places-20261201000000, locations-places-20261224000000: indexes of '
                       'everything, more than one database builds -- one a pack, which a rebuild of '
                       'everything replaces too']

    def test_some_rows_fewer_is_a_rebuild(self):
        assert self.reindexer(index='places').evictions(25) == []

    def test_a_small_pack_and_none_of_its_data(self, poland):
        # the Vatican's: under a hundred of a type, and the build has none
        aliases = {'locations-streets': ['locations-streets-pl-20261201000000']}
        counts = {'locations-streets-pl-20261201000000': 40}
        assert self.reindexer(poland, aliases=aliases, counts=counts).evictions(0) == [
            'locations-streets-pl-20261201000000: 40 documents served, 0 from this database']

    def test_a_small_type_more_than_halved_is_a_rebuild(self, poland):
        # three subareas become one, as #88 made kommuner towns: a rebuild, not a pack
        aliases = {'locations-country-subareas': ['locations-country-subareas-pl-20261201000000']}
        counts = {'locations-country-subareas-pl-20261201000000': 3}
        assert self.reindexer(poland, index='country-subareas', aliases=aliases,
                              counts=counts).evictions(1) == []

    def test_a_count_that_fails_stops(self, poland):
        # red while it recovers after a restart, closed, a timeout: each still
        # holds what it serves, and counted as nothing a pack would go
        class Failing(self.Client):
            def count(self, index):
                raise RuntimeError('search_phase_execution_exception')

        reindexer = Reindexer(INDEXES['streets'], client=Failing(self.ALIASES, self.COUNTS), prefix='locations',
                              suffix='20261224000000', country=poland, show_progress=False)
        assert reindexer.evictions(0) == [
            'locations-streets-pl-20261217000000: could not be counted (RuntimeError: '
            'search_phase_execution_exception) -- red while it recovers, closed, or the cluster busy: '
            'wait for it and run again']

    def test_what_else_is_found_is_said_with_it(self):
        # a rebuild of everything, one pack red: the country indexes in the
        # way are said too, not only that one could not be counted
        class Failing(self.Client):
            def count(self, index):
                raise RuntimeError('red')

        reindexer = Reindexer(INDEXES['streets'], client=Failing(self.ALIASES, self.COUNTS), prefix='locations',
                              suffix='20261224000000', show_progress=False)
        why = reindexer.evictions(10 ** 6)
        assert len([w for w in why if 'a country index' in w]) == 2
        assert any('could not be counted' in w for w in why)

    def test_nothing_served_nothing_in_the_way(self):
        assert self.reindexer(aliases={'locations-x': []}).evictions(0) == []

    @pytest.fixture
    def command(self, monkeypatch):
        from django_osm_locations.management.commands import locations_reindex as command

        state = {'rows': 0, 'built': 0}

        def reindexers(names=None, **kwargs):
            found = [self.reindexer(country=kwargs.get('country'))]
            for reindexer in found:
                reindexer.database_count = lambda: state['rows']
                reindexer.create = lambda: (_ for _ in ()).throw(RuntimeError('building'))
            return found

        monkeypatch.setattr(command, 'reindexers', reindexers)
        return state

    def test_the_command_stops_before_building(self, command):
        from django.core.management import CommandError, call_command

        with pytest.raises(CommandError, match='locations-streets-pl-20261217000000: a country index'):
            call_command('locations_reindex')

    def test_replace_all_builds(self, command):
        from django.core.management import call_command

        with pytest.raises(RuntimeError, match='building'):
            call_command('locations_reindex', '--replace-all')

    def test_no_promote_builds(self, command):
        from django.core.management import call_command

        with pytest.raises(RuntimeError, match='building'):
            call_command('locations_reindex', '--no-promote')

    def test_a_country_with_none_of_its_data_stops(self, command):
        from django.core.management import CommandError, call_command

        with pytest.raises(CommandError, match='1000 documents served, 0 from this database'):
            call_command('locations_reindex', '--country', 'poland')

    def test_a_country_with_its_data_builds(self, command):
        from django.core.management import call_command

        command['rows'] = 1000
        with pytest.raises(RuntimeError, match='building'):
            call_command('locations_reindex', '--country', 'poland')


class TestTheLastCheckIsOfWhatWasBuilt:
    """
    Checked again before each type is promoted, against what is served then
    -- a pack may have been loaded in the hours between -- that type as
    built, and the types to come by the rows they will have.
    """

    @pytest.fixture
    def run(self, monkeypatch):
        from django_osm_locations.management.commands import locations_reindex as command

        promoted = []
        checks = []
        deleted = []
        marked = []

        class Built:
            def __init__(self, name, problem):
                self.index = type('Index', (), {'name': name})
                self.index_name = 'locations-{}-20261224000000'.format(name)
                self.alias = 'locations-{}'.format(name)
                self.without_geometry = []
                self.problem = problem

            def database_count(self):
                return 5

            def create(self):
                pass

            def populate(self, total=None):
                pass

            def indexed_count(self):
                return 5

            def evictions(self, documents):
                checks.append(documents)
                if self.problem == 'timeout' and len(checks) > self.after:
                    raise RuntimeError('ConnectionTimeout')
                # nothing before the build; a pack loaded after so many checks
                return [self.problem] if self.problem and len(checks) > self.after else []

            def promote(self):
                promoted.append(self.index.name)
                return []

            def delete(self):
                deleted.append(self.index_name)

            def still_sending(self):
                return Built.sending

            def mark_built(self, documents):
                if Built.busy:
                    raise ConnectionError('Read timed out')
                marked.append((self.index_name, documents))

        def go(problem=None, *args, after=2, short=(), problem_on='places', crash=(), busy=False,
               sending=False):
            Built.after = after
            Built.busy = busy
            Built.sending = sending
            built = [Built(name, problem if name == problem_on else None) for name in ('streets', 'places')]
            for each in built:
                if each.index.name in short:
                    each.indexed_count = lambda: 2
                if each.index.name in crash:
                    each.populate = lambda total=None: (_ for _ in ()).throw(ConnectionError('bulk'))
            monkeypatch.setattr(command, 'reindexers', lambda names=None, **kwargs: built)
            from django.core.management import call_command

            call_command('locations_reindex', *args)
            return promoted
        go.promoted = promoted
        go.deleted = deleted
        go.checks = checks
        go.marked = marked
        return go

    def test_a_build_whole_and_counted_says_so(self, run):
        run()
        assert run.marked == [('locations-streets-20261224000000', 5), ('locations-places-20261224000000', 5)]
        assert run.promoted == ['streets', 'places']

    def test_a_short_build_never_says_it_was_done(self, run):
        """Left, under no alias: unfinished, which no rollback nor --forward takes."""
        from django.core.management import CommandError

        with pytest.raises(CommandError):
            run(None, short=('places',))
        assert run.marked == [('locations-streets-20261224000000', 5)]
        assert run.deleted == []

    def test_one_that_cannot_say_so_is_promoted_and_the_run_fails(self, run):
        """
        Days of building are not lost for a timeout of the one request that
        says so; and the run fails, so country-db.sh exports nothing before it is said.
        """
        from django.core.management import CommandError

        with pytest.raises(CommandError) as stopped:
            run(None, busy=True)
        assert run.promoted == ['streets', 'places']
        assert run.marked == []
        assert 'Reindex incomplete' in str(stopped.value)
        assert 'locations-streets-20261224000000 is whole, and could not say so in its mapping ' \
               '(ConnectionError: Read timed out); once the cluster answers: locations_index_cleanup ' \
               '--mark-built locations-streets-20261224000000' in str(stopped.value)

    def test_one_whose_senders_write_still_is_left(self, run):
        """Deleted, a late bulk would make it again: its own mapping, and no marker."""
        with pytest.raises(ConnectionError, match='bulk'):
            run(None, crash=('places',), sending=True)
        assert run.deleted == []

    def test_a_build_that_raises_is_deleted(self, run):
        """Half built, it would be the newest of its country: what a rollback or --forward took."""
        with pytest.raises(ConnectionError, match='bulk'):
            run(None, crash=('places',))
        assert run.deleted == ['locations-places-20261224000000']
        assert run.marked == [('locations-streets-20261224000000', 5)]
        assert run.promoted == ['streets']

    def test_a_type_to_come_that_would_evict_stops_the_first(self, run):
        from django.core.management import CommandError

        # a pack loaded once the run began: streets, built, pass, but places,
        # still to build, would take the pack's out -- neither is promoted
        with pytest.raises(CommandError) as stopped:
            run('locations-places-pl-20261224000000: a country index')
        assert run.promoted == []
        # refused, and deleted: left, it is the newest of its kind, which
        # locations_index_cleanup --forward would promote unchecked
        assert run.deleted == ['locations-streets-20261224000000']
        assert 'Built, refused and deleted: locations-streets-20261224000000.' in str(stopped.value)

    def test_one_found_once_built_keeps_what_was_promoted(self, run):
        from django.core.management import CommandError

        # loaded once streets were promoted: they stay, as a failure in a
        # later type always left them
        with pytest.raises(CommandError) as stopped:
            run('locations-places-pl-20261224000000: a country index', after=4)
        assert run.promoted == ['streets']
        assert 'Promoted before that: locations-streets-20261224000000.' in str(stopped.value)
        assert 'Built, refused and deleted: locations-places-20261224000000.' in str(stopped.value)

    def test_a_check_that_fails_says_what_was_built(self, run):
        from django.core.management import CommandError

        with pytest.raises(CommandError) as stopped:
            run('timeout', after=4)
        message = str(stopped.value)
        assert message.startswith('Could not check what promoting locations-places-20261224000000 would '
                                  'replace (RuntimeError')
        assert 'Promoted before that: locations-streets-20261224000000.' in message
        # kept: nothing was found wrong with it
        assert 'It is kept, under no alias' in message
        assert '--replace-all' not in message
        assert run.deleted == []

    def test_a_stop_names_a_type_short_before_it(self, run):
        from django.core.management import CommandError

        # streets short, so not promoted; places then stopped: both said
        with pytest.raises(CommandError) as stopped:
            run('locations-places-pl-20261224000000: a country index', short=('streets',))
        assert 'Not promoted either, short: streets: indexed 2 of 5 rows' in str(stopped.value)

    def test_a_count_that_fails_at_promotion_keeps_the_build(self, run, monkeypatch):
        from django.core.management import CommandError
        from django_osm_locations.search.indexer import Uncounted

        # the real method says a failed count as an Uncounted reason
        with pytest.raises(CommandError) as stopped:
            run(Uncounted('locations-places-pl-20261217000000: could not be counted'), after=4)
        message = str(stopped.value)
        assert run.deleted == []
        assert 'Built and kept, under no alias: locations-places-20261224000000' in message
        assert '--replace-all' not in message

    def test_a_look_ahead_that_fails_keeps_what_was_found(self, run, monkeypatch):
        from django.core.management import CommandError
        from django_osm_locations.management.commands import locations_reindex as command

        real = command.evictions

        def ahead_fails(targets, built=False, rows=None):
            if not built and rows is not None and len(run.checks) > 2:
                raise RuntimeError('ConnectionTimeout')
            return real(targets, built=built, rows=rows)

        monkeypatch.setattr(command, 'evictions', ahead_fails)
        with pytest.raises(CommandError) as stopped:
            run('locations-streets-pl-20261224000000: a country index', short=(), after=2, problem_on='streets')
        # streets' own check found the pack: refused and deleted, not kept
        assert run.deleted == ['locations-streets-20261224000000']
        assert 'Built, refused and deleted' in str(stopped.value)

    def test_all_promoted_where_none_would(self, run):
        assert run() == ['streets', 'places']

    def test_replace_all_is_not_checked(self, run):
        assert run('locations-places-pl-20261224000000: a country index', '--replace-all') == \
            ['streets', 'places']


class TestTheCountryIndexOfItsParts:
    """locations_build_group_country's one index says it began, and goes where its document did not."""

    def run(self, monkeypatch, failing=False):
        from django_osm_locations.management.commands import locations_build_group_country as command

        created, deleted, marked = self.created, self.deleted, self.marked = [], [], []

        class Indices:
            def create(self, index, body):
                created.append((index, body['mappings'].get('_meta')))

            def delete(self, index):
                deleted.append(index)

        class Client:
            indices = Indices()

            def search(self, index, body):
                return {'hits': {'hits': []}}

            def index(self, **kwargs):
                if failing:
                    raise ConnectionError('Read timed out')

        monkeypatch.setattr(command, 'get_client', lambda timeout=None: Client())
        monkeypatch.setattr(command, 'get_index_prefix', lambda: 'locations')
        monkeypatch.setattr(command, 'country_document', lambda importer, parts: {'name': 'United States'})
        monkeypatch.setattr(command, 'mark_built', lambda index, documents, client: marked.append(index))
        monkeypatch.setattr(command, 'point_aliases', lambda indexes, client, prefix: None)
        from django.core.management import call_command

        call_command('locations_build_group_country', 'united-states', stdout=io.StringIO())
        return created, deleted, marked

    def test_it_is_made_begun_and_said_done(self, monkeypatch):
        created, deleted, marked = self.run(monkeypatch)
        assert created[0][1] == {'built': {'complete': False}}
        assert marked == [created[0][0]] and deleted == []

    def test_one_whose_document_did_not_go_in_is_deleted(self, monkeypatch):
        """Empty, it was the newest of its country: what --forward promoted."""
        with pytest.raises(ConnectionError):
            self.run(monkeypatch, failing=True)
        assert self.deleted == [self.created[0][0]] and self.marked == []
