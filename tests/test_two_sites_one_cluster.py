"""
Two sites sharing one OpenSearch, each serving its own country under its own
LOCATIONS_OPENSEARCH_INDEX_PREFIX, against a real cluster: a pack loaded by
one site never joins the other's aliases, and a newer pack of one replaces
nothing of the other's.

Every pack is written under one prefix (``locations``); the loader restores
it under the prefix of the site loading it. Here the packs are written under
a prefix of the test's own, so nothing else in the cluster is touched.

Needs the OpenSearch container from docker-compose.test.yml, which sets
``path.repo`` to /tmp/snapshots:

    docker compose -f docker-compose.test.yml up -d
    pytest -m search
"""
import uuid
from io import StringIO

import pytest

from django_osm_locations.search import snapshots

pytestmark = pytest.mark.search

pytest.importorskip('opensearchpy', reason='needs opensearch-py')

#: path.repo of the test cluster, in docker-compose.test.yml and the workflow
ROOT = '/tmp/snapshots'

OLDER, NEWER = '20261201000000', '20261218000000'


@pytest.fixture
def opensearch():
    from django_osm_locations.search.client import get_client

    client = get_client()
    try:
        client.info()
    except Exception as exc:  # pragma: no cover - depends on the environment
        pytest.skip('OpenSearch is not reachable: {}'.format(exc))
    return client


@pytest.fixture
def cluster(opensearch):
    """``(pack, made)``: a maker of packs, and the prefix they are written under."""
    packed = 'test{}'.format(uuid.uuid4().hex[:8])
    made = []

    def pack(country, stamp, own=None, shards=1):
        """A pack of one country: two indexes of a document each, of ``own`` settings, snapshotted and deleted."""
        directory = '{}-{}-{}'.format(packed, country, stamp)
        repository, location = snapshots.repository_for(directory, root=ROOT)
        try:
            snapshots.register_repository(client=opensearch, name=repository, location=location)
        except RuntimeError as error:  # pragma: no cover - depends on the environment
            pytest.skip('the test cluster has no path.repo: {}'.format(error))
        indexes = ['{}-{}-{}-{}'.format(packed, kind, country, stamp) for kind in ('places', 'streets')]
        for index in indexes:
            opensearch.indices.create(index=index, body={'settings': {'number_of_replicas': 0,
                                                                      'number_of_shards': shards}})
            opensearch.index(index=index, id=1, body={'name': country},
                             params={'refresh': 'true'})
            if own:
                opensearch.indices.put_settings(index=index, body={'index': own})
        name = '{}-2026-12-18'.format(country)
        assert snapshots.create(name, indexes, client=opensearch, repository=repository,
                                interval=0.2, metadata=snapshots.pack_metadata()) == 'SUCCESS'
        opensearch.indices.delete(index=','.join(indexes))
        made.append((repository, name))
        return name, directory

    yield pack, packed
    opensearch.indices.delete(index='{}-*'.format(packed), params={'ignore_unavailable': 'true'})
    for repository, name in made:
        opensearch.snapshot.delete(repository=repository, snapshot=name)
        snapshots.forget_repository(client=opensearch, name=repository)


def load(settings, prefix, name, directory):
    from django.core.management import call_command

    settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
    out = StringIO()
    call_command('locations_import_snapshot', name, '--in', directory, '--root', ROOT, stdout=out)
    return out.getvalue()


def under(opensearch, alias):
    if not opensearch.indices.exists_alias(name=alias):
        return set()
    return set(opensearch.indices.get_alias(name=alias))


def names(opensearch, alias):
    found = opensearch.search(index=alias, body={'query': {'match_all': {}}})
    return sorted(hit['_source']['name'] for hit in found['hits']['hits'])


