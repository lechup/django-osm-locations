"""
The slugs earlier packs gave a location, kept on it in ``former_slugs`` and
followed by resolve_old_slug: ``boza-wola-bramki`` became ``boza-wola`` when
the place it was qualified by changed, between pl-2026-11-29 and
pl-2026-12-12, and the link broke.

The table is read with PostGIS alone; the rest needs the OpenSearch container
from docker-compose.test.yml:

    docker compose -f docker-compose.test.yml up -d
    pytest -m search
"""
import gzip
import io
import json
import uuid

import pytest
from django.contrib.gis.geos import LineString, MultiLineString, MultiPolygon, Point
from django.core.cache import cache
from django.core.management import call_command

from django_osm_locations.conf import OLD_SLUG_MIDDLEWARE
from django_osm_locations.models import Address, Place, Street
from django_osm_locations.search import former_slugs
from django_osm_locations.search.former_slugs import FormerSlugs
from django_osm_locations.search.indexer import Reindexer
from django_osm_locations.search.indexes import INDEXES
from django_osm_locations.search.old_slugs import resolve_old_slug

from .conftest import square

pytest.importorskip('opensearchpy', reason='needs opensearch-py')

POLSKA = ['Polska', 'polska']
SUBDOMAIN = 'django_osm_locations.middleware.PlaceSubdomainMiddleware'


def write(path, lines):
    with gzip.open(path, 'wt', encoding='utf-8') as out:
        for line in lines:
            out.write(json.dumps(line) + '\n')
    return str(path)


def place(slug, node=None, relation=None, merged_nodes=(), former=()):
    line = {'index': 'places', 'slug': slug,
            'osm': {'node_id': node, 'way_id': None, 'relation_id': relation}}
    if merged_nodes:
        line['osm']['merged_node_ids'] = list(merged_nodes)
    if former:
        line['former_slugs'] = list(former)
    return line


@pytest.mark.django_db
class TestTheTable:
    """What a build is given, looked up a batch at a time."""

    @pytest.fixture
    def loaded(self, tmp_path):
        path = write(tmp_path / 'pl-2026-11-29.jsonl.gz', [
            place('boza-wola-bramki', node=1),
            place('rzeczyca-wrzosy', node=2, former=['rzeczyca-123']),
            place('polna', node=3, merged_nodes=[33]),
            # a street of one number is not a place of it
            {'index': 'streets', 'slug': 'lipowa-bramki', 'osm': {'way_id': 1}},
            {'index': 'addresses', 'slug': 'lipowa-bramki-5', 'house_number': '5',
             'osm': {'way_id': 9}},
            {'index': 'addresses', 'slug': 'lipowa-bramki-7', 'house_number': '7',
             'osm': {'way_id': 9}},
            # a house a register added: no OSM object, its id there
            {'index': 'addresses', 'slug': 'boza-wola-bramki-polna-5', 'house_number': '5',
             'osm': {}, 'registry_id': 'PRG:d7329c9b'},
            {'index': 'no-such-index', 'slug': 'x', 'osm': {'node_id': 1}},
        ])
        former = FormerSlugs([path])
        former.load()
        return former

    def test_every_slug_of_every_document_is_read(self, loaded):
        # two of rzeczyca's, two for polna's own node and the one merged into
        # it, and the register's house
        assert loaded.loaded == 9

    def test_a_place_by_its_node(self, loaded):
        found = loaded.for_batch('places', [(10, {'node_id': 1}, None, 'boza-wola')])
        assert found == {10: ['boza-wola-bramki']}

    def test_what_it_was_called_before_that_too(self, loaded):
        found = loaded.for_batch('places', [(10, {'node_id': 2}, None, 'rzeczyca')])
        assert found == {10: ['rzeczyca-123', 'rzeczyca-wrzosy']}

    def test_not_its_slug_of_now(self, loaded):
        assert loaded.for_batch('places', [(10, {'node_id': 1}, None, 'boza-wola-bramki')]) == {}

    def test_by_an_object_merged_into_it_then(self, loaded):
        found = loaded.for_batch('places', [(10, {'node_id': 33}, None, 'polna-wola')])
        assert found == {10: ['polna']}

    def test_by_an_object_merged_into_it_now(self, loaded):
        found = loaded.for_batch('places', [
            (10, {'node_id': 50, 'merged_node_ids': [1]}, None, 'boza-wola')])
        assert found == {10: ['boza-wola-bramki']}

    def test_an_object_numbered_alike_of_another_kind_is_another(self, loaded):
        assert loaded.for_batch('places', [(10, {'way_id': 1}, None, 'x')]) == {}

    def test_nor_of_another_type(self, loaded):
        found = loaded.for_batch('streets', [(10, {'way_id': 1}, None, 'lipowa-bramki-x')])
        assert found == {10: ['lipowa-bramki']}

    def test_an_address_by_its_number_as_well(self, loaded):
        """One building, two numbers: each keeps its own."""
        found = loaded.for_batch('addresses', [(10, {'way_id': 9}, '5', 'lipowa-x-5'),
                                               (11, {'way_id': 9}, '7', 'lipowa-x-7')])
        assert found == {10: ['lipowa-bramki-5'], 11: ['lipowa-bramki-7']}

    def test_a_registers_house_by_its_id_there(self, loaded):
        """PRG's house, its place's slug qualified otherwise since."""
        found = loaded.for_batch('addresses', [(10, {}, '5', 'boza-wola-polna-5', 'PRG:d7329c9b')])
        assert found == {10: ['boza-wola-bramki-polna-5']}

    def test_and_osms_house_it_went_into(self, loaded):
        """OSM maps it later: its row is merged into OSM's, which carries its id."""
        found = loaded.for_batch('addresses', [
            (10, {'way_id': 77, 'merged_registry_ids': ['PRG:d7329c9b']}, '5', 'boza-wola-polna-5')])
        assert found == {10: ['boza-wola-bramki-polna-5']}

    def test_whatever_number_osm_gives_it(self, loaded):
        """One house by its id: OSM's it went into may write 5 as 5 or its 12A as 12a."""
        found = loaded.for_batch('addresses', [
            (10, {'way_id': 77, 'merged_registry_ids': ['PRG:d7329c9b']}, '5a', 'boza-wola-polna-5a')])
        assert found == {10: ['boza-wola-bramki-polna-5']}

    def test_and_by_nothing_else(self, loaded):
        assert loaded.for_batch('addresses', [(10, {}, '5', 'boza-wola-polna-5', 'PRG:other')]) == {}
        assert loaded.for_batch('addresses', [(10, {}, '5', 'boza-wola-polna-5')]) == {}

    def test_several_files(self, loaded, tmp_path):
        older = write(tmp_path / 'older.jsonl.gz', [place('boza-wola-stara', node=1)])
        both = FormerSlugs([older] + loaded.paths)
        both.load()
        found = both.for_batch('places', [(10, {'node_id': 1}, None, 'boza-wola')])
        assert found == {10: ['boza-wola-bramki', 'boza-wola-stara']}

    def test_a_dump_of_the_places_is_read_too(self, tmp_path):
        """locations_dump_pack's lines have an index, an osm and a slug."""
        line = dict(place('boza-wola-bramki', node=1), name='Boża Wola', ancestry=[])
        former = FormerSlugs([write(tmp_path / 'dump.jsonl.gz', [line])])
        former.load()
        assert former.for_batch('places', [(10, {'node_id': 1}, None, 'boza-wola')]) == {
            10: ['boza-wola-bramki']}


