"""
The ancestors' names asked of each hit's own pack, against a real cluster:
the filters on _index that keep a search to one pack are OpenSearch's to
read, and a fake cannot say they work.

London, Ontario was named "Londyn" for London, England with lang=pl, and
Moscow, Pennsylvania for Moscow, Idaho: a slug is unique per type within a
pack, not across the packs loaded together.

    docker compose -f docker-compose.test.yml up -d
    pytest -m search
"""
import copy
import uuid

import pytest

from django_osm_locations.api.localize import fetch_ancestor_names, packs_of, translate
from django_osm_locations.search.indexes import INDEXES

pytestmark = pytest.mark.search

pytest.importorskip('opensearchpy', reason='needs opensearch-py')

STAMP = '20261219192808'

DOCS = {
    ('places', 'gb'): {'london': {'name': 'London', 'names': {'pl': 'Londyn'}}},
    ('places', 'ca'): {'london': {'name': 'London', 'names': {}}},
    ('countries', 'ca'): {'canada': {'name': 'Canada', 'names': {'pl': 'Kanada'}}},
    ('places', 'us-id'): {'moscow': {'name': 'Moscow', 'names': {'pl': 'Moscow (Idaho)'}}},
    ('places', 'us-pa'): {'moscow': {'name': 'Moscow', 'names': {}}},
    ('countries', 'us'): {'united-states': {'name': 'United States', 'names': {'pl': 'Stany Zjednoczone'}}},
    ('places', 'us'): {'x': {'name': 'X', 'names': {'pl': 'X of us'}}},
    ('streets', 'ca'): {}, ('streets', 'us-pa'): {},
}


@pytest.fixture
def cluster():
    """The packs of DOCS under a prefix of the test's own, behind its aliases; ``(client, prefix)``."""
    from django.core.cache import cache

    from django_osm_locations.search.client import get_client

    client = get_client()
    try:
        client.info()
    except Exception as exc:  # pragma: no cover - depends on the environment
        pytest.skip('OpenSearch is not reachable: {}'.format(exc))
    prefix = 'test{}'.format(uuid.uuid4().hex[:8])
    cache.clear()
    try:
        for (kind, pack), docs in DOCS.items():
            index = INDEXES[kind].index_name(prefix, STAMP, pack)
            # the indexes' own settings and mappings: slug a keyword, no replicas
            client.indices.create(index=index, body=copy.deepcopy(INDEXES[kind].body()))
            client.indices.put_alias(index=index, name=INDEXES[kind].alias(prefix))
            for number, (slug, source) in enumerate(docs.items()):
                client.index(index=index, id=number, body=dict(source, slug=slug))
        client.indices.refresh(index='{}-*'.format(prefix))
        yield client, prefix
    finally:
        client.indices.delete(index='{}-*'.format(prefix), params={'ignore_unavailable': 'true'})
        cache.clear()


def street(place, country):
    return {'type': 'streets', 'name': 'Main Street', 'names': {},
            'ancestry': [{'level': 'country', 'slug': country, 'name': country},
                         {'level': 'place', 'slug': place, 'name': place.title()}]}


def test_london_ontario_is_not_londyn(cluster):
    client, prefix = cluster
    hit = street('london', 'canada')
    translate(client, [hit], [INDEXES['streets'].index_name(prefix, STAMP, 'ca')], 'pl', prefix)
    assert hit['ancestry_names'] == ['Kanada', 'London']


def test_moscow_pennsylvania_is_not_named_for_idaho(cluster):
    client, prefix = cluster
    hit = street('moscow', 'united-states')
    translate(client, [hit], [INDEXES['streets'].index_name(prefix, STAMP, 'us-pa')], 'pl', prefix)
    # its country is the us pack's, and only that pack has the slug
    assert hit['ancestry_names'] == ['Stany Zjednoczone', 'Moscow']


def test_london_england_is_londyn(cluster):
    client, prefix = cluster
    assert fetch_ancestor_names(client, {('places', 'gb', 'london')}, 'pl', prefix) == {
        ('places', 'gb', 'london'): 'Londyn'}


def test_us_is_not_us_pa(cluster):
    client, prefix = cluster
    found = fetch_ancestor_names(client, {('places', 'us', 'x'), ('places', 'us-pa', 'moscow'),
                                          ('places', 'us', 'moscow')}, 'pl', prefix)
    # x is the us pack's; us-pa's Moscow has no name:pl, and us has no Moscow
    # of its own -- us-id's is not taken for either
    assert found == {('places', 'us', 'x'): 'X of us'}


def test_a_state_lacking_one_asks_the_us_pack_alone(cluster):
    client, prefix = cluster
    found = fetch_ancestor_names(client, {('places', 'us-pa', 'x')}, 'pl', prefix)
    assert found == {('places', 'us-pa', 'x'): 'X of us'}


def test_a_namesakes_name_is_not_lent(cluster):
    client, prefix = cluster
    assert fetch_ancestor_names(client, {('places', None, 'london')}, 'pl', prefix) == {}


def test_a_pack_being_replaced(cluster):
    # a second index of the us pack's countries behind the alias, as for a
    # moment while a pack is replaced: still one pack, and one answer a slug
    client, prefix = cluster
    later = INDEXES['countries'].index_name(prefix, '20261225120000', 'us')
    client.indices.create(index=later, body=copy.deepcopy(INDEXES['countries'].body()))
    client.indices.put_alias(index=later, name=INDEXES['countries'].alias(prefix))
    client.index(index=later, id=0, body=dict(DOCS[('countries', 'us')]['united-states'], slug='united-states'),
                 params={'refresh': 'true'})
    found = fetch_ancestor_names(client, {('countries', 'us-pa', 'united-states'),
                                          ('countries', None, 'united-states')}, 'pl', prefix)
    assert found == {('countries', 'us-pa', 'united-states'): 'Stany Zjednoczone',
                     ('countries', None, 'united-states'): 'Stany Zjednoczone'}


def test_the_pack_from_the_hits_index(cluster):
    client, prefix = cluster
    found = client.search(index=INDEXES['places'].alias(prefix), body={'query': {'term': {'slug': 'moscow'}}})
    packs = packs_of(prefix, [hit['_index'] for hit in found['hits']['hits']])
    assert sorted(packs) == ['us-id', 'us-pa']