def test_each_site_sees_only_its_own_country(opensearch, cluster, settings):
    pack, packed = cluster
    poland, germany = '{}-pl'.format(packed), '{}-de'.format(packed)

    out = load(settings, poland, *pack('pl', OLDER))
    assert 'restored under {}-, not {}- as packed'.format(poland, packed) in out
    load(settings, germany, *pack('de', OLDER))

    for kind in ('places', 'streets'):
        assert under(opensearch, '{}-{}'.format(poland, kind)) == {
            '{}-{}-pl-{}'.format(poland, kind, OLDER)}
        assert under(opensearch, '{}-{}'.format(germany, kind)) == {
            '{}-{}-de-{}'.format(germany, kind, OLDER)}
        # the pack's own prefix, a third site's, was given nothing
        assert under(opensearch, '{}-{}'.format(packed, kind)) == set()
    assert names(opensearch, '{}-places'.format(poland)) == ['pl']
    assert names(opensearch, '{}-places'.format(germany)) == ['de']


def test_a_newer_pack_replaces_only_its_own_sites_older_one(opensearch, cluster, settings):
    pack, packed = cluster
    poland, germany = '{}-pl'.format(packed), '{}-de'.format(packed)
    load(settings, poland, *pack('pl', OLDER))
    load(settings, germany, *pack('de', OLDER))

    out = load(settings, germany, *pack('de', NEWER))

    assert 'replaces {}-places-de-{}'.format(germany, OLDER) in out
    assert under(opensearch, '{}-places'.format(germany)) == {
        '{}-places-de-{}'.format(germany, NEWER)}
    assert not opensearch.indices.exists(index='{}-places-de-{}'.format(germany, OLDER))
    assert under(opensearch, '{}-places'.format(poland)) == {
        '{}-places-pl-{}'.format(poland, OLDER)}
    assert names(opensearch, '{}-places'.format(poland)) == ['pl']


def test_a_pack_loaded_twice_under_one_site_is_already_loaded(opensearch, cluster, settings):
    pack, packed = cluster
    poland = '{}-pl'.format(packed)
    name, directory = pack('pl', OLDER)
    load(settings, poland, name, directory)

    assert '{}: already loaded'.format(name) in load(settings, poland, name, directory)


def test_a_packs_own_settings_of_where_its_shards_go_are_not_restored(opensearch, cluster, settings):
    # a foreign or crafted pack's allocation, blocks and replicas would leave its shards
    # unassigned, the index unwritable, or the cluster yellow, wherever it is loaded
    pack, packed = cluster
    node = next(iter(opensearch.nodes.info()['nodes'].values()))['name']
    poland = '{}-pl'.format(packed)
    load(settings, poland, *pack('pl', OLDER, {
        'number_of_replicas': 3, 'auto_expand_replicas': '0-all', 'routing.allocation.require._name': node,
        'routing.allocation.total_shards_per_node': 1, 'blocks.write': True, 'hidden': True,
        'allocation.max_retries': 0, 'priority': 99, 'search.slowlog.threshold.query.warn': '0ms',
        'unassigned.node_left.delayed_timeout': '9h', 'translog.durability': 'async',
        'write.wait_for_active_shards': 'all'}))

    index = '{}-places-pl-{}'.format(poland, OLDER)
    restored = opensearch.indices.get_settings(index=index)[index]['settings']['index']
    for setting in ('routing', 'blocks', 'hidden', 'allocation', 'priority', 'search', 'unassigned',
                    'translog', 'write'):
        assert setting not in restored, setting
    assert restored['number_of_replicas'] == '0'
    assert restored.get('auto_expand_replicas', 'false') == 'false'
    assert names(opensearch, '{}-places'.format(poland)) == ['pl']


def test_a_pack_of_an_index_of_more_shards_than_a_packs_is_not_restored(opensearch, cluster, settings):
    # as the index's own metadata in the snapshot says: what the restore would make
    from django.core.management.base import CommandError

    pack, packed = cluster
    poland = '{}-pl'.format(packed)
    with pytest.raises(CommandError, match='more shards than 1'):
        load(settings, poland, *pack('pl', OLDER, shards=3))
    assert not opensearch.indices.exists(index='{}-places-pl-{}'.format(poland, OLDER))
