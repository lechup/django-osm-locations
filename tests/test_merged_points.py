"""
What a place's point knew, for the border it was merged into.

Mullingar is a border with no population and a town point of the same name
inside it with 22,667 and its Wikidata item; the import kept the border and
folded the point into it, and the figure was lost.
"""
import pytest
from django.contrib.gis.geos import MultiPolygon, Point

from django_osm_locations.models import Place
from django_osm_locations.utils import wikidata
from django_osm_locations.utils.merged_points import fill_from_merged_points

from .conftest import square


def border(x=-7.4):
    return MultiPolygon(square(x, 53.5, 0.1))


def town(**fields):
    return Place.objects.create(name='Mullingar', border=border(), relation_osm_id=1, **fields)


def point(into, node, **fields):
    return Place.objects.create(name=into.name, center=Point(-7.35, 53.55), node_osm_id=node,
                                is_merged=True, merged_into=into, **fields)


def fresh(place):
    place.refresh_from_db()
    return place.population, place.population_source, place.wikidata


@pytest.mark.django_db
class TestFromMergedPoints:
    def test_a_border_takes_its_point_s_population_and_item(self):
        mullingar = town()
        point(mullingar, 2, population=22667, wikidata='Q1')
        assert fill_from_merged_points() == (1, 1)
        assert fresh(mullingar) == (22667, '', 'Q1')

    def test_its_own_figure_and_item_stand(self):
        mullingar = town(population=20928, wikidata='Q7')
        point(mullingar, 2, population=22667, wikidata='Q1')
        assert fill_from_merged_points() == (0, 0)
        assert fresh(mullingar) == (20928, '', 'Q7')

    def test_its_own_figure_stands_and_the_item_is_taken(self):
        mullingar = town(population=20928)
        point(mullingar, 2, population=22667, wikidata='Q1')
        assert fill_from_merged_points() == (0, 1)
        assert fresh(mullingar) == (20928, '', 'Q1')

    def test_a_figure_from_wikidata_gives_way_to_osm_s(self):
        mullingar = town(population=21000, population_source=wikidata.SOURCE, wikidata='Q1')
        point(mullingar, 2, population=22667, wikidata='Q1')
        assert fill_from_merged_points() == (1, 0)
        assert fresh(mullingar) == (22667, '', 'Q1')

    def test_the_largest_figure_and_no_item_when_they_name_two(self):
        mullingar = town()
        point(mullingar, 2, population=500, wikidata='Q1')
        point(mullingar, 3, population=22667, wikidata='Q2')
        assert fill_from_merged_points() == (1, 0)
        assert fresh(mullingar) == (22667, '', '')

    def test_a_border_merged_into_it_gives_nothing(self):
        mullingar = town()
        Place.objects.create(name='Mullingar', border=border(-7.38), relation_osm_id=2, population=500,
                             wikidata='Q1', is_merged=True, merged_into=mullingar)
        assert fill_from_merged_points() == (0, 0)
        assert fresh(mullingar) == (0, '', '')

    def test_a_point_merged_into_another_place_gives_nothing(self):
        mullingar = town()
        other = Place.objects.create(name='Mullingar', border=border(-8.4), relation_osm_id=3)
        point(other, 2, population=22667, wikidata='Q1')
        fill_from_merged_points()
        assert fresh(mullingar) == (0, '', '')
        assert fresh(other) == (22667, '', 'Q1')

    def test_a_second_run_takes_nothing(self):
        mullingar = town()
        point(mullingar, 2, population=22667, wikidata='Q1')
        fill_from_merged_points()
        assert fill_from_merged_points() == (0, 0)
        assert fresh(mullingar) == (22667, '', 'Q1')

    def test_an_item_taken_here_is_asked_for_its_figure_next(self, settings, tmp_path):
        settings.LOCATIONS_WIKIDATA_POPULATION = True
        maynooth = Place.objects.create(name='Maynooth', border=border(), relation_osm_id=1)
        point(maynooth, 2, wikidata='Q2')
        assert fill_from_merged_points() == (0, 1)

        def post(query):
            assert 'wd:Q2' in query
            return {'results': {'bindings': [{
                'item': {'value': 'http://www.wikidata.org/entity/Q2'},
                'population': {'value': '17259'},
                'rank': {'value': 'http://wikiba.se/ontology#NormalRank'}}]}}
        assert wikidata.fill_population(post=post, path=str(tmp_path / 'cache.json')) == 1
        assert fresh(maynooth) == (17259, wikidata.SOURCE, 'Q2')
