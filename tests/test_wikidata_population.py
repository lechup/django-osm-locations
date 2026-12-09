"""
Population from Wikidata for the places OSM gives none.

Tielt's border and its town point have no population in OSM; Tielt-Winge has
11,568, and "Tielt" found Tielt-Winge first. Both carry ``wikidata``, and
Tielt's item, Q651811, says 20,500.
"""
import io
import urllib.error
from datetime import date

import pytest
from django.contrib.gis.geos import MultiPolygon, Point

from django_osm_locations.models import CountrySubarea, Place, PlaceSubarea
from django_osm_locations.utils import wikidata
from django_osm_locations.utils.wikidata import Row, WikidataUnavailable, best, fetch, item_id, wanted

from .conftest import square

PREFERRED = 'http://wikiba.se/ontology#PreferredRank'
NORMAL = 'http://wikiba.se/ontology#NormalRank'
DEPRECATED = 'http://wikiba.se/ontology#DeprecatedRank'


def binding(item, population, rank=NORMAL, when=None):
    row = {'item': {'value': 'http://www.wikidata.org/entity/' + item},
           'population': {'value': str(population)}, 'rank': {'value': rank}}
    if when:
        row['date'] = {'value': when + '-01-01T00:00:00Z'}
    return row


def answering(*rows):
    """A query service that knows ``rows`` and notes which items it was asked."""
    asked = []

    def post(query):
        named = {word[3:] for word in query.split() if word.startswith('wd:')}
        asked.extend(sorted(named))
        return {'results': {'bindings': [r for r in rows if r['item']['value'].rsplit('/', 1)[-1] in named]}}
    post.asked = asked
    return post


def down(query):
    raise urllib.error.URLError('offline')


class TestTheItem:
    @pytest.mark.parametrize('value, expected', [
        ('Q651811', 'Q651811'), (' Q651811 ', 'Q651811'), ('q651811', ''), ('Q0', ''),
        ('Q12;Q13', ''), ('', ''), (None, ''), ('https://www.wikidata.org/wiki/Q1', ''),
    ])
    def test_one_item_id_or_nothing(self, value, expected):
        assert item_id(value) == expected


class TestTheFigure:
    def test_the_preferred_over_a_later_normal_one(self):
        assert best([(2, '2022', 20500), (1, '2024', 20000)]) == 20500

    def test_the_latest_of_one_rank(self):
        assert best([(1, '2018-01-01', 20422), (1, '2022-01-01', 20500)]) == 20500

    def test_a_dated_one_before_an_undated(self):
        assert best([(1, None, 99999), (1, '2022-01-01', 20500)]) == 20500

    def test_deprecated_and_impossible_ones_are_not_figures(self):
        assert best([(0, '2024', 30000), (1, '2020', 0), (1, '2021', 2_000_000_000)]) is None

    def test_none_without_statements(self):
        assert best([]) is None


class TestAsking:
    def test_an_item_with_its_figure_and_one_without(self):
        post = answering(binding('Q651811', 20422, when='2018'), binding('Q651811', 20500, PREFERRED, '2022'),
                         binding('Q1', '1.5E+3'))
        assert fetch({'Q651811', 'Q2'}, post) == {'Q651811': 20500, 'Q2': None}

    def test_a_decimal_figure(self):
        assert fetch({'Q1'}, answering(binding('Q1', '1500.0'))) == {'Q1': 1500}

    def test_in_batches(self, monkeypatch):
        monkeypatch.setattr(wikidata, 'BATCH', 2)
        post = answering()
        calls = []
        fetch({'Q1', 'Q2', 'Q3'}, lambda q: calls.append(q) or post(q))
        assert len(calls) == 2
        assert sorted(post.asked) == ['Q1', 'Q2', 'Q3']

    def test_tried_again_when_too_busy(self, monkeypatch):
        slept = []
        monkeypatch.setattr(wikidata.time, 'sleep', slept.append)
        answers = [urllib.error.HTTPError('u', 429, 'Too Many Requests', {'Retry-After': '7'}, io.BytesIO()),
                   {'results': {'bindings': [binding('Q1', 10)]}}]

        def post(query):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        assert fetch({'Q1'}, post) == {'Q1': 10}
        assert slept == [7]

    def test_given_up_after_every_try(self, monkeypatch):
        slept = []
        monkeypatch.setattr(wikidata.time, 'sleep', slept.append)
        with pytest.raises(WikidataUnavailable):
            fetch({'Q1'}, down)
        assert len(slept) == wikidata.TRIES - 1

    def test_a_refused_query_is_not_tried_again(self, monkeypatch):
        monkeypatch.setattr(wikidata.time, 'sleep', lambda s: pytest.fail('slept'))

        def post(query):
            raise urllib.error.HTTPError('u', 400, 'Bad Request', {}, io.BytesIO())
        with pytest.raises(WikidataUnavailable):
            fetch({'Q1'}, post)