@pytest.fixture
def opensearch(settings):
    from django_osm_locations.search.client import get_client

    client = get_client()
    try:
        client.info()
    except Exception as exc:  # pragma: no cover - depends on the environment
        pytest.skip('OpenSearch is not reachable: {}'.format(exc))
    prefix = 'test-former-slugs-{}'.format(uuid.uuid4().hex[:8])
    settings.LOCATIONS_OPENSEARCH_INDEX_PREFIX = prefix
    settings.ROOT_URL = 'testserver'
    cache.clear()
    yield client, prefix
    cache.clear()
    client.indices.delete(index='{}-*'.format(prefix), ignore_unavailable=True)


def build(client, prefix, former, names=('places', 'streets', 'addresses'), suffix=None):
    for name in names:
        reindexer = Reindexer(INDEXES[name], client=client, prefix=prefix, former_slugs=former,
                              suffix=suffix)
        reindexer.create()
        reindexer.populate()
        reindexer.promote()


@pytest.fixture
def indexed(opensearch, tmp_path):
    """
    Boża Wola was boza-wola-bramki; two places were rzeczyca-wrzosy, a split
    apart; chmielnik was Śladków Duży's Chmielnik, and is the bigger one's now.
    """
    client, prefix = opensearch
    Place.objects.create(name='Boża Wola', slug='boza-wola', node_osm_id=1,
                         center=Point(20.5, 52.1), country=[POLSKA])
    Place.objects.create(name='Rzeczyca', slug='rzeczyca-jeziorki', node_osm_id=2,
                         center=Point(21.0, 52.0), country=[POLSKA],
                         countrysubarea=[['mazowieckie', 'mazowieckie']])
    Place.objects.create(name='Rzeczyca', slug='rzeczyca-plociczno', node_osm_id=4,
                         center=Point(22.0, 53.0), country=[POLSKA],
                         countrysubarea=[['podlaskie', 'podlaskie']])
    Place.objects.create(name='Chmielnik', slug='chmielnik-sladkow-duzy', node_osm_id=5,
                         center=Point(20.7, 50.6), country=[POLSKA])
    Place.objects.create(name='Chmielnik', slug='chmielnik', relation_osm_id=6,
                         border=MultiPolygon(square(20.7, 50.5, 0.05)), country=[POLSKA])
    Street.objects.create(name='Lipowa', slug='lipowa-boza-wola', way_osm_id=7,
                          country=[POLSKA], place=[['Boża Wola', 'boza-wola']],
                          lines=MultiLineString(LineString((20.5, 52.1), (20.501, 52.1))))
    Address.objects.create(name='Lipowa 5', slug='lipowa-boza-wola-5', house_number='5',
                           node_osm_id=8, street_name='Lipowa', center=Point(20.5, 52.1),
                           country=[POLSKA], place=[['Boża Wola', 'boza-wola']])
    path = write(tmp_path / 'pl-2026-11-29.jsonl.gz', [
        place('boza-wola-bramki', node=1),
        place('rzeczyca-wrzosy', node=2),
        place('rzeczyca-wrzosy', node=4),
        place('chmielnik', node=5),
        place('chmielnik-busko', relation=6),
        {'index': 'streets', 'slug': 'lipowa-bramki', 'osm': {'way_id': 7}},
        {'index': 'addresses', 'slug': 'lipowa-bramki-5', 'house_number': '5',
         'osm': {'node_id': 8}},
    ])
    former = FormerSlugs([path])
    former.load()
    build(client, prefix, former)
    return client, prefix


