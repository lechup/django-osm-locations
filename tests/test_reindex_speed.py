"""
A reindex builds the next documents while the last ones are sent, and writes
an index nothing refreshes until it is written.

One after the other, each half of Germany's 6.5-hour reindex waited on the
other: the queries and Python of a batch, then OpenSearch's analysis of it.
"""
import faulthandler
import threading
from unittest import mock

import pytest
from django.contrib.gis.geos import MultiPolygon

from django_osm_locations.models import Place
from django_osm_locations.search import indexer as indexer_module
from django_osm_locations.search.indexer import WRITING, WRITTEN, Reindexer
from django_osm_locations.search.indexes import INDEXES

from .conftest import square

pytest.importorskip('opensearchpy', reason='needs opensearch-py')

pytestmark = pytest.mark.django_db


class FakeIndices:
    def __init__(self, log):
        self.log = log

    def refresh(self, index):
        self.log.append(('refresh', index))

    def put_settings(self, index, body):
        self.log.append(('refresh_interval', body['index']['refresh_interval']))


class FakeClient:
    def __init__(self):
        self.log = []
        self.indices = FakeIndices(self.log)
        self.indexed = {}
        self.senders = set()
        self.lock = threading.Lock()


def fake_bulk(client, actions, chunk_size, raise_on_error):
    ok = 0
    for action in actions:
        with client.lock:
            client.log.append(('bulk', action['_id']))
            client.indexed[action['_id']] = action['_source']
            client.senders.add(threading.current_thread().name)
        ok += 1
    return ok, []


def failing_bulk(client, actions, chunk_size, raise_on_error):
    """OpenSearch gone after the first document."""
    for action in actions:
        client.indexed[action['_id']] = action['_source']
        raise ConnectionError('OpenSearch went away')
    return 0, []


@pytest.fixture
def places():
    return [Place.objects.create(name='Place {}'.format(n), border=MultiPolygon(square(n, n)))
            for n in range(1, 8)]


def populate(threads, bulk=fake_bulk, batch_size=2):
    client = FakeClient()
    reindexer = Reindexer(INDEXES['places'], client=client, prefix='test', suffix='1',
                          show_progress=False, batch_size=batch_size, bulk_threads=threads)
    with mock.patch.object(indexer_module, '_load_bulk', return_value=bulk):
        success, errors = reindexer.populate()
    return reindexer, client, success, errors


@pytest.fixture
def no_hang():
    """A hang fails the run with every thread's traceback, rather than waiting forever."""
    faulthandler.dump_traceback_later(60, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


class TestEveryDocumentGoesIn:
    @pytest.mark.parametrize('threads', [0, 1, 3])
    def test_however_many_threads_send(self, places, threads):
        reindexer, client, success, errors = populate(threads)
        assert success == reindexer.indexed == len(places)
        assert errors == []
        assert set(client.indexed) == {place.id for place in places}

    def test_by_the_threads_beside_the_builder(self, places):
        _, client, _, _ = populate(3)
        assert client.senders and all(name.startswith('bulk-') for name in client.senders)

    def test_or_from_this_thread_with_none(self, places):
        _, client, _, _ = populate(0)
        assert client.senders == {threading.current_thread().name}

    def test_built_on_the_thread_with_the_connection(self, places):
        """The cursor's transaction and the former slugs' temporary table are its connection's."""
        built = set()
        document = INDEXES['places'].document

        def recorded(*args, **kwargs):
            built.add(threading.current_thread().name)
            return document(*args, **kwargs)

        with mock.patch.object(INDEXES['places'], 'document', side_effect=recorded):
            populate(2)
        assert built == {threading.current_thread().name}


class TestASenderThatFails:
    def test_fails_the_run_with_its_error(self, places, no_hang):
        with pytest.raises(ConnectionError, match='went away'):
            populate(2, bulk=failing_bulk, batch_size=1)

    def test_stops_the_building(self, places, no_hang):
        """What was built before the failure was noticed, not the rest of the country."""
        built = []
        document = INDEXES['places'].document

        def recorded(obj, *args, **kwargs):
            built.append(obj.id)
            return document(obj, *args, **kwargs)

        with mock.patch.object(INDEXES['places'], 'document', side_effect=recorded):
            with pytest.raises(ConnectionError):
                populate(1, bulk=failing_bulk, batch_size=1)
        assert len(built) < len(places)


class TestTheRefresh:
    def test_is_off_while_writing_and_back_after(self, places):
        _, client, _, _ = populate(2)
        settings = [entry for entry in client.log if entry[0] == 'refresh_interval']
        assert settings == [('refresh_interval', WRITING), ('refresh_interval', WRITTEN)]
        first_bulk = next(i for i, entry in enumerate(client.log) if entry[0] == 'bulk')
        last_bulk = max(i for i, entry in enumerate(client.log) if entry[0] == 'bulk')
        assert client.log.index(('refresh_interval', WRITING)) < first_bulk
        assert client.log.index(('refresh_interval', WRITTEN)) > last_bulk

    def test_is_back_when_the_writing_fails(self, places, no_hang):
        client = FakeClient()
        reindexer = Reindexer(INDEXES['places'], client=client, prefix='test', suffix='1',
                              show_progress=False, batch_size=1, bulk_threads=2)
        with mock.patch.object(indexer_module, '_load_bulk', return_value=failing_bulk):
            with pytest.raises(ConnectionError):
                reindexer.populate()
        assert [e for e in client.log if e[0] == 'refresh_interval'][-1] == ('refresh_interval', WRITTEN)

    def test_the_index_is_refreshed_once_written(self, places):
        reindexer, client, _, _ = populate(2)
        assert client.log[-1] == ('refresh', reindexer.index_name)