class TestTheCache:
    def test_kept_for_a_month(self, tmp_path):
        path = str(tmp_path / 'cache.json')
        wikidata.write_cache(path, {'Q1': 10, 'Q2': None}, today=date(2026, 11, 1))
        wikidata.write_cache(path, {'Q3': 30}, today=date(2026, 12, 9))
        assert wikidata.read_cache(path, today=date(2026, 12, 1)) == {'Q1': 10, 'Q2': None, 'Q3': 30}
        assert wikidata.read_cache(path, today=date(2026, 12, 9)) == {'Q3': 30}

    def test_none_yet(self, tmp_path):
        assert wikidata.read_cache(str(tmp_path / 'none.json')) == {}


class TestWhoTakesIt:
    def test_a_place_or_district_alone_with_its_item(self):
        rows = [('Q1', Row(Place, 1, 0, True)), ('Q2', Row(PlaceSubarea, 2, 0, False)),
                ('Q3', Row(Place, 3, 500, False)), ('Q4', Row(CountrySubarea, 4, 0, True))]
        assert wanted(rows) == {(Place, 1): 'Q1', (PlaceSubarea, 2): 'Q2'}

    def test_a_shared_item_is_the_bordered_place_s(self):
        """Sint-Niklaas's district carries the municipality's item: the municipality takes it."""
        rows = [('Q1', Row(Place, 1, 0, True)), ('Q1', Row(PlaceSubarea, 2, 0, True)),
                ('Q1', Row(CountrySubarea, 3, 0, True))]
        assert wanted(rows) == {(Place, 1): 'Q1'}

    def test_a_shared_item_with_no_one_bordered_place_is_no_one_s(self):
        """A hamlet tagged with its commune's item must not take the commune's people."""
        assert wanted([('Q1', Row(Place, 1, 0, False)), ('Q1', Row(Place, 2, 0, False))]) == {}
        assert wanted([('Q1', Row(Place, 1, 0, True)), ('Q1', Row(Place, 2, 0, True))]) == {}

    def test_a_bordered_place_with_its_own_figure_needs_none(self):
        assert wanted([('Q1', Row(Place, 1, 900, True)), ('Q1', Row(PlaceSubarea, 2, 0, False))]) == {}


class TestTheImporter:
    @pytest.fixture
    def importer(self):
        from django_osm_locations.management.commands.importers.base import BaseImporter

        instance = BaseImporter.__new__(BaseImporter)
        instance._is_relation_place = lambda *args: True
        instance._is_node_place = lambda *args: True
        instance._are_all_members_cached = lambda members: True
        instance._within_country = lambda geometry: True
        instance._get_border_from_members = lambda members: MultiPolygon(square(0, 0, 10))
        instance.already_imported_places_node_ids = set()
        instance.written = []
        instance._upsert = lambda model, key, osm_id, defaults: instance.written.append(defaults)
        return instance

    MEMBERS = [(7, 'n', 'admin_centre')]

    def test_the_tag_is_read(self):
        from django_osm_locations.management.commands.importers.base import BaseImporter
        assert BaseImporter._wanted_tag('wikidata')

    def test_the_border_s_own_item(self, importer):
        importer.nodes = {7: ({'name': 'Tielt', 'wikidata': 'Q2'}, (5.0, 5.0))}
        importer._import_place_from_relation(1, {'name': 'Tielt', 'wikidata': 'Q651811'}, self.MEMBERS)
        assert importer.written[0]['wikidata'] == 'Q651811'

    def test_the_point_s_item_when_the_point_is_the_place(self, importer):
        importer.nodes = {7: ({'name': 'Tielt', 'wikidata': 'Q651811'}, (5.0, 5.0))}
        importer._import_place_from_relation(1, {'name': 'Tielt'}, self.MEMBERS)
        assert importer.written[0]['wikidata'] == 'Q651811'

    def test_not_the_item_of_the_village_a_municipality_sits_in(self, importer):
        importer.nodes = {7: ({'name': 'Raisdorf', 'wikidata': 'Q1'}, (5.0, 5.0))}
        importer._import_place_from_relation(1, {'name': 'Schwentinental'}, self.MEMBERS)
        assert importer.written[0]['wikidata'] == ''

    def test_a_point_place_s_item(self, importer):
        importer._import_place_from_node(9, {'name': 'Tielt', 'wikidata': 'Q12;Q13'}, (5.0, 5.0))
        importer._import_place_from_node(10, {'name': 'Winge', 'wikidata': 'Q3'}, (6.0, 6.0))
        assert [d['wikidata'] for d in importer.written] == ['', 'Q3']