@pytest.mark.search
@pytest.mark.django_db(transaction=True)
class TestFollowed:
    def test_carried_on_the_document(self, indexed):
        client, prefix = indexed
        hit = client.search(index=INDEXES['places'].alias(prefix),
                            body={'query': {'term': {'slug': 'boza-wola'}}})['hits']['hits'][0]
        assert hit['_source']['former_slugs'] == ['boza-wola-bramki']

    def test_none_where_there_were_none(self, indexed):
        client, prefix = indexed
        hit = client.search(index=INDEXES['places'].alias(prefix),
                            body={'query': {'term': {'slug': 'chmielnik'}}})['hits']['hits'][0]
        assert hit['_source']['former_slugs'] == ['chmielnik-busko']

    def test_a_place(self, indexed):
        assert resolve_old_slug('boza-wola-bramki') == 'boza-wola'

    def test_a_street_and_an_address(self, indexed):
        assert resolve_old_slug('lipowa-bramki') == 'lipowa-boza-wola'
        assert resolve_old_slug('lipowa-bramki-5') == 'lipowa-boza-wola-5'

    def test_limited_to_a_type(self, indexed):
        assert resolve_old_slug('lipowa-bramki', types=['places']) is None

    def test_a_slug_another_location_has_now_stays_with_it(self, indexed):
        """chmielnik was Śladków Duży's; the bigger Chmielnik has it now."""
        assert resolve_old_slug('chmielnik') is None

    def test_two_that_had_one_slug_are_not_guessed_between(self, indexed):
        assert resolve_old_slug('rzeczyca-wrzosy') is None

    def test_unless_one_is_under_the_subdomain(self, indexed):
        assert resolve_old_slug('rzeczyca-wrzosy', within='podlaskie') == 'rzeczyca-plociczno'

    def test_a_slug_no_pack_gave_is_no_former_one(self, indexed):
        assert resolve_old_slug('boza-wola-nowa') is None

    def test_the_next_pack_is_given_them_all(self, indexed):
        """Dumped with the former ones, and the next build keeps them all."""
        out = io.StringIO()
        written = former_slugs.dump(out)
        assert written['places'] == 5
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        boza = next(line for line in lines if line['slug'] == 'boza-wola')
        assert boza['former_slugs'] == ['boza-wola-bramki']
        address = next(line for line in lines if line['index'] == 'addresses')
        assert address['house_number'] == '5'


@pytest.mark.search
@pytest.mark.django_db(transaction=True)
class TestTheCommands:
    def test_dump_and_build_again(self, opensearch, tmp_path):
        """A pack's slugs, given to the build after it, which renamed the place."""
        client, prefix = opensearch
        boza = Place.objects.create(name='Boża Wola', slug='boza-wola-bramki', node_osm_id=1,
                                    center=Point(20.5, 52.1), country=[POLSKA])
        # a suffix of its own: the command's, from the clock, can be the same second's
        build(client, prefix, None, names=('places',), suffix='before')
        dumped = str(tmp_path / 'slugs.jsonl.gz')
        call_command('locations_dump_slugs', dumped, stdout=io.StringIO())
        boza.slug = 'boza-wola'
        boza.save()
        out = io.StringIO()
        call_command('locations_reindex', 'places', '--former-slugs', dumped, '--no-progress',
                     stdout=out)
        assert 'former slugs: 1 read from' in out.getvalue()
        cache.clear()
        assert resolve_old_slug('boza-wola-bramki') == 'boza-wola'


@pytest.fixture
def redirects(indexed, settings):
    settings.MIDDLEWARE = [OLD_SLUG_MIDDLEWARE, SUBDOMAIN]


@pytest.mark.search
@pytest.mark.django_db(transaction=True)
class TestTheMiddleware:
    def test_a_former_place_subdomain(self, redirects, client):
        response = client.get('/api/streets/', HTTP_HOST='boza-wola-bramki.testserver')
        assert response.status_code == 301
        assert response['Location'] == 'http://boza-wola.testserver/api/streets/'

    def test_a_former_slug_in_a_path(self, redirects, client):
        """Not shaped like <name>-<OSM id>, and followed all the same."""
        response = client.get('/api/streets/lipowa-bramki/')
        assert response.status_code == 301
        assert response['Location'] == '/api/streets/lipowa-boza-wola/'