@pytest.mark.django_db
class TestFillingIn:
    @pytest.fixture(autouse=True)
    def on(self, settings, tmp_path):
        settings.LOCATIONS_WIKIDATA_POPULATION = True
        self.cache = str(tmp_path / 'wikidata-population.json')

    def border(self, x):
        return MultiPolygon(square(x, 50, 0.1))

    def fill(self, post):
        return wikidata.fill_population(post=post, path=self.cache)

    def test_a_town_without_people_takes_its_item_s(self):
        tielt = Place.objects.create(name='Tielt', border=self.border(3.3), relation_osm_id=1322971,
                                     wikidata='Q651811')
        winge = Place.objects.create(name='Tielt-Winge', border=self.border(4.9), relation_osm_id=1,
                                     wikidata='Q2', population=11568)
        post = answering(binding('Q651811', 20500, PREFERRED, '2022'), binding('Q2', 99999))
        assert self.fill(post) == 1
        tielt.refresh_from_db(), winge.refresh_from_db()
        assert (tielt.population, tielt.population_source) == (20500, 'wikidata')
        assert (winge.population, winge.population_source) == (11568, '')
        assert post.asked == ['Q651811']

    def test_divisions_keep_what_osm_gives_them(self):
        county = CountrySubarea.objects.create(name='Tielt', border=self.border(3.2), relation_osm_id=2239751,
                                               wikidata='Q1')
        assert self.fill(answering(binding('Q1', 90000))) == 0
        county.refresh_from_db()
        assert county.population == 0

    def test_a_shared_item_goes_to_the_municipality(self):
        town = Place.objects.create(name='Sint-Niklaas', border=self.border(4.1), relation_osm_id=913866,
                                    wikidata='Q13127')
        part = PlaceSubarea.objects.create(name='Sint-Niklaas', center=Point(4.15, 50.05), node_osm_id=5,
                                           wikidata='Q13127')
        self.fill(answering(binding('Q13127', 80167, PREFERRED, '2022')))
        town.refresh_from_db(), part.refresh_from_db()
        assert (town.population, part.population) == (80167, 0)

    def test_a_merged_row_does_not_share_it(self):
        town = Place.objects.create(name='Tielt', border=self.border(3.3), relation_osm_id=1, wikidata='Q1')
        Place.objects.create(name='Tielt', center=Point(3.35, 50.05), node_osm_id=2, wikidata='Q1',
                             is_merged=True)
        self.fill(answering(binding('Q1', 20500)))
        town.refresh_from_db()
        assert town.population == 20500

    def test_left_as_it_was_without_an_answer(self, monkeypatch):
        monkeypatch.setattr(wikidata.time, 'sleep', lambda seconds: None)
        town = Place.objects.create(name='Tielt', border=self.border(3.3), relation_osm_id=1, wikidata='Q1')
        assert self.fill(down) == 0
        town.refresh_from_db()
        assert (town.population, town.population_source) == (0, '')

    def test_asked_once_a_month(self):
        town = Place.objects.create(name='Tielt', border=self.border(3.3), relation_osm_id=1, wikidata='Q1')
        self.fill(answering(binding('Q1', 20500)))
        Place.objects.filter(pk=town.pk).update(population=0, population_source='')
        assert self.fill(lambda query: pytest.fail('asked again')) == 1
        town.refresh_from_db()
        assert town.population == 20500

    def test_off(self, settings):
        settings.LOCATIONS_WIKIDATA_POPULATION = False
        Place.objects.create(name='Tielt', border=self.border(3.3), relation_osm_id=1, wikidata='Q1')
        assert self.fill(lambda query: pytest.fail('asked')) == 0
